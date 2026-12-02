"""Subagent cards (docs/subagent-card.md, slice 1): one card message per subagent Lumi starts in a private chat,
kept up to date from Hermes' delegation lifecycle and pinned while its subagent runs.

- ``subagent_start`` and ``subagent_stop`` (hermes-agent@28ef6e4 ``tools/delegate_tool.py:394-402``,
  ``tools/delegate_tool_results.py:361-391``) report to the live adapter. A hook parses its arguments here, at the
  boundary, and hands the report to the gateway loop at once: ``subagent_start`` blocks the delegation until it
  returns. Reports reach the loop in the order the hooks fired (``call_soon_threadsafe``).
- A card is one ``subagent_id``. A start for a subagent that already has a card goes to that card, whatever turn
  or tick it fires in (``continue`` and ``auto_resume`` keep the id). A new subagent gets a card only when it is
  top-level and the hook's session context names a turn of a Telegram private chat: the owner's own message or
  an event Hermes starts there. A card started by the owner's message replies to it.
- ``subagent_stop`` fires only when a subagent's unit is finalized, and not at all for stalled, crashed,
  cancelled or unstarted units, so while a card is active the adapter also reads Hermes' live registries
  (``list_active_subagents``, ``list_async_delegations``) every ``REFRESH_SECS``.
- A card is pinned exactly while it is active, by its message id and silently. The line Telegram adds to the
  chat for that pin comes back as a ``pinned_message`` update from the bot itself; it is deleted.
- A final state is terminal for its run; a ``subagent_start`` for a final card starts the card's next run.
- Cards are kept in ``telegram_subagent_cards.json`` under the profile's Hermes home. A card still active when the
  gateway starts was left by the process before it: it is settled (stopped, or never started) and unpinned.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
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
PIN_LINE_SECS = 60.0  # how long a pin's service message is expected after the pin
CARD_MEMORY = 500
TASK_LINE_CHARS = 80
TASK_DETAIL_CHARS = 2000
PIN_GROUP = -6  # the pin's service message, before Hermes' own handlers (group 0)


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
# A unit's stops are queued to the loop before its status turns terminal: its status decides only once they
# had time to arrive, so a stop's own outcome is never overwritten by the unit's coarser one.
UNIT_SETTLE_SECS = 5.0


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
    """Where a new card goes: the private chat and topic of the turn the hook fired in, the owner's message
    when the turn has one, the profile, and the profile's language."""

    chat_id: ChatId
    thread_id: Optional[str]
    message_id: str
    profile: str
    lang: str

    @classmethod
    def current(cls) -> Optional["Place"]:
        """The Telegram private-chat turn in this context, or ``None`` (another platform, a group, a scheduled
        run, no turn at all)."""
        from gateway.session_context import get_session_env

        if get_session_env("HERMES_SESSION_PLATFORM", "") != "telegram" or get_session_env("HERMES_CRON_SESSION", ""):
            return None
        chat_id = get_session_env("HERMES_SESSION_CHAT_ID", "")
        if get_session_env("HERMES_SESSION_CHAT_TYPE", "") != "dm" or not chat_id.lstrip("-").isdigit() \
                or int(chat_id) <= 0:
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
    """One subagent's card. Transitions return a new card; ``updated_at`` says when it last changed."""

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
    ended_at: Optional[float] = None
    delegation_id: Optional[str] = None
    last_tool: str = ""
    tool_calls: int = 0
    message_id: Optional[MessageId] = None
    rich: bool = True
    pinned: bool = False
    shown: str = ""  # the text Telegram shows now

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
                   parent_turn_id=report.parent_turn_id, state=CardState.QUEUED, started_at=now, updated_at=now)

    def started(self, report: StartReport, now: float) -> "Card":
        """``subagent_start`` again: a continue or a resume starts the next run of a final card; for an active
        one it is a repeat."""
        if self.active:
            return self
        return replace(self, state=CardState.QUEUED, runs=self.runs + 1, started_at=now, updated_at=now,
                       ended_at=None, delegation_id=None, last_tool="", tool_calls=0,
                       child_session_id=report.child_session_id or self.child_session_id,
                       parent_session_id=report.parent_session_id or self.parent_session_id,
                       task=report.task or self.task)

    def ended_as(self, state: CardState, now: float) -> "Card":
        """A final state for this run; a card already final keeps its own."""
        if self.final or state not in FINAL:
            return self
        return replace(self, state=state, ended_at=self.ended_at or now, updated_at=now)

    def stopping(self, now: float) -> "Card":
        return replace(self, state=CardState.STOPPING, updated_at=now) if self.state is CardState.WORKING else self

    def observed(self, live: Optional[dict[str, Any]], unit: Optional[dict[str, Any]], parent_busy: bool,
                 now: float) -> "Card":
        """The card as Hermes' registries show it: ``live`` is its subagent's record among the running ones,
        ``unit`` the background unit of its current run, ``parent_busy`` whether any other subagent or unit of
        the same parent session still runs."""
        if self.final:
            return self
        unit_status = _text((unit or {}).get("status")).lower()
        unit_done_at = (unit or {}).get("completed_at")
        if (unit and unit_status in _UNIT_STATUS and isinstance(unit_done_at, (int, float))
                and now - unit_done_at >= UNIT_SETTLE_SECS):
            # The unit ended where subagent_stop does not fire (stalled, crashed, cancelled), or its stop would
            # have arrived by now: this run is over.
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

_MARKDOWN_PUNCTUATION = set("\\`*_{}[]()#+-.!|~<>$=")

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
        "activity": "{tool}, {calls} tool calls",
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
        "activity": "{tool}, вызовов инструментов: {calls}",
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
    },
}
KEY_PREFIX = "hermes_telegram.card."


def locale_packs() -> dict[str, dict[str, str]]:
    """The language packs ``register_locale`` takes: flat ``dotted.key: text`` per language."""
    return {lang: {KEY_PREFIX + key: text for key, text in texts.items()} for lang, texts in TEXTS.items()}


def _say(key: str, lang: str, **kwargs: Any) -> str:
    """Hermes' ``t()`` in ``lang`` (English when it has no such text), else this module's own English."""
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
    return line if len(line) <= limit else line[: limit - 3].rstrip() + "..."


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
    """The card's Markdown: the task on the first line, so the pinned bar names the work; the state below it;
    the details in a block the client opens (``rich``), or as plain lines when the card is not a rich message."""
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
    if not rich:
        return "\n".join([_one_line(task, TASK_LINE_CHARS), _status_line(card, lang), "",
                          _one_line(task, TASK_DETAIL_CHARS), ", ".join(facts), id_label.replace("\0", subagent_id)])
    return "\n".join([
        "**" + escape(_one_line(task, TASK_LINE_CHARS)) + "**",
        escape(_status_line(card, lang)),
        "",
        f"<details><summary>{escape(_say('details', lang))}</summary>",
        "",
        escape(_one_line(task, TASK_DETAIL_CHARS)),
        "",
        escape(", ".join(facts)),
        "",
        escape(id_label).replace("\0", f"`{subagent_id}`"),
        "</details>",
    ])


# --- the store ------------------------------------------------------------------------------------------------


class CardStore:
    """The cards of one profile's Hermes home, by subagent id, persisted as one JSON file. At most
    ``CARD_MEMORY`` are kept; the oldest inactive one is dropped first."""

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

    def active(self) -> list[Card]:
        return [c for c in self.cards.values() if c.active]

    def put(self, card: Card) -> None:
        """Keep ``card``; ``OSError`` when it could not be saved (the card is kept in memory either way)."""
        cards = self.cards
        cards.pop(card.subagent_id, None)
        cards[card.subagent_id] = card
        while len(cards) > self.limit:
            victim = next((sid for sid, c in cards.items() if c.final), next(iter(cards)))
            cards.pop(victim)
        self._save()

    def drop(self, subagent_id: SubagentId) -> None:
        if self.cards.pop(subagent_id, None) is not None:
            self._save()

    def _save(self) -> None:
        from utils import atomic_json_write

        self.path.parent.mkdir(parents=True, exist_ok=True)
        atomic_json_write(self.path, {sid: card.to_json() for sid, card in self.cards.items()})


# --- hooks ------------------------------------------------------------------------------------------------------


def _post(handler_name: str, *args: Any) -> None:
    """Hand a report to the live adapter's ``handler_name`` on the gateway loop, without waiting."""
    from .turn import TurnRefused, live_adapter

    try:
        runner, adapter = live_adapter()
    except TurnRefused:
        return  # no Telegram gateway in this process (the CLI, a test)
    handler = getattr(adapter, handler_name, None)
    loop = getattr(runner, "_gateway_loop", None)
    if handler is None or loop is None or not loop.is_running():
        return
    loop.call_soon_threadsafe(handler, *args)


def on_subagent_start(**kwargs: Any) -> None:
    """``subagent_start``: runs on the delegating agent's thread, before the child runs; never raises."""
    try:
        report = StartReport.parse(kwargs)
        if report is not None:
            _post("card_started", report, Place.current(), time.time())
    except Exception:
        logger.warning("[Telegram] A subagent's start did not reach its card", exc_info=True)


def on_subagent_stop(**kwargs: Any) -> None:
    """``subagent_stop``: runs on the thread that ran the subagent's unit; never raises."""
    try:
        report = StopReport.parse(kwargs)
        if report is not None:
            _post("card_stopped", report, time.time())
    except Exception:
        logger.warning("[Telegram] A subagent's end did not reach its card", exc_info=True)


def register_card_hooks(ctx: Any) -> None:
    """The hooks and the cards' texts, in English and Russian (other languages fall back to English)."""
    ctx.register_hook("subagent_start", on_subagent_start)
    ctx.register_hook("subagent_stop", on_subagent_stop)
    for lang, catalog in locale_packs().items():
        ctx.register_locale(lang, catalog)


# --- the adapter's part -----------------------------------------------------------------------------------------


def _registries() -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Running subagents by id and background units by delegation id, as Hermes lists them now."""
    from tools.async_delegation import list_async_delegations
    from tools.delegate_tool_registry import list_active_subagents

    live = {str(r.get("subagent_id")): r for r in list_active_subagents() if r.get("subagent_id")}
    units = {str(u.get("delegation_id")): u for u in list_async_delegations() if u.get("delegation_id")}
    return live, units


def _parent_busy(card: Card, live: dict[str, dict[str, Any]], units: dict[str, dict[str, Any]]) -> bool:
    """Whether anything else the card's parent session started still runs."""
    parent = card.parent_session_id
    if not parent:
        return False
    if any(sid != card.subagent_id and str(r.get("owner_agent_session_id") or "") == parent for sid, r in live.items()):
        return True
    return any(str(u.get("parent_session_id") or "") == parent and _text(u.get("status")).lower() in _UNIT_LIVE
               for u in units.values())


class SubagentCardsMixin:
    """The cards of this adapter's profile; listed before the harvested mixins."""

    # --- state -------------------------------------------------------------------------------------------------

    def _card_store(self) -> CardStore:
        store = self.__dict__.get("_hermes_card_store")
        if store is None:
            store = self.__dict__["_hermes_card_store"] = CardStore(
                Path(self._update_receipt_dir) / "telegram_subagent_cards.json")
        return store

    def _card_lock(self, chat_id: ChatId) -> asyncio.Lock:
        """One lock per chat: a chat's cards reach Telegram one call at a time."""
        return self.__dict__.setdefault("_hermes_card_locks", {}).setdefault(str(chat_id), asyncio.Lock())

    def _card_pins(self) -> dict[tuple[str, str], float]:
        """``(chat, card message)`` -> when the bot pinned it, until its service message comes back."""
        return self.__dict__.setdefault("_hermes_card_pins", {})

    def _keep_card(self, card: Card) -> bool:
        try:
            self._card_store().put(card)
            return True
        except Exception:
            logger.warning("[%s] a subagent card could not be saved", self.name, exc_info=True)
            return False

    def _spawn(self, coro: Any) -> None:
        tasks = self.__dict__.setdefault("_hermes_card_tasks", set())
        task = asyncio.get_running_loop().create_task(coro)
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    # --- reports (on the gateway loop, in hook order) ----------------------------------------------------------

    def card_started(self, report: StartReport, place: Optional[Place], now: float) -> None:
        store = self._card_store()
        card = store.get(report.subagent_id)
        if card is not None:
            changed = card.started(report, now)
            if changed is card:
                return
        else:
            if place is None or not report.top_level:
                return
            owner_message = (place.message_id if place.message_id.isdigit()
                             and (place.chat_id, place.message_id) in self._human_turns() else None)
            changed = Card.new(report, place, bot=self._bot_identity(), reply_to=owner_message, now=now)
        if not self._keep_card(changed) and card is None:
            return  # a card the store cannot keep would be left pinned after a restart: none is sent
        self._spawn(self._show_card(changed.subagent_id))
        self._start_card_refresh()

    def card_stopped(self, report: StopReport, now: float) -> None:
        card = self._card_store().by_child_session(report.child_session_id)
        if card is None:
            return
        changed = card.ended_as(report.state, now)
        if changed is not card:
            self._keep_card(changed)
            self._spawn(self._show_card(changed.subagent_id))

    # --- Telegram ------------------------------------------------------------------------------------------------

    async def _show_card(self, subagent_id: SubagentId) -> None:
        """Make Telegram show the card as the store has it: sent, edited, pinned or unpinned."""
        card = self._card_store().get(subagent_id)
        if card is None:
            return
        store = self._card_store()
        async with self._card_lock(card.chat_id):
            card = store.get(subagent_id)  # it may have changed while this waited
            holds = self.__dict__.setdefault("_hermes_card_hold", {})
            if card is None or time.monotonic() < holds.get(card.chat_id, 0):
                return
            try:
                view = await self._send_or_edit_card(card)
                if view is None:
                    return
                # A report may have come in meanwhile: only what Telegram now shows is taken from the view.
                current = self._with_view(store.get(subagent_id), view)
                if current is None:
                    return
                view = await self._pin_card(current)
                current = self._with_view(store.get(subagent_id), view)
            except Exception:
                logger.warning("[%s] a subagent card could not be shown", self.name, exc_info=True)
                return
            if current is None:
                return
            self._keep_card(current)
        if current.updated_at != card.updated_at:
            self._spawn(self._show_card(subagent_id))  # it changed while it was being shown

    @staticmethod
    def _with_view(card: Optional[Card], view: Card) -> Optional[Card]:
        """``card`` with what Telegram shows of it, as ``view`` found it."""
        if card is None:
            return None
        return replace(card, message_id=view.message_id, rich=view.rich, shown=view.shown, pinned=view.pinned)

    def _hold_cards(self, chat_id: ChatId, exc: Exception) -> bool:
        """A flood refusal holds the chat's card calls for Telegram's ``retry_after``."""
        retry_after = getattr(exc, "retry_after", None)
        if retry_after is None:
            return False
        seconds = retry_after.total_seconds() if hasattr(retry_after, "total_seconds") else float(retry_after)
        self.__dict__.setdefault("_hermes_card_hold", {})[str(chat_id)] = time.monotonic() + seconds
        return True

    async def _send_or_edit_card(self, card: Card) -> Optional[Card]:
        """The card with Telegram showing its current text, or ``None`` when its message is gone."""
        now = time.time()
        if card.message_id is None:
            text = render(card, now, rich=True)
            try:
                as_rich, _ = self._single_body(text, False)
            except ValueError:
                as_rich = False
            if not as_rich:
                text = render(card, now, rich=False)
            metadata: dict[str, Any] = {"thread_id": card.thread_id} if card.thread_id else {}
            turn = self._human_turns().get((card.chat_id, card.reply_to)) if card.reply_to else None
            if turn is not None:
                metadata = dict(turn.metadata)
            result = await self.send_single(card.chat_id, text, None, metadata, reply_to=card.reply_to)
            if not result.success:
                if getattr(result, "retryable", False):  # certainly not sent: the next refresh tries again
                    logger.info("[%s] a subagent card was not sent yet: %s", self.name, result.error)
                    return card
                logger.warning("[%s] a subagent card was not sent, and is forgotten: %s", self.name, result.error)
                self._card_store().drop(card.subagent_id)
                return None
            mine = self._bot_message(card.chat_id, result.message_id) or {}
            self._remember_bot_messages(card.chat_id, [result], mine.get("thread"), kind="card", rich=mine.get("rich"))
            return replace(card, message_id=str(result.message_id), rich=bool(mine.get("rich", as_rich)), shown=text)
        text = render(card, now, rich=card.rich)
        if text == card.shown:
            return card
        return await self._edit_card(card, text)

    async def _edit_card(self, card: Card, text: str) -> Optional[Card]:
        from .harvested.adapter_module import normalize_telegram_chat_id
        from .harvested.telegram_split import quotable_text
        from . import rich

        target = {"chat_id": normalize_telegram_chat_id(card.chat_id), "message_id": int(card.message_id or 0)}
        try:
            if card.rich:
                await self._bot.do_api_request("editMessageText", api_kwargs={
                    **target, "rich_message": {"markdown": rich.prepare_markdown(text)}})
            else:
                await self._bot.edit_message_text(text=self.format_message(text), parse_mode="MarkdownV2", **target)
        except Exception as exc:
            said = str(exc).lower()
            if "message is not modified" in said:
                return replace(card, shown=text)
            if "message to edit not found" in said or "message_id_invalid" in said:
                logger.info("[%s] a subagent card is gone from the chat; it is forgotten", self.name)
                self._card_store().drop(card.subagent_id)
                return None
            if not self._hold_cards(card.chat_id, exc):
                logger.warning("[%s] a subagent card was not edited: %s", self.name, type(exc).__name__)
            return card
        await self._record_sent_text(card.chat_id, card.message_id, text if card.rich else quotable_text(text))
        return replace(card, shown=text)

    async def _pin_card(self, card: Card) -> Card:
        """Pinned exactly while active, by message id."""
        if card.message_id is None or card.active == card.pinned:
            return card
        key = (card.chat_id, card.message_id)
        if card.active:
            self._card_pins()[key] = time.monotonic()  # its line may come back before the call returns
        result = await self.pin(card.chat_id, card.message_id, pinned=card.active)
        if card.active:
            if not result.success:
                self._card_pins().pop(key, None)
                logger.warning("[%s] a subagent card was not pinned: %s", self.name, result.error)
                return card
            return replace(card, pinned=True)
        if not result.success:  # already unpinned by the owner, or gone: nothing left to undo
            logger.info("[%s] a subagent card was not unpinned: %s", self.name, result.error)
        return replace(card, pinned=False)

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

    # --- refresh and settling -------------------------------------------------------------------------------------

    def _start_card_refresh(self) -> None:
        task = self.__dict__.get("_hermes_card_refresh")
        if task is None or task.done():
            self.__dict__["_hermes_card_refresh"] = asyncio.get_running_loop().create_task(self._refresh_cards())

    async def _refresh_cards(self, interval: float = REFRESH_SECS) -> None:
        """While any card is active: every ``interval``, the cards as Hermes' registries show them."""
        while self._card_store().active():
            await asyncio.sleep(interval)
            if getattr(self, "_bot", None) is None:
                return  # disconnected; the next start settles what is left
            try:
                self.refresh_cards_once(time.time())
            except Exception:
                logger.warning("[%s] subagent cards were not refreshed", self.name, exc_info=True)

    def refresh_cards_once(self, now: float) -> None:
        try:
            live, units = _registries()
        except Exception:
            logger.warning("[%s] Hermes' subagent registries could not be read", self.name, exc_info=True)
            return
        for card in self._card_store().active():
            unit = units.get(card.delegation_id) if card.delegation_id else None
            changed = card.observed(live.get(card.subagent_id), unit, _parent_busy(card, live, units), now)
            if changed is not card:
                self._keep_card(changed)
            if changed is not card or render(changed, now, rich=changed.rich) != changed.shown:
                self._spawn(self._show_card(changed.subagent_id))

    async def connect(self, *args: Any, **kwargs: Any) -> bool:
        connected = await super().connect(*args, **kwargs)
        if connected and not self.__dict__.get("_hermes_cards_settled"):
            self.__dict__["_hermes_cards_settled"] = True
            self.settle_cards(time.time())
        return connected

    def settle_cards(self, now: float) -> None:
        """Cards a process before this one left active: their subagents' process is gone."""
        for card in self._card_store().active():
            if card.bot == self._bot_identity() and card.updated_at < now:
                self._keep_card(card.settled(now))
                self._spawn(self._show_card(card.subagent_id))

    def _register_handlers(self, app: Any) -> None:
        super()._register_handlers(app)
        from telegram.ext import MessageHandler, filters

        app.add_handler(MessageHandler(filters.StatusUpdate.PINNED_MESSAGE, self._on_card_pin_line), group=PIN_GROUP)
