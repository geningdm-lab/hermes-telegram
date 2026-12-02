"""The live status of a turn's preview, from Hermes' own events (docs/design-status.md).

Which turn an event belongs to: ``bind`` runs in ``on_processing_start`` of an admitted human event that opens a
preview, and sets a fresh ``TurnToken``, which remembers that event's message id, in a ContextVar of this module. Hermes awaits that hook in the task that
goes on to run the turn (hermes-agent@28ef6e4 gateway/platforms/base.py:4351) and copies that task's context into
the agent's thread (gateway/run.py:3936), hook threads (hermes_cli/plugins_dispatch.py:388) and subagents
(tools/delegate_tool_dispatch.py:188), so every event of the turn's work carries the token. An event without a
token, or with one no longer registered, is dropped; so is one whose context runs an event with another message
id. Hermes binds each turn's event in the session context (gateway/session.py:1483, and ``scoped_turn_actor`` for a
queued follow-up), and calls no ``on_processing_start`` for a synthetic follow-up, which has no message id
(gateway/run_turn_followup_ack.py:25) and would otherwise inherit the token. Each
Hermes home loads its own copy of this module (hermes_cli/plugins.py:835), so another profile's copy has its own
variable and registry.

What happens: Hermes' ``tool_execution`` middleware (hermes_cli/middleware.py) wraps every tool call, so it sees
the call start, end and, for ``todo_list``, return the plan. It cannot veto: a middleware that raises before
``next_call`` is skipped and the chain goes on (``_run_execution_chain``). ``pre_api_request``,
``post_api_request`` and ``api_request_error`` tell a model error from a retry; ``on_human_input_*`` an approval
wait. The API and approval callbacks do a few reads and one ``call_soon_threadsafe``: no I/O, no lock, no
logging; ``on_human_input_request`` runs on the thread that is about to hand the prompt to the gateway. The
middleware also names the tool (``label``), on the tool's own thread before it runs: the first lookup per process
reads Hermes' locale catalog, which Hermes caches. A failure is counted (``take_failures``) for the adapter to log.

This module imports nothing heavier than the standard library at import time: the plugin registers in every
process that discovers plugins, the CLI included.
"""

import asyncio
import contextvars
import json
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Optional

DEFAULT_LINE = "Думаю..."
HEADLINE_MAX = 120
ITEM_MAX = 80
SHOW_ELAPSED_AFTER = 10.0  # seconds a state lasts before the line shows how long

WAITING_APPROVAL = "Жду подтверждения"
MODEL_FAILED = "Модель ответила ошибкой"
MODEL_RETRYING = "Повторяю запрос к модели"
SUBAGENT = "Агент: "
UNKNOWN_TOOL = "Использую инструмент"

# Labels for tools Hermes has no verb for (agent/display.py _TOOL_VERB_TOOLS), each true whatever the arguments.
OWN_LABELS: dict[str, str] = {
    "browser_exec": "Работаю с сайтом",
    "browser_cdp": "Работаю с сайтом",
    "browser_dialog": "Работаю с сайтом",
    "browser_vault": "Работаю с сайтом",
    "tool_search": "Ищу инструмент",
    "tool_describe": "Ищу инструмент",
    "telegram_send": "Отправляю в чат",
    "telegram_widget": "Рисую виджет",
    "telegram_poll": "Отправляю опрос",
    "telegram_react": "Ставлю реакцию",
    "telegram_sticker": "Подбираю стикер",
    "telegram_message": "Меняю сообщение",
}
TODO_TOOLS = frozenset({"todo_list", "todo"})  # tools/todo_tool.py TODO_TOOL_NAMES
# Not shown as running: the plan and the headline change instead; and Hermes' tool-search wrapper, which runs the
# middleware again for each call it carries when it is kept (a connector batch, agent/tool_executor.py:419).
NOT_RUNNING = TODO_TOOLS | {"telegram_status", "tool_call"}
PLAN_STATUSES = frozenset({"pending", "in_progress", "completed", "cancelled"})
PLAIN_MARKERS = {"completed": "[x]", "in_progress": "[>]", "pending": "[ ]", "cancelled": "[~]"}  # Hermes' own

HEARTBEAT_SENDER = ("gateway.run_turn", "_run_agent_notify_long_running")


class TurnToken:
    """The identity of one admitted human turn, with its event's message id; compared by identity only."""

    __slots__ = ("__weakref__", "message_id")

    def __init__(self, message_id: str) -> None:
        self.message_id = message_id


def event_message_id(event: object) -> str:
    """The id a turn's event goes by: its own, else its source's (what ``PreviewMixin`` keys a preview by)."""
    source = getattr(event, "source", None)
    return str(getattr(event, "message_id", None) or getattr(source, "message_id", None) or "")


# --- events, built on Hermes' threads and applied on the gateway loop -----------------------------------------


@dataclass(frozen=True)
class CallStarted:
    entry: object  # one per middleware invocation: the call's own end removes exactly it
    label: str  # what the tool does, in Russian
    subagent: bool


@dataclass(frozen=True)
class CallEnded:
    entry: object


@dataclass(frozen=True)
class PlanWritten:
    result: str  # todo_list's JSON result, parsed on the loop


@dataclass(frozen=True)
class ModelRequested:
    pass


@dataclass(frozen=True)
class ModelAnswered:
    pass


@dataclass(frozen=True)
class ModelFailed:
    pass


@dataclass(frozen=True)
class ApprovalOpened:
    request_id: str


@dataclass(frozen=True)
class ApprovalSettled:
    request_id: str


StatusEvent = CallStarted | CallEnded | PlanWritten | ModelRequested | ModelAnswered | ModelFailed | \
    ApprovalOpened | ApprovalSettled
Sink = Callable[[StatusEvent], None]


# --- turn tokens -----------------------------------------------------------------------------------------------

_TURN: contextvars.ContextVar[Optional[TurnToken]] = contextvars.ContextVar("hermes_telegram_turn", default=None)


@dataclass(frozen=True)
class _Target:
    sink: Sink
    loop: asyncio.AbstractEventLoop


# Written on the gateway loop, read from Hermes' worker threads: single dict operations only.
_TARGETS: dict[TurnToken, _Target] = {}
_failures = [0]


def bind(sink: Sink, event: object) -> TurnToken:
    """Start the turn of ``event`` in the current context: its work's events go to ``sink`` on the running loop."""
    token = TurnToken(event_message_id(event))
    _TARGETS[token] = _Target(sink, asyncio.get_running_loop())
    _TURN.set(token)
    return token


def current() -> Optional[TurnToken]:
    """The turn the current context's work belongs to, if it is still registered."""
    token = _TURN.get()
    if token is None or token not in _TARGETS:
        return None
    from gateway.session_context import _SESSION_TURN_EVENT

    # The event the gateway runs in this context, None outside a gateway turn. Its own id only: a synthetic
    # follow-up has none, though its source may carry the turn's.
    running = _SESSION_TURN_EVENT.get()
    return token if running is None or str(getattr(running, "message_id", None) or "") == token.message_id else None


def unbind() -> None:
    """No turn in the current context: what runs from here reaches no preview (an internal or unadmitted event,
    which must not inherit an earlier turn's token in the same task)."""
    _TURN.set(None)


def release(token: Optional[TurnToken]) -> None:
    """The turn ended: later events with its token are dropped."""
    if token is not None:
        _TARGETS.pop(token, None)


def note_failure() -> None:
    """A status event that failed where it was taken: shown nowhere, counted."""
    _failures[0] += 1


def take_failures() -> int:
    """Status events that failed since the last call, for the adapter to log; not attributed to a turn."""
    count, _failures[0] = _failures[0], 0
    return count


def _deliver(event: StatusEvent) -> None:
    token = current()
    target = _TARGETS.get(token) if token is not None else None
    if target is not None:
        target.loop.call_soon_threadsafe(target.sink, event)


def _quietly(make: Callable[[], Optional[StatusEvent]]) -> None:
    try:
        event = make()
        if event is not None:
            _deliver(event)
    except Exception:
        _failures[0] += 1


def _in_subagent() -> bool:
    from agent.delegation_context import is_delegated_child_context

    return is_delegated_child_context()


# --- what Hermes calls -----------------------------------------------------------------------------------------


def tool_execution(*, tool_name: str = "", args: Any = None, next_call: Callable[[], Any], **_: Any) -> Any:
    """``tool_execution`` middleware: the call is running from here until ``next_call`` returns or raises.
    ``next_call`` runs exactly once, with the arguments unchanged, and its result is returned unchanged."""
    entry = object()
    started = False
    try:
        if tool_name not in NOT_RUNNING and current() is not None:
            _deliver(CallStarted(entry, label(str(tool_name)), _in_subagent()))
            started = True
    except Exception:
        _failures[0] += 1
    finished, result = False, None
    try:
        result = next_call()
        finished = True
        return result
    finally:
        if started:
            _quietly(lambda: CallEnded(entry))
        if finished and tool_name in TODO_TOOLS:
            _quietly(lambda: _plan_written(args, result))


def _plan_written(args: Any, result: Any) -> Optional[PlanWritten]:
    # A write is ``todos`` given as a list; omitted or null reads (tools/todo_tool.py todo_tool). The middleware
    # sees the arguments as the model wrote them; the tool sees them after Hermes' coercion, which turns a JSON
    # string into the list (tools/arg_coercion.py, applied in agent/inline_tool_executors.py ``_coerced``). Seen in
    # the live run of slice 2: a model passed ``todos`` as a string, and the write went unshown.
    if not isinstance(args, dict) or not isinstance(result, str) or current() is None or _in_subagent():
        return None
    from tools.arg_coercion import coerce_tool_args

    todos = coerce_tool_args("todo_list", dict(args)).get("todos")
    return PlanWritten(result) if isinstance(todos, list) else None


def on_pre_api_request(**_: Any) -> None:
    _quietly(lambda: None if _in_subagent() else ModelRequested())


def on_post_api_request(**_: Any) -> None:
    _quietly(lambda: None if _in_subagent() else ModelAnswered())


def on_api_request_error(**_: Any) -> None:
    _quietly(lambda: None if _in_subagent() else ModelFailed())


def on_human_input_request(*, kind: str = "", request_id: str = "", **_: Any) -> None:
    _quietly(lambda: ApprovalOpened(str(request_id)) if kind == "approval" and request_id else None)


def on_human_input_resolved(*, kind: str = "", request_id: str = "", **_: Any) -> None:
    _quietly(lambda: ApprovalSettled(str(request_id)) if kind == "approval" and request_id else None)


def register(ctx: Any) -> None:
    """Register the middleware and hooks with the plugin context."""
    ctx.register_middleware("tool_execution", tool_execution)
    for hook, callback in (("pre_api_request", on_pre_api_request), ("post_api_request", on_post_api_request),
                           ("api_request_error", on_api_request_error),
                           ("on_human_input_request", on_human_input_request),
                           ("on_human_input_resolved", on_human_input_resolved)):
        ctx.register_hook(hook, callback)


# --- the line --------------------------------------------------------------------------------------------------


def label(tool: str) -> str:
    """What ``tool`` does, in Russian (owner decision 4): Hermes' own Russian verb when its catalog has one, else
    this plugin's table. ``t`` falls back to English, then to the key (agent/i18n.py:254), so a verb equal to
    either is no Russian one."""
    from agent.i18n import t

    key = f"display.verb.{tool}"
    verb = t(key, lang="ru")
    if verb and verb != key and verb != t(key, lang="en"):
        return verb
    return OWN_LABELS.get(tool, UNKNOWN_TOOL)


def one_line(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def elapsed(seconds: float) -> str:
    """``12 с``, ``1 мин 5 с``, ``2 ч 3 мин``."""
    total = max(0, int(seconds))
    if total < 60:
        return f"{total} с"
    minutes, secs = divmod(total, 60)
    if minutes < 60:
        return f"{minutes} мин {secs} с" if secs else f"{minutes} мин"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} ч {minutes} мин" if minutes else f"{hours} ч"


@dataclass
class _Call:
    label: str
    subagent: bool


@dataclass
class LiveState:
    """What the turn's work is doing now, as the events tell it. Lives on the gateway loop."""

    started_at: float
    calls: dict[object, _Call] = field(default_factory=dict)  # in start order
    approvals: set[str] = field(default_factory=set)
    model: Optional[str] = None  # None, MODEL_FAILED or MODEL_RETRYING
    text: str = DEFAULT_LINE
    since: float = 0.0

    def __post_init__(self) -> None:
        self.since = self.started_at

    def apply(self, event: StatusEvent, now: float) -> bool:
        """Take ``event``; True when the shown text changed."""
        match event:
            case CallStarted(entry, name, subagent):
                self.calls[entry] = _Call(name, subagent)
            case CallEnded(entry):
                self.calls.pop(entry, None)
            case ModelFailed():
                self.model = MODEL_FAILED
            case ModelRequested():
                if self.model is not None:
                    self.model = MODEL_RETRYING
            case ModelAnswered():
                self.model = None
            case ApprovalOpened(request_id):
                self.approvals.add(request_id)
            case ApprovalSettled(request_id):
                self.approvals.discard(request_id)
            case _:
                return False
        text = self._current()
        if text == self.text:
            return False
        self.text, self.since = text, now
        return True

    def _current(self) -> str:
        # Precedence (docs/design-status.md, Acceptance): approval, model, a running tool, thinking.
        if self.approvals:
            return WAITING_APPROVAL
        if self.model is not None:
            return self.model
        if self.calls:
            latest = next(reversed(self.calls.values()))
            text = (SUBAGENT if latest.subagent else "") + latest.label
            others = len(self.calls) - 1
            return f"{text} и ещё {others}" if others else text
        return DEFAULT_LINE

    def lines(self, headline: str, now: float) -> list[str]:
        """The status: the agent's headline on a line of its own when there is one (owner decision 11), then the
        live state and, from 10 s on, how long that state has lasted."""
        live = self.text
        if now - self.since >= SHOW_ELAPSED_AFTER:
            live = f"{live} · {elapsed(now - self.since)}"
        return [headline, live] if headline else [live]

    def line(self, headline: str, now: float) -> str:
        """The same on one line, for logs and tests."""
        return " · ".join(self.lines(headline, now))


def headline(text: str) -> str:
    return one_line(text)[:HEADLINE_MAX]


# --- the plan --------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class PlanItem:
    content: str
    status: str


def parse_plan(result: str) -> Optional[tuple[PlanItem, ...]]:
    """The items of ``todo_list``'s result (tools/todo_tool.py todo_tool), or None when it is not a list."""
    try:
        data = json.loads(result)
    except (TypeError, ValueError):
        return None
    todos = data.get("todos") if isinstance(data, dict) else None
    if not isinstance(todos, list):
        return None
    items = []
    for todo in todos:
        if not isinstance(todo, dict) or not isinstance(todo.get("content"), str):
            return None
        status = todo.get("status")
        # An unknown status is shown, as pending: the plan is only displayed.
        items.append(PlanItem(todo["content"], status if status in PLAN_STATUSES else "pending"))
    return tuple(items)


def plan_window(items: tuple[PlanItem, ...]) -> tuple[PlanItem, ...]:
    """Three consecutive items around the current one (owner decision 6): the in-progress item, else the first
    pending one, else the last; at either end of the list, the first or the last three."""
    if len(items) <= 3:
        return items
    statuses = [i.status for i in items]
    focus = (statuses.index("in_progress") if "in_progress" in statuses
             else statuses.index("pending") if "pending" in statuses else len(items) - 1)
    start = min(max(focus - 1, 0), len(items) - 3)
    return items[start:start + 3]


def _cut(text: str) -> str:
    text = one_line(text)
    if len(text) <= ITEM_MAX:
        return text
    cut = text.rfind(" ", 0, ITEM_MAX)
    return text[:cut if cut > ITEM_MAX // 2 else ITEM_MAX - 1].rstrip() + "…"


# What could start markup inside a task-list item of Telegram's GFM-compatible rich Markdown (hermes_telegram/
# rich.py): emphasis, code, links, highlight, maths, HTML and entities. GFM reads a backslash before any of them
# as the character itself.
_MARKDOWN_PUNCTUATION = re.compile(r"([\\`*_~\[\]|=$<>&])")


def _escape(text: str) -> str:
    return _MARKDOWN_PUNCTUATION.sub(r"\\\1", text)


def plan_markdown(items: tuple[PlanItem, ...]) -> str:
    """The plan as a rich task list: done checked, current bold, dropped struck through."""
    lines = []
    for item in plan_window(items):
        text = _escape(_cut(item.content))
        match item.status:
            case "completed":
                lines.append(f"- [x] {text}")
            case "in_progress":
                lines.append(f"- [ ] **{text}**")
            case "cancelled":
                lines.append(f"- [ ] ~~{text}~~")
            case _:
                lines.append(f"- [ ] {text}")
    return "\n".join(lines)


def plan_plain(items: tuple[PlanItem, ...]) -> str:
    """The plan for a plain draft, with Hermes' own markers."""
    return "\n".join(f"{PLAIN_MARKERS[i.status]} {_cut(i.content)}" for i in plan_window(items))


# --- Hermes' heartbeat -----------------------------------------------------------------------------------------


def sent_by_heartbeat() -> bool:
    """Whether the send now running was awaited from Hermes' long-running heartbeat
    (gateway/run_turn.py ``_run_agent_notify_long_running``). Read before the send's first await, while the
    awaiting coroutines' frames are on the stack."""
    module, function = HEARTBEAT_SENDER
    frame = sys._getframe(1)
    while frame is not None:
        if frame.f_code.co_name == function and frame.f_globals.get("__name__") == module:
            return True
        frame = frame.f_back
    return False
