"""Subagent cards (docs/subagent-card.md, slice 1): one card message per subagent Lumi starts in a private chat,
kept up to date from Hermes' delegation lifecycle and pinned while its subagent runs.

- ``subagent_start`` and ``subagent_stop`` (hermes-agent@28ef6e4 ``tools/delegate_tool.py:394-402``,
  ``tools/delegate_tool_results.py:361-391``) report to the adapters on the gateway loop. A hook parses its
  arguments at the boundary and hands the report over at once: ``subagent_start`` blocks the delegation until it
  returns. Reports reach the loop in the order the hooks fired (``call_soon_threadsafe``).
- A card is one ``subagent_id``. A start for a subagent that already has a card goes to that card, whatever turn
  or tick it fires in (``continue`` and ``auto_resume`` keep the id), as long as it is the same child: the same
  parent session or the same child session (an id alone proves nothing, ``tools/delegate_tool_sessions.py:21``).
  A new subagent gets a card only when it is top-level and the hook runs inside a bound gateway turn of a
  Telegram private chat (the owner's own message or an event Hermes starts there; ``auto_resume`` binds a chat
  but no turn). The card goes through the adapter that received that turn. A card started by the owner's
  message replies to it.
- ``subagent_stop`` fires only when a subagent's unit is finalized, and not at all for stalled, crashed, cancelled
  or unstarted units, so the adapter also reads Hermes' live registries (``list_active_subagents``,
  ``list_async_delegations``) every ``REFRESH_SECS`` while any card is active or Telegram does not show it yet.
- A card is pinned while it is active, by its message id and silently. The pin is recorded before it is asked
  for and cleared only on a confirmed or definite answer, so a restart can always undo it. The line Telegram
  adds to the chat for that pin comes back as a ``pinned_message`` update from the bot itself; it is deleted.
- A final state is terminal for its run; a ``subagent_start`` for a card whose subagent has ended starts the
  card's next run.
- A card's Telegram calls go one at a time per chat and wait out the chat's flood window, which a refusal arms.
- Slice 2: a working card has a Stop button (callback data ``ts:<token>``, the token kept on the card). A tap, from a
  user the adapter admits in that private chat, on that card's own message, stops that subagent
  (``interrupt_subagent``); the agent learns of it from the interrupted result Hermes delivers, not from the tap.
- Cards are kept in ``telegram_subagent_cards.json`` under the profile's Hermes home. A card a process before
  this one left active is settled (stopped, or never started) and unpinned when the adapter connects.
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import time
import weakref
from dataclasses import asdict, dataclass, replace
from enum import Enum
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

SubagentId = str
ChatId = str
MessageId = str

REFRESH_SECS = 10.0
QUEUE_GRACE_SECS = 60.0  # a queued subagent that nothing runs for this long never started
OUTCOME_GRACE_SECS = 120.0  # an ended subagent whose outcome nothing reports for this long ended unknown
# A unit's stops are queued to the loop before its status turns terminal: its status decides only once they
# had time to arrive, so a stop's own outcome is never overwritten by the unit's coarser one.
UNIT_SETTLE_SECS = 5.0
PIN_LINE_SECS = 60.0  # how long a pin's service message is expected after the pin
GIVE_UP_AFTER = 30  # failed Telegram attempts in a row on one card (about five minutes of refreshes)
CARD_MEMORY = 500  # finished cards kept; active or unreconciled ones are never dropped
TASK_LINE_CHARS = 80
REPLY_INDEX_CHARS = 1900  # Hermes keeps 2000 characters of a sent text for replies (gateway/rich_sent_store.py)
PIN_GROUP = -6  # the pin's service message, before Hermes' own handlers (group 0)
STOP_PREFIX = "ts:"  # a card's Stop button; slice 4's choices are "tb:"


class CardState(str, Enum):
    QUEUED = "queued"
    WORKING = "working"
    STOPPING = "stopping"
    ENDED = "ended"
    DONE = "done"
    FAILED = "failed"
    STOPPED = "stopped"
    STALLED = "stalled"
    NOT_STARTED = "not_started"
    UNKNOWN = "unknown"


FINAL = frozenset({CardState.DONE, CardState.FAILED, CardState.STOPPED, CardState.STALLED, CardState.NOT_STARTED,
                   CardState.UNKNOWN})

# ``child_status`` of ``subagent_stop`` (``_run_single_child``: completed, interrupted, failed; the failure
# statuses of ``SUBAGENT_FAILURE_STATUSES``). Any other value is shown as unknown, never as done.
_STOP_STATUS = {"completed": CardState.DONE, "interrupted": CardState.STOPPED, "failed": CardState.FAILED,
                "error": CardState.FAILED, "timeout": CardState.FAILED}
# A background unit's terminal status where ``subagent_stop`` does not fire: the stall monitor's forced
# finalization, a crashed worker, a unit cancelled before it started.
_UNIT_STATUS = {"stalled": CardState.STALLED, "error": CardState.FAILED, "failed": CardState.FAILED,
                "timeout": CardState.FAILED, "interrupted": CardState.STOPPED}
_UNIT_LIVE = frozenset({"running", "stalling", "finalizing"})


# --- reports, parsed at the hook ------------------------------------------------------------------------


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


@dataclass(frozen=True)
class StartReport:
    """``subagent_start``'s arguments for one child."""

    subagent_id: SubagentId
    child_session_id: str
    task: str
    role: str
    parent_session_id: str
    parent_turn_id: str
    top_level: bool

    @classmethod
    def parse(cls, kwargs: dict[str, Any]) -> Optional["StartReport"]:
        """The report, or ``None`` when the arguments name no subagent."""
        subagent_id = _text(kwargs.get("child_subagent_id"))
        if not subagent_id:
            return None
        return cls(subagent_id=subagent_id, child_session_id=_text(kwargs.get("child_session_id")),
                   task=_text(kwargs.get("child_goal")), role=_text(kwargs.get("child_role")),
                   parent_session_id=_text(kwargs.get("parent_session_id")),
                   parent_turn_id=_text(kwargs.get("parent_turn_id")),
                   top_level=not _text(kwargs.get("parent_subagent_id")))


@dataclass(frozen=True)
class StopReport:
    """``subagent_stop``'s arguments for one child: how it ended, as a card shows it."""

    child_session_id: str
    state: CardState

    @classmethod
    def parse(cls, kwargs: dict[str, Any]) -> Optional["StopReport"]:
        child_session_id = _text(kwargs.get("child_session_id"))
        if not child_session_id:
            return None
        status = _text(kwargs.get("child_status")).lower()
        state = _STOP_STATUS.get(status)
        if state is None:
            logger.info("[Telegram] subagent_stop with an unknown status %r: its card shows it as unknown", status)
            state = CardState.UNKNOWN
        return cls(child_session_id=child_session_id, state=state)


@dataclass(frozen=True)
class Place:
    """Where a new card goes: the private chat and topic of the bound turn the hook fired in, the owner's message
    when the turn has one, the profile, and the profile's language."""

    chat_id: ChatId
    thread_id: Optional[str]
    message_id: str
    profile: str
    lang: str

    @classmethod
    def current(cls) -> Optional["Place"]:
        """The Telegram private-chat gateway turn bound in this context, or ``None`` (no turn bound, another
        platform, a group, a scheduled run)."""
        from gateway.session_context import _SESSION_TURN_EVENT, get_session_env

        if _SESSION_TURN_EVENT.get() is None:
            return None  # auto_resume, a worker, the CLI: a chat may be bound, but no turn
        if get_session_env("HERMES_SESSION_PLATFORM", "") != "telegram" or get_session_env("HERMES_CRON_SESSION", ""):
            return None
        chat_id = get_session_env("HERMES_SESSION_CHAT_ID", "")
        if (get_session_env("HERMES_SESSION_CHAT_TYPE", "") != "dm" or not chat_id.lstrip("-").isdigit()
                or int(chat_id) <= 0):
            return None
        try:
            from agent.i18n import get_language

            lang = get_language()
        except Exception:
            lang = "en"
        return cls(chat_id=chat_id, thread_id=get_session_env("HERMES_SESSION_THREAD_ID", "") or None,
                   message_id=get_session_env("HERMES_SESSION_MESSAGE_ID", ""),
                   profile=get_session_env("HERMES_SESSION_PROFILE", ""), lang=lang)


# --- the card ---------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Card:
    """One subagent's card. Transitions return a new card; ``updated_at`` says when its subagent's state last
    changed. ``pinned`` means Telegram may show it pinned: it is set before the pin is asked for and cleared only
    once an unpin is confirmed or definite. ``pin_done`` means this run's pin was answered."""

    subagent_id: SubagentId
    bot: str
    profile: str
    chat_id: ChatId
    thread_id: Optional[str]
    reply_to: Optional[MessageId]
    lang: str
    task: str
    role: str
    child_session_id: str
    parent_session_id: str
    parent_turn_id: str
    state: CardState
    started_at: float
    updated_at: float
    runs: int = 1
    in_turn: bool = True  # the current run started in a turn the card could be placed in
    ended_at: Optional[float] = None
    delegation_id: Optional[str] = None
    last_tool: str = ""
    tool_calls: int = 0
    message_id: Optional[MessageId] = None
    rich: bool = True
    pinned: bool = False
    pin_done: bool = False
    shown: str = ""  # the text Telegram shows now
    failures: int = 0  # Telegram calls that failed in a row
    stop_token: str = ""  # the Stop button's callback data, after STOP_PREFIX

    @property
    def final(self) -> bool:
        return self.state in FINAL

    @property
    def active(self) -> bool:
        return not self.final

    @classmethod
    def new(cls, report: StartReport, place: Place, *, bot: str, reply_to: Optional[MessageId], now: float) -> "Card":
        return cls(subagent_id=report.subagent_id, bot=bot, profile=place.profile, chat_id=place.chat_id,
                   thread_id=place.thread_id, reply_to=reply_to, lang=place.lang, task=report.task, role=report.role,
                   child_session_id=report.child_session_id, parent_session_id=report.parent_session_id,
                   parent_turn_id=report.parent_turn_id, state=CardState.QUEUED, started_at=now, updated_at=now,
                   stop_token=secrets.token_urlsafe(9))

    def same_child(self, report: StartReport) -> bool:
        """Whether ``report`` is about this card's subagent: the id is a random 32-bit suffix, so the lineage
        must agree too."""
        return bool((report.parent_session_id and report.parent_session_id == self.parent_session_id)
                    or (report.child_session_id and report.child_session_id == self.child_session_id))

    def started(self, report: StartReport, now: float, *, in_turn: bool) -> "Card":
        """``subagent_start`` again: a continue or a resume starts the next run once the subagent has ended
        (its previous unit may still be joining its siblings); while it runs, it is a repeat."""
        if self.state in (CardState.QUEUED, CardState.WORKING, CardState.STOPPING):
            return self
        return replace(self, state=CardState.QUEUED, runs=self.runs + 1, started_at=now, updated_at=now,
                       ended_at=None, delegation_id=None, last_tool="", tool_calls=0, in_turn=in_turn,
                       pin_done=False, child_session_id=report.child_session_id or self.child_session_id,
                       task=report.task or self.task, stop_token=secrets.token_urlsafe(9))  # a late tap is run 1's

    def ended_as(self, state: CardState, now: float) -> "Card":
        """A final state for this run; a card already final keeps its own."""
        if self.final or state not in FINAL:
            return self
        return replace(self, state=state, ended_at=self.ended_at or now, updated_at=now)

    def stopping(self, now: float) -> "Card":
        return replace(self, state=CardState.STOPPING, updated_at=now) if self.state is CardState.WORKING else self

    def observed(self, live: Optional[dict[str, Any]], unit: Optional[dict[str, Any]], parent_busy: bool,
                 now: float, finished: Optional[CardState] = None) -> "Card":
        """The card as Hermes' registries show it: ``live`` is its subagent's record among the running ones,
        ``unit`` the background unit of its current run, ``parent_busy`` whether anything else of the same parent
        session still runs, ``finished`` its own outcome as the unit recorded it when the unit ended without
        its stop."""
        if self.final:
            return self
        unit_status = _text((unit or {}).get("status")).lower()
        unit_done_at = (unit or {}).get("completed_at")
        if (unit and unit_status in _UNIT_STATUS and isinstance(unit_done_at, (int, float))
                and now - unit_done_at >= UNIT_SETTLE_SECS):
            # The unit ended where subagent_stop does not fire (stalled, crashed, cancelled), or its stop would
            # have arrived by now: this run is over. A subagent that had finished before keeps its own outcome.
            if self.state is CardState.ENDED:
                return self.ended_as(finished or CardState.UNKNOWN, now)
            return self.ended_as(_UNIT_STATUS[unit_status], now)
        if live is not None:
            tool = _text(live.get("last_tool"))
            calls = live.get("tool_count")
            calls = calls if isinstance(calls, int) and calls >= 0 else self.tool_calls
            delegation_id = _text(live.get("delegation_id")) or self.delegation_id
            state = CardState.STOPPING if self.state is CardState.STOPPING else CardState.WORKING
            if (state, tool, calls, delegation_id) == (self.state, self.last_tool, self.tool_calls, self.delegation_id):
                return self
            return replace(self, state=state, last_tool=tool, tool_calls=calls, delegation_id=delegation_id,
                           updated_at=now)
        if self.state in (CardState.WORKING, CardState.STOPPING):
            return replace(self, state=CardState.ENDED, ended_at=now, updated_at=now)
        if self.state is CardState.QUEUED and not parent_busy and now - self.started_at >= QUEUE_GRACE_SECS:
            return self.ended_as(CardState.NOT_STARTED, now)
        if (self.state is CardState.ENDED and not parent_busy and (unit is None or unit_status not in _UNIT_LIVE)
                and now - (self.ended_at or now) >= OUTCOME_GRACE_SECS):
            return self.ended_as(CardState.UNKNOWN, now)
        return self

    def settled(self, now: float) -> "Card":
        """After a restart: the process that ran it is gone."""
        if self.final:
            return self
        return self.ended_as(CardState.NOT_STARTED if self.state is CardState.QUEUED else CardState.STOPPED, now)

    def needs_telegram(self, now: float) -> bool:
        """Whether Telegram does not show this card as it is: unsent, unpinned while active, pinned while final,
        or with another text."""
        if self.message_id is None:
            return True
        if (self.active and not self.pin_done) or (self.final and self.pinned):
            return True
        return render(self, now, rich=self.rich) != self.shown

    def to_json(self) -> dict[str, Any]:
        return {**asdict(self), "state": self.state.value}

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Optional["Card"]:
        """A stored card, or ``None`` when the record is not one this build can read."""
        try:
            fields = {k: data[k] for k in cls.__dataclass_fields__ if k in data}
            fields["state"] = CardState(data["state"])
            card = cls(**fields)
        except (KeyError, TypeError, ValueError):
            return None
        return card if card.subagent_id and card.chat_id else None


# --- text ---------------------------------------------------------------------------------------------------

# Every mark a rich message could read, except the openers "[" and "(": "\\[" and "\\(" open LaTeX maths, which the
# rich path renders (rich.prepare_markdown). An escaped "]" is enough to break a link or an image.
_MARKDOWN_PUNCTUATION = set("\\`*_{}]#+-.!|~<>$=")

TEXTS: dict[str, dict[str, str]] = {
    "en": {
        "state.queued": "waiting to start",
        "state.working": "working",
        "state.stopping": "stopping",
        "state.ended": "finished, waiting for the outcome",
        "state.done": "done",
        "state.failed": "failed",
        "state.stopped": "stopped",
        "state.stalled": "stalled",
        "state.not_started": "never started",
        "state.unknown": "ended, outcome unknown",
        "activity": "{calls} tool calls, last: {tool}",
        "calls_only": "{calls} tool calls",
        "under_a_minute": "under a minute",
        "minutes": "{minutes} min",
        "details": "Details",
        "role": "Role: {role}",
        "subagent_id": "Subagent id: {id}",
        "running_for": "Running for {elapsed}",
        "ran_for": "Ran for {elapsed}",
        "run": "Run {n}",
        "no_task": "(no task given)",
        "stop": "Stop",
        "stop_sent": "Stopping",
        "already_stopping": "Already stopping",
        "finished": "This subagent has finished",
        "not_this_card": "This button has expired",
        "not_allowed": "You cannot use these buttons.",
        "not_here": "These buttons work in the private chat with the bot only",
        "try_again": "Please try again",
    },
    "ru": {
        "state.queued": "ждёт запуска",
        "state.working": "работает",
        "state.stopping": "останавливается",
        "state.ended": "закончил, итог ещё не пришёл",
        "state.done": "готово",
        "state.failed": "ошибка",
        "state.stopped": "остановлен",
        "state.stalled": "завис",
        "state.not_started": "не запустился",
        "state.unknown": "закончил, итог неизвестен",
        "activity": "вызовов инструментов: {calls}, последний: {tool}",
        "calls_only": "вызовов инструментов: {calls}",
        "under_a_minute": "меньше минуты",
        "minutes": "{minutes} мин",
        "details": "Подробнее",
        "role": "Роль: {role}",
        "subagent_id": "id сабагента: {id}",
        "running_for": "Работает {elapsed}",
        "ran_for": "Работал {elapsed}",
        "run": "Запуск {n}",
        "no_task": "(задача не указана)",
        "stop": "Остановить",
        "stop_sent": "Останавливаю",
        "already_stopping": "Уже останавливается",
        "finished": "Этот сабагент уже закончил",
        "not_this_card": "Эта кнопка устарела",
        "not_allowed": "Вы не можете пользоваться этими кнопками.",
        "not_here": "Эти кнопки работают только в личном чате с ботом",
        "try_again": "Попробуйте ещё раз",
    },
}
KEY_PREFIX = "hermes_telegram.card."


def locale_packs() -> dict[str, dict[str, str]]:
    """The language packs ``register_locale`` takes: flat ``dotted.key: text`` per language."""
    return {lang: {KEY_PREFIX + key: text for key, text in texts.items()} for lang, texts in TEXTS.items()}


def _say(key: str, lang: str, **kwargs: Any) -> str:
    """Hermes' ``t()`` in ``lang``, else this module's own text in that language, else English."""
    try:
        from agent.i18n import t

        text = t(KEY_PREFIX + key, lang=lang, **kwargs)
        if text != KEY_PREFIX + key:
            return text
    except Exception:
        logger.debug("Hermes i18n unavailable for %s", key, exc_info=True)
    own = TEXTS.get((lang or "en").split("-")[0].lower(), TEXTS["en"])
    return own.get(key, TEXTS["en"][key]).format(**kwargs)


def escape(text: str) -> str:
    """``text`` as literal Markdown: every ASCII punctuation mark a rich message could read is escaped."""
    return "".join("\\" + ch if ch in _MARKDOWN_PUNCTUATION else ch for ch in text)


def _one_line(text: str, limit: int) -> str:
    line = " ".join(text.split())
    return line if len(line) <= limit else line[: max(0, limit - 3)].rstrip() + "..."


def _elapsed(seconds: float, lang: str) -> str:
    minutes = int(max(0.0, seconds) // 60)
    return _say("under_a_minute", lang) if minutes < 1 else _say("minutes", lang, minutes=minutes)


def _status_line(card: Card, lang: str) -> str:
    line = _say(f"state.{card.state.value}", lang)
    if card.state in (CardState.WORKING, CardState.STOPPING) and (card.last_tool or card.tool_calls):
        line += ": " + (_say("activity", lang, tool=card.last_tool, calls=card.tool_calls) if card.last_tool
                        else _say("calls_only", lang, calls=card.tool_calls))
    return line


def render(card: Card, now: float, *, rich: bool) -> str:
    """The card's text: the task on the first line, so the pinned bar names the work; the state below it; then the
    details, in a block the client opens when the card is a rich message (Markdown, every word of the task
    escaped), as plain lines otherwise (sent as literal text). The subagent's id comes before the full task, and
    the whole text fits what Hermes keeps of a sent text for replies (``REPLY_INDEX_CHARS``)."""
    lang = card.lang or "en"
    task = card.task or _say("no_task", lang)
    ran = (card.ended_at or now) - card.started_at
    facts = [_say("ran_for" if card.final else "running_for", lang, elapsed=_elapsed(ran, lang))]
    if card.role:
        facts.append(_say("role", lang, role=card.role))
    if card.runs > 1:
        facts.append(_say("run", lang, n=card.runs))
    subagent_id = card.subagent_id.replace("`", "")
    id_label = _say("subagent_id", lang, id="\0")
    lit: Any = escape if rich else (lambda s: s)
    head = ["**" + lit(_one_line(task, TASK_LINE_CHARS)) + "**" if rich else _one_line(task, TASK_LINE_CHARS),
            lit(_status_line(card, lang)), ""]
    details = [lit(id_label).replace("\0", f"`{subagent_id}`" if rich else subagent_id), "", lit(", ".join(facts))]
    if rich:
        head.append(f"<details><summary>{lit(_say('details', lang))}</summary>")
        head.append("")
    tail = ["", "</details>"] if rich else []
    fixed = "\n".join(head + details + ["", ""] + tail)
    budget = max(0, REPLY_INDEX_CHARS - len(fixed))
    full = _one_line(task, budget)
    while len(lit(full)) > budget and full:
        full = _one_line(full, max(0, len(full) - max(8, len(lit(full)) - budget)))
    return "\n".join(head + details + ["", lit(full)] + tail)


def card_markup(card: Card) -> dict[str, Any]:
    """The card's keyboard: Stop while its subagent works, none otherwise (an empty keyboard removes it)."""
    if card.state is not CardState.WORKING or not card.stop_token:
        return {"inline_keyboard": []}
    return {"inline_keyboard": [[{"text": _say("stop", card.lang or "en"),
                                  "callback_data": STOP_PREFIX + card.stop_token}]]}


# --- the store ------------------------------------------------------------------------------------------------


class CardStore:
    """The cards of one profile's Hermes home, by subagent id, persisted as one JSON file. Finished cards that
    Telegram shows as they are beyond ``limit`` are dropped, oldest first; an active or unreconciled card never
    is, since it may still own a pin."""

    def __init__(self, path: Path, limit: int = CARD_MEMORY) -> None:
        self.path, self.limit = path, limit
        self._cards: Optional[dict[SubagentId, Card]] = None

    @property
    def cards(self) -> dict[SubagentId, Card]:
        if self._cards is None:
            self._cards = {}
            try:
                raw = json.loads(self.path.read_text())
            except FileNotFoundError:
                raw = {}
            except Exception:
                logger.warning("[Telegram] Ignoring an unreadable subagent card store at %s", self.path, exc_info=True)
                raw = {}
            for value in (raw.values() if isinstance(raw, dict) else ()):
                card = Card.from_json(value) if isinstance(value, dict) else None
                if card is not None:
                    self._cards[card.subagent_id] = card
        return self._cards

    def get(self, subagent_id: SubagentId) -> Optional[Card]:
        return self.cards.get(subagent_id)

    def by_child_session(self, child_session_id: str) -> Optional[Card]:
        return next((c for c in self.cards.values() if c.child_session_id == child_session_id), None)

    def put(self, card: Card, now: float) -> None:
        """Keep ``card``; an ``OSError`` when it could not be saved leaves the store as it was."""
        before = dict(self.cards)
        cards = self.cards
        cards.pop(card.subagent_id, None)
        cards[card.subagent_id] = card
        droppable = [sid for sid, c in cards.items() if c.final and not c.needs_telegram(now)]
        for sid in droppable[: max(0, len(cards) - self.limit)]:
            cards.pop(sid)
        try:
            self._save()
        except Exception:
            self._cards = before
            raise

    def drop(self, subagent_id: SubagentId) -> None:
        if self.cards.pop(subagent_id, None) is not None:
            self._save()

    def _save(self) -> None:
        from utils import atomic_json_write

        self.path.parent.mkdir(parents=True, exist_ok=True)
        atomic_json_write(self.path, {sid: card.to_json() for sid, card in self.cards.items()})


# --- hooks ------------------------------------------------------------------------------------------------------

# Adapters of this process that keep cards: a stop, or a start of a card's next run, goes to every one of them,
# and each acts only on its own cards. A new card goes only to the adapter that received the turn.
_CARD_ADAPTERS: "weakref.WeakSet[Any]" = weakref.WeakSet()


def _gateway_loop() -> Optional[asyncio.AbstractEventLoop]:
    from gateway.run import _gateway_runner_ref

    runner = _gateway_runner_ref()
    loop = getattr(runner, "_gateway_loop", None) if runner is not None else None
    return loop if loop is not None and loop.is_running() else None


def _receiving_adapter() -> Any:
    """The adapter that received the turn bound in this context (Hermes keeps it on the event's source so replies
    stay on that bot, ``gateway/platforms/base.py:4627``), else the active profile's Telegram adapter."""
    try:
        from gateway.session_context import _SESSION_TURN_EVENT

        ref = getattr(getattr(_SESSION_TURN_EVENT.get(), "source", None), "_transport_adapter_ref", None)
        adapter = ref() if callable(ref) else None
        if isinstance(adapter, SubagentCardsMixin):
            return adapter
    except Exception:
        logger.debug("No receiving adapter on the bound turn", exc_info=True)
    from .turn import TurnRefused, live_adapter

    try:
        return live_adapter()[1]
    except TurnRefused:
        return None


def on_subagent_start(**kwargs: Any) -> None:
    """``subagent_start``: runs on the delegating agent's thread, before the child runs; never raises."""
    try:
        report = StartReport.parse(kwargs)
        loop = _gateway_loop() if report is not None else None
        if loop is None:
            return
        now, place = time.time(), Place.current()
        target = _receiving_adapter() if place is not None else None
        adapters = list(_CARD_ADAPTERS)
        if isinstance(target, SubagentCardsMixin) and not any(a is target for a in adapters):
            adapters.append(target)
        for adapter in adapters:
            loop.call_soon_threadsafe(adapter.card_started, report, place if adapter is target else None, now)
    except Exception:
        logger.warning("[Telegram] A subagent's start did not reach its card", exc_info=True)


def on_subagent_stop(**kwargs: Any) -> None:
    """``subagent_stop``: runs on the thread that ran the subagent's unit; never raises."""
    try:
        report = StopReport.parse(kwargs)
        loop = _gateway_loop() if report is not None else None
        if loop is None:
            return
        now = time.time()
        for adapter in list(_CARD_ADAPTERS):
            loop.call_soon_threadsafe(adapter.card_stopped, report, now)
    except Exception:
        logger.warning("[Telegram] A subagent's end did not reach its card", exc_info=True)


def register_card_hooks(ctx: Any) -> None:
    """The hooks and the cards' texts, in English and Russian (other languages fall back to English)."""
    ctx.register_hook("subagent_start", on_subagent_start)
    ctx.register_hook("subagent_stop", on_subagent_stop)
    for lang, catalog in locale_packs().items():
        ctx.register_locale(lang, catalog)


# --- Hermes' registries -------------------------------------------------------------------------------------------


def _registries() -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Running subagents by id and background units by delegation id, as Hermes lists them now."""
    from tools.async_delegation import list_async_delegations
    from tools.delegate_tool_registry import list_active_subagents

    live = {str(r.get("subagent_id")): r for r in list_active_subagents() if r.get("subagent_id")}
    units = {str(u.get("delegation_id")): u for u in list_async_delegations() if u.get("delegation_id")}
    return live, units


def _unit_of(card: Card, units: dict[str, dict[str, Any]]) -> Optional[dict[str, Any]]:
    """The background unit of the card's current run. Under ``delegation.independent_completions`` a call's units
    are ``<id>-1``, ``<id>-2`` while its children report ``<id>`` (``tools/delegate_tool_dispatch.py:505``): the
    one that runs this card's task is it."""
    did = card.delegation_id
    if not did:
        return None
    if did in units:
        return units[did]
    candidates = [u for uid, u in units.items() if uid.startswith(did + "-")]
    for unit in candidates:
        goals = unit.get("goals") or []
        indexes = unit.get("task_indexes")
        mine = [goals[i] for i in indexes if isinstance(i, int) and 0 <= i < len(goals)] if indexes else goals
        if card.task and (unit.get("goal") == card.task or card.task in mine):
            return unit
    return candidates[0] if len(candidates) == 1 else None


def _finished_outcome(card: Card, unit: dict[str, Any]) -> Optional[CardState]:
    """A finished subagent's own outcome as its unit recorded it, when the unit ended without its stops: Hermes
    keeps a finished child's result and gives the unit's status only to the rest
    (``tools/async_delegation.py:977``)."""
    try:
        from tools.async_delegation import get_durable_delegation

        record = get_durable_delegation(str(unit.get("delegation_id"))) or {}
    except Exception:
        logger.debug("A unit's stored result could not be read", exc_info=True)
        return None
    result = record.get("result") if isinstance(record.get("result"), dict) else {}
    goals = unit.get("goals") or [unit.get("goal")]
    for entry in result.get("results") or ():
        index = entry.get("task_index") if isinstance(entry, dict) else None
        if isinstance(index, int) and 0 <= index < len(goals) and goals[index] == card.task:
            return _STOP_STATUS.get(_text(entry.get("status")).lower())
    return None


def _parent_busy(card: Card, live: dict[str, dict[str, Any]], units: dict[str, dict[str, Any]]) -> bool:
    """Whether anything else the card's parent session started still runs."""
    parent = card.parent_session_id
    if not parent:
        return False
    if any(sid != card.subagent_id and str(r.get("owner_agent_session_id") or "") == parent for sid, r in live.items()):
        return True
    return any(str(u.get("parent_session_id") or "") == parent and _text(u.get("status")).lower() in _UNIT_LIVE
               for u in units.values())


# --- the adapter's part -----------------------------------------------------------------------------------------


def _wait_of(exc: BaseException) -> Optional[float]:
    wait = getattr(exc, "retry_after", None)
    if wait is None:
        return None
    return wait.total_seconds() if hasattr(wait, "total_seconds") else float(wait)


def _gone(error: Any) -> bool:
    """Telegram's answer that the message is not there (deleted, or never this chat's)."""
    said = str(error or "").lower()
    return any(s in said for s in ("message to edit not found", "message to unpin not found",
                                    "message to pin not found", "message_id_invalid", "message not found"))


class SubagentCardsMixin:
    """The cards of this adapter's profile; listed before the harvested mixins."""

    # --- state -------------------------------------------------------------------------------------------------

    def _card_store(self) -> CardStore:
        store = self.__dict__.get("_hermes_card_store")
        if store is None:
            store = self.__dict__["_hermes_card_store"] = CardStore(
                Path(self._update_receipt_dir) / "telegram_subagent_cards.json")
        return store

    def _my_cards(self) -> list[Card]:
        """The cards this bot sent: after a token change, another bot's messages are not this bot's to touch."""
        me = self._bot_identity()
        return [c for c in self._card_store().cards.values() if c.bot == me]

    def _my_card(self, subagent_id: SubagentId) -> Optional[Card]:
        card = self._card_store().get(subagent_id)
        return card if card is not None and card.bot == self._bot_identity() else None

    def _card_lock(self, chat_id: ChatId) -> asyncio.Lock:
        """One lock per chat: a chat's cards reach Telegram one call at a time."""
        return self.__dict__.setdefault("_hermes_card_locks", {}).setdefault(str(chat_id), asyncio.Lock())

    def _card_pins(self) -> dict[tuple[str, str], float]:
        """``(chat, card message)`` -> when the bot asked to pin it, until its service message comes back."""
        return self.__dict__.setdefault("_hermes_card_pins", {})

    def _keep_card(self, card: Card) -> bool:
        try:
            self._card_store().put(card, time.time())
            return True
        except Exception:
            logger.warning("[%s] a subagent card could not be saved", self.name, exc_info=True)
            return False

    def _card_task(self, coro: Any) -> None:
        tasks = self.__dict__.setdefault("_hermes_card_tasks", set())
        task = asyncio.get_running_loop().create_task(coro)
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    # --- reports (on the gateway loop, in hook order) ----------------------------------------------------------

    def card_started(self, report: StartReport, place: Optional[Place], now: float) -> None:
        """A subagent started. ``place`` is given only to the adapter that received the turn it started in."""
        _CARD_ADAPTERS.add(self)
        card = self._card_store().get(report.subagent_id)
        owner_message = (place.message_id if place is not None and place.message_id.isdigit()
                         and (place.chat_id, place.message_id) in self._human_turns() else None)
        if card is not None:
            if card.bot != self._bot_identity():
                return
            if not card.same_child(report):
                logger.warning("[%s] a subagent start names a card of another conversation; ignored", self.name)
                return
            changed = card.started(report, now, in_turn=place is not None)
            if changed is card:
                return
            if changed.message_id is None and owner_message:
                changed = replace(changed, reply_to=owner_message)
        else:
            if place is None or not report.top_level:
                return
            changed = Card.new(report, place, bot=self._bot_identity(), reply_to=owner_message, now=now)
            # The profile the chat is routed to, as a tap on the card will be routed (slice 2 compares them).
            changed = replace(changed, profile=self._route_profile(place.chat_id, place.thread_id) or "")
        if not self._keep_card(changed):
            return  # a card the store cannot keep would be left pinned after a restart: none is shown
        self._card_task(self._show_card(changed.subagent_id))
        self._start_card_refresh()

    def card_stopped(self, report: StopReport, now: float) -> None:
        card = self._card_store().by_child_session(report.child_session_id)
        if card is None or card.bot != self._bot_identity():
            return
        changed = card.ended_as(report.state, now)
        if changed is not card and self._keep_card(changed):
            self._card_task(self._show_card(changed.subagent_id))

    # --- Telegram ------------------------------------------------------------------------------------------------

    def _cards_held(self, chat_id: ChatId) -> bool:
        return bool(self._send_flood_cooldown_remaining(chat_id))

    def _card_flooded(self, chat_id: ChatId, wait: Optional[float]) -> bool:
        """A flood refusal arms the chat's flood window, which ordinary sends observe too."""
        if wait is None:
            return False
        self._record_send_flood_cooldown(chat_id, wait)
        return True

    async def _show_card(self, subagent_id: SubagentId) -> None:
        """Make Telegram show the card as the store has it, one step at a time, keeping what each step achieved:
        a report that comes in meanwhile changes the state, never what Telegram shows."""
        first = self._my_card(subagent_id)
        if first is None:
            return
        async with self._card_lock(first.chat_id):
            for step in (self._send_or_edit_card, self._pin_card):
                card = self._my_card(subagent_id)
                if card is None or self._cards_held(card.chat_id):
                    return
                try:
                    view = await step(card)
                except Exception:
                    logger.warning("[%s] a subagent card could not be shown", self.name, exc_info=True)
                    view = replace(card, failures=card.failures + 1)
                current = self._my_card(subagent_id)
                if view is None or current is None:
                    return
                current = replace(current, message_id=view.message_id, rich=view.rich, shown=view.shown,
                                  pinned=view.pinned, pin_done=view.pin_done, failures=view.failures)
                if current.failures >= GIVE_UP_AFTER:
                    logger.error("[%s] Telegram keeps refusing a subagent card; it is left as it is", self.name)
                    if current.message_id is None:
                        self._card_store().drop(subagent_id)
                        return
                    current = replace(current, failures=0, pin_done=True, pinned=False if current.final else
                                      current.pinned, shown=render(current, time.time(), rich=current.rich))
                self._keep_card(current)
        if current.updated_at != first.updated_at or (first.message_id and not current.message_id):
            self._card_task(self._show_card(subagent_id))  # it changed meanwhile, or its message is gone

    async def _send_or_edit_card(self, card: Card) -> Optional[Card]:
        """The card with Telegram showing its current text, or ``None`` when it is forgotten."""
        now = time.time()
        if card.message_id is not None:
            text = render(card, now, rich=card.rich)
            return card if text == card.shown else await self._edit_card(card, text)
        text = render(card, now, rich=True)
        try:
            as_rich, _ = self._single_body(text, False)
        except ValueError:
            as_rich = False
        metadata: dict[str, Any] = {"thread_id": card.thread_id} if card.thread_id else {}
        turn = self._human_turns().get((card.chat_id, card.reply_to)) if card.reply_to else None
        if turn is not None:
            metadata = dict(turn.metadata)
        keyboard = card_markup(card)
        markup = keyboard if keyboard["inline_keyboard"] else None
        if as_rich:
            result = await self.send_single(card.chat_id, text, markup, metadata, reply_to=card.reply_to)
            refused = (not result.success and not result.retryable
                       and not (result.raw_response or {}).get("ambiguous_delivery"))
            if not refused:
                return self._sent(card, result, text, rich=True)
            logger.info("[%s] Telegram refused a rich subagent card: %s; sent as text", self.name, result.error)
        text = render(card, now, rich=False)
        result = await self.send_single(card.chat_id, text, markup, metadata, reply_to=card.reply_to, literal=True)
        return self._sent(card, result, text, rich=False)

    def _sent(self, card: Card, result: Any, text: str, *, rich: bool) -> Optional[Card]:
        if result.success:
            self._remember_bot_messages(card.chat_id, [result], (self._bot_message(card.chat_id, result.message_id)
                                                                  or {}).get("thread"), kind="card", rich=rich)
            return replace(card, message_id=str(result.message_id), rich=rich, shown=text, failures=0)
        if self._card_flooded(card.chat_id, result.retry_after) or result.retryable:
            return replace(card, failures=card.failures + 1)  # certainly not sent: the next refresh sends it
        logger.warning("[%s] a subagent card was not sent, and is forgotten: %s", self.name, result.error)
        self._card_store().drop(card.subagent_id)
        return None

    async def _edit_card(self, card: Card, text: str) -> Optional[Card]:
        from . import rich
        from .harvested.adapter_module import normalize_telegram_chat_id

        target = {"chat_id": normalize_telegram_chat_id(card.chat_id), "message_id": int(card.message_id or 0)}
        markup = card_markup(card)  # every edit sets the keyboard: Stop while working, none otherwise
        try:
            if card.rich:
                await self._bot.do_api_request("editMessageText", api_kwargs={
                    **target, "rich_message": {"markdown": rich.prepare_markdown(text)}, "reply_markup": markup})
            else:
                # Literal: the task is the model's words. None, not omitted, so no default parse mode applies.
                await self._bot.edit_message_text(text=text, parse_mode=None, reply_markup=markup, **target)
        except Exception as exc:
            if "message is not modified" in str(exc).lower():
                return replace(card, shown=text, failures=0)
            if _gone(exc):
                return self._card_gone(card)
            if not self._card_flooded(card.chat_id, _wait_of(exc)):
                logger.warning("[%s] a subagent card was not edited: %s", self.name, type(exc).__name__)
            return replace(card, failures=card.failures + 1)
        await self._record_sent_text(card.chat_id, card.message_id, text)
        return replace(card, shown=text, failures=0)

    def _card_gone(self, card: Card) -> Optional[Card]:
        """The owner deleted the card. A run that started in a turn gets a new card there; anything else is
        forgotten (a resume outside any turn has nowhere it may place one)."""
        if card.active and card.in_turn:
            logger.info("[%s] a subagent card is gone from the chat; its run gets a new one", self.name)
            return replace(card, message_id=None, pinned=False, pin_done=False, shown="", failures=0)
        logger.info("[%s] a subagent card is gone from the chat; it is forgotten", self.name)
        self._card_store().drop(card.subagent_id)
        return None

    async def _pin_card(self, card: Card) -> Card:
        """Pinned while active, unpinned once final, always by its message id."""
        from .harvested.adapter_module import normalize_telegram_chat_id

        if card.message_id is None:
            return card
        target = {"chat_id": normalize_telegram_chat_id(card.chat_id), "message_id": int(card.message_id)}
        key = (card.chat_id, card.message_id)
        if card.active and not card.pin_done:
            # Recorded first: if the answer is lost, or the gateway stops while waiting, it is still undone later.
            self._keep_card(replace(card, pinned=True))
            self._expect_pin_line(key)
            try:
                await self._bot.pin_chat_message(**target, disable_notification=True)
            except Exception as exc:
                self._card_pins().pop(key, None)
                if self._card_flooded(card.chat_id, _wait_of(exc)) or not self._is_bad_request_error(exc):
                    return replace(card, pinned=True, failures=card.failures + 1)  # asked again by the next refresh
                logger.warning("[%s] Telegram refused to pin a subagent card: %s", self.name, type(exc).__name__)
                return replace(card, pinned=False, pin_done=True)
            return replace(card, pinned=True, pin_done=True, failures=0)
        if card.final and card.pinned:
            try:
                await self._bot.unpin_chat_message(**target)
            except Exception as exc:
                if self._card_flooded(card.chat_id, _wait_of(exc)) or not self._is_bad_request_error(exc):
                    return replace(card, failures=card.failures + 1)  # may still be pinned: asked again
                logger.info("[%s] a subagent card was not unpinned: %s", self.name, type(exc).__name__)
            return replace(card, pinned=False, failures=0)
        return card

    def _expect_pin_line(self, key: tuple[str, str]) -> None:
        pins, now = self._card_pins(), time.monotonic()
        for stale in [k for k, at in pins.items() if now - at > PIN_LINE_SECS]:
            pins.pop(stale, None)
        pins[key] = now

    async def _on_card_pin_line(self, update: Any, context: Any) -> None:
        """The line Telegram adds to the chat for the bot's pin of a card: deleted, and seen by no one else."""
        from telegram.ext import ApplicationHandlerStop

        message = getattr(update, "message", None)
        pinned = getattr(message, "pinned_message", None)
        sender = getattr(message, "from_user", None)
        if message is None or pinned is None or sender is None or str(sender.id) != self._bot_identity():
            return
        key = (str(message.chat.id), str(pinned.message_id))
        pinned_at = self._card_pins().pop(key, None)
        if pinned_at is None or time.monotonic() - pinned_at > PIN_LINE_SECS:
            return
        try:
            await self._bot.delete_message(chat_id=message.chat.id, message_id=message.message_id)
        except Exception as exc:
            logger.info("[%s] the pin line of a subagent card stays: %s", self.name, type(exc).__name__)
        raise ApplicationHandlerStop

    # --- Stop (slice 2) ---------------------------------------------------------------------------------------------

    async def _handle_callback_query(self, update: Any, context: Any) -> None:
        query = getattr(update, "callback_query", None)
        if query is None or not str(getattr(query, "data", "") or "").startswith(STOP_PREFIX):
            return await super()._handle_callback_query(update, context)
        self._accept_update()
        answer, subagent_id = await self._card_stop(query)
        await self._answer_quietly(query, answer)  # at once: Telegram allows a callback only so long
        if subagent_id is not None:
            from tools.delegate_tool_registry import interrupt_subagent

            if not await asyncio.to_thread(interrupt_subagent, subagent_id):
                logger.info("[%s] a stopped subagent had already ended; its outcome comes as it is", self.name)

    def _tap_profile(self, chat_id: str, thread_id: Any) -> Optional[str]:
        """The profile a tap here is routed to, as a text would be; ``None`` when no route resolves."""
        try:
            source = self.build_source(chat_id=chat_id, chat_type="dm", user_id=chat_id,
                                       thread_id=str(thread_id) if thread_id else None)
        except Exception:
            return None
        return getattr(source, "profile", None) or ""

    def _root_dm_is_lobby(self, chat_id: str, thread_id: Any) -> bool:
        """``extra.ignore_root_dm``: a private chat with DM topics drops root texts, so its root takes no taps
        either (``_root_lobby_key``)."""
        return bool(self.config.extra.get("ignore_root_dm", False) and thread_id is None
                    and chat_id in getattr(self, "_dm_topic_chat_ids", ()))

    @staticmethod
    def _still_stoppable(card: Card) -> bool:
        """Whether the subagent Hermes runs under the card's id is the card's own, and not yet finishing: Hermes
        closes its steering before it builds the result (``_close_subagent_steering``), and an id may be reused
        by another conversation's child."""
        from tools.delegate_tool_registry import _active_subagents, _active_subagents_lock

        with _active_subagents_lock:
            record = _active_subagents.get(card.subagent_id)
            return bool(record and record.get("accepting_steer", True) and card.parent_session_id
                        and str(record.get("owner_agent_session_id") or "") == card.parent_session_id)

    async def _card_stop(self, query: Any) -> tuple[Optional[str], Optional[SubagentId]]:
        """A tap on a card's Stop: what Telegram shows the user who tapped, and the subagent to interrupt once that
        answer is given. The card is marked stopping first, so it shows the stop at once."""
        cb = self._callback_ctx(query)
        message = query.message
        card = next((c for c in self._my_cards() if c.stop_token and STOP_PREFIX + c.stop_token == query.data), None)
        lang = card.lang if card is not None else "en"
        if str(cb.get("chat_type") or "") != "private" or message is None:
            return _say("not_here", lang), None
        chat_id, thread_id = str(cb["chat_id"]), self._effective_message_thread_id(message)
        if not self._actor_admitted(query.from_user, chat_id, thread_id) or self._root_dm_is_lobby(chat_id, thread_id):
            return _say("not_allowed", lang), None
        # Telegram does not promise that a query's message holds a button with that data: the card must be this one,
        # and the chat must still be routed to the profile it was made for.
        if (card is None or card.chat_id != chat_id or card.message_id != str(message.message_id)
                or (card.thread_id or None) != (str(thread_id) if thread_id else None)
                or self._tap_profile(chat_id, thread_id) != (card.profile or "")):
            return _say("not_this_card", lang), None
        if card.state is CardState.STOPPING:
            return _say("already_stopping", lang), None
        if card.state is not CardState.WORKING or not self._still_stoppable(card):
            return _say("finished", lang), None
        if not self._keep_card(card.stopping(time.time())):
            return _say("try_again", lang), None
        self._card_task(self._show_card(card.subagent_id))
        logger.info("[%s] a subagent is stopped from its card", self.name)
        return _say("stop_sent", lang), card.subagent_id

    # --- refresh and settling -------------------------------------------------------------------------------------

    def _start_card_refresh(self) -> None:
        task = self.__dict__.get("_hermes_card_refresh")
        if task is None or task.done():
            self.__dict__["_hermes_card_refresh"] = asyncio.get_running_loop().create_task(self._refresh_cards())

    def _cards_to_watch(self, now: float) -> list[Card]:
        return [c for c in self._my_cards() if c.active or c.needs_telegram(now)]

    async def _refresh_cards(self, interval: float = REFRESH_SECS) -> None:
        """While any card is active or Telegram does not show it yet: every ``interval``, the cards as Hermes'
        registries show them, and Telegram brought in line."""
        while self._cards_to_watch(time.time()):
            await asyncio.sleep(interval)
            if getattr(self, "_bot", None) is None:
                return  # disconnected; the next connect settles what is left
            try:
                self.refresh_cards_once(time.time())
            except Exception:
                logger.warning("[%s] subagent cards were not refreshed", self.name, exc_info=True)

    def refresh_cards_once(self, now: float) -> None:
        watched = self._cards_to_watch(now)
        if not watched:
            return
        try:
            live, units = _registries()
        except Exception:
            logger.warning("[%s] Hermes' subagent registries could not be read", self.name, exc_info=True)
            live, units = {}, None
        for card in watched:
            changed = card
            if card.active and units is not None:
                unit = _unit_of(card, units)
                finished = (_finished_outcome(card, unit) if unit and card.state is CardState.ENDED
                            and _text(unit.get("status")).lower() in _UNIT_STATUS else None)
                changed = card.observed(live.get(card.subagent_id), unit, _parent_busy(card, live, units), now,
                                        finished)
                if changed is not card and not self._keep_card(changed):
                    changed = card
            if changed.needs_telegram(now):
                self._card_task(self._show_card(changed.subagent_id))

    async def connect(self, *args: Any, **kwargs: Any) -> bool:
        connected = await super().connect(*args, **kwargs)
        if connected:
            _CARD_ADAPTERS.add(self)
            if not self.__dict__.get("_hermes_cards_settled"):
                self.__dict__["_hermes_cards_settled"] = True
                self.settle_cards(time.time())
        return connected

    def settle_cards(self, now: float) -> None:
        """Cards a process before this one left active (their subagents' process is gone), and any Telegram does
        not show as they are: settled, then brought in line."""
        for card in self._my_cards():
            if card.active and card.updated_at < now:
                self._keep_card(card.settled(now))
        if self._cards_to_watch(now):
            for card in self._cards_to_watch(now):
                self._card_task(self._show_card(card.subagent_id))
            self._start_card_refresh()

    def _register_handlers(self, app: Any) -> None:
        super()._register_handlers(app)
        from telegram.ext import MessageHandler, filters

        app.add_handler(MessageHandler(filters.StatusUpdate.PINNED_MESSAGE, self._on_card_pin_line), group=PIN_GROUP)
