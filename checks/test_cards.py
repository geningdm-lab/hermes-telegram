"""Subagent cards (docs/subagent-card.md, slice 1; hermes_telegram/cards.py): the card's states, its text, its
store, and the adapter sending, editing, pinning and unpinning it, on the composed adapter with the recording
Bot API client of checks/fake_bot.py. The hooks' arguments and the registries' records are checked against the
pinned Hermes' own code.
"""

import ast
import asyncio
import inspect
import textwrap
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest
from telegram.error import BadRequest, RetryAfter
from telegram.ext import ApplicationHandlerStop

from checks.fake_bot import OWNER, build_adapter
from hermes_telegram.cards import Card, CardState, CardStore, Place, StartReport, StopReport, render
from hermes_telegram.turn import AdmittedTurn

T0 = 1_000_000.0


def _report(sid: str = "sa-1", **kw: Any) -> StartReport:
    args = {"child_subagent_id": sid, "child_session_id": f"cs-{sid}", "child_goal": "Find sources on X",
            "child_role": "leaf", "parent_session_id": "parent", "parent_turn_id": "turn-1", **kw}
    report = StartReport.parse(args)
    assert report is not None
    return report


def _place(message_id: str = "40", lang: str = "en", thread_id: Any = None) -> Place:
    return Place(chat_id=OWNER, thread_id=thread_id, message_id=message_id, profile="", lang=lang)


def _card(**kw: Any) -> Card:
    return replace(Card.new(_report(), _place(), bot="1", reply_to="40", now=T0), **kw)


# --- the model ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("status, state", [
    ("completed", CardState.DONE), ("interrupted", CardState.STOPPED), ("failed", CardState.FAILED),
    ("timeout", CardState.FAILED),
    ("finished_somehow", CardState.UNKNOWN),  # a status this build does not know is never shown as done
])
def test_a_stop_status_becomes_the_cards_final_state(status, state):
    assert StopReport.parse({"child_session_id": "cs", "child_status": status}).state is state


LIVE = {"subagent_id": "sa-1", "delegation_id": "d-1", "last_tool": "web_search", "tool_count": 7}


@pytest.mark.parametrize("state, live, unit, parent_busy, now, expected", [
    # Running: the registry lists it.
    (CardState.QUEUED, LIVE, None, False, T0 + 1, CardState.WORKING),
    # Gone from the registry: it ended, how is not known until its unit is finalized.
    (CardState.WORKING, None, None, True, T0 + 1, CardState.ENDED),
    # Continued while its first unit still joins its siblings: see the start test below.
    # Queued behind its siblings: still waiting while anything of its parent runs.
    (CardState.QUEUED, None, None, True, T0 + 3600, CardState.QUEUED),
    # Nothing runs it and nothing of its parent runs: it never started.
    (CardState.QUEUED, None, None, False, T0 + 59, CardState.QUEUED),
    (CardState.QUEUED, None, None, False, T0 + 60, CardState.NOT_STARTED),
    # A stalled unit's subagent may still be listed: the stall decides (no subagent_stop comes).
    (CardState.WORKING, LIVE, {"status": "stalled", "completed_at": T0}, True, T0 + 5, CardState.STALLED),
    # A unit that just turned terminal waits for its stops, which are queued before it.
    (CardState.WORKING, None, {"status": "error", "completed_at": T0}, False, T0 + 4, CardState.ENDED),
    (CardState.WORKING, LIVE, {"status": "error", "completed_at": T0}, False, T0 + 5, CardState.FAILED),
    # A subagent that had finished before its unit stalled keeps its own outcome, or none rather than the stall's.
    (CardState.ENDED, None, {"status": "stalled", "completed_at": T0}, True, T0 + 5, CardState.UNKNOWN),
    # A batch's "completed" says nothing per subagent: its stop decides, or it ends unknown.
    (CardState.ENDED, None, {"status": "completed", "completed_at": T0}, False, T0 + 119, CardState.ENDED),
    (CardState.ENDED, None, {"status": "completed", "completed_at": T0}, False, T0 + 120, CardState.UNKNOWN),
])
def test_the_registries_move_an_active_card(state, live, unit, parent_busy, now, expected):
    card = _card(state=state, ended_at=T0 if state is CardState.ENDED else None, delegation_id="d-1")
    assert card.observed(live, unit, parent_busy, now).state is expected


def test_a_final_card_is_not_moved_by_a_later_report():
    # A late stop after a forced finalization, or a refresh racing a hook, changes nothing.
    done = _card(state=CardState.STALLED, ended_at=T0)
    assert done.ended_as(CardState.DONE, T0 + 1) is done
    assert done.observed(LIVE, None, True, T0 + 1) is done


def test_a_finished_subagent_keeps_the_outcome_its_stalled_unit_recorded():
    ended = _card(state=CardState.ENDED, ended_at=T0, delegation_id="d-1")
    assert ended.observed(None, {"status": "stalled", "completed_at": T0}, True, T0 + 5,
                          finished=CardState.DONE).state is CardState.DONE


@pytest.mark.parametrize("state", [CardState.DONE, CardState.ENDED])
def test_a_start_for_an_ended_card_is_its_next_run_and_a_repeat_changes_nothing(state):
    # continue and auto_resume keep the subagent_id; the card runs again instead of a second card. A child
    # continued while its first unit still joins its siblings is ended, not final, when the new start comes.
    done = _card(state=state, ended_at=T0 + 30, message_id="900", tool_calls=7, last_tool="x", pin_done=True)
    again = done.started(_report(), T0 + 100, in_turn=False)
    assert (again.state, again.runs, again.message_id, again.tool_calls, again.ended_at, again.pin_done) == \
        (CardState.QUEUED, 2, "900", 0, None, False)
    assert again.started(_report(), T0 + 101, in_turn=False) is again


def test_a_card_left_active_by_a_restart_is_settled():
    assert _card(state=CardState.QUEUED).settled(T0).state is CardState.NOT_STARTED
    assert _card(state=CardState.WORKING).settled(T0).state is CardState.STOPPED


# --- the text -------------------------------------------------------------------------------------------------


def test_the_card_names_its_task_first_and_hides_the_details():
    card = _card(state=CardState.WORKING, last_tool="web_search", tool_calls=7)
    text = render(card, T0 + 185, rich=True)
    lines = text.splitlines()
    assert lines[0] == "**Find sources on X**"  # the pinned bar names the work
    assert lines[1] == "working: 7 tool calls, last: web\\_search"
    details = text[text.index("<details>"):]
    assert "Running for 3 min" in details and details.endswith("</details>")
    assert details.index("`sa-1`") < details.index("Find sources on X")  # the id before the full task


def test_a_long_task_leaves_the_id_in_what_hermes_keeps_for_a_reply():
    # Hermes keeps 2000 characters of a sent text; a reply must still carry the subagent id (S7).
    card = Card.new(_report(child_goal="Read the long paper " * 300), _place(), bot="1",
                    reply_to=None, now=T0)
    for rich in (True, False):
        text = render(card, T0, rich=rich)
        assert len(text) <= 1900 and "sa-1" in text


def test_the_card_speaks_the_profiles_language():
    card = Card.new(_report(), _place(lang="ru"), bot="1", reply_to=None, now=T0)
    text = render(card, T0 + 30, rich=True)
    assert text.splitlines()[1] == "ждёт запуска" and "Работает меньше минуты" in text


def test_a_task_cannot_add_markup_to_the_card():
    # The task is the model's words: shown as text, never as a button, a link or a heading.
    card = Card.new(_report(child_goal="# Hi <tg-button>x</tg-button> [a](http://e) **b** $5"), _place(),
                    bot="1", reply_to=None, now=T0)
    first = render(card, T0, rich=True).splitlines()[0]
    assert first == "**\\# Hi \\<tg\\-button\\>x\\</tg\\-button\\> [a\\](http://e) \\*\\*b\\*\\* \\$5**"


async def test_a_task_with_brackets_and_parentheses_still_goes_rich(tmp_path):
    # Review slice 1 (e2e): an escaped "[" or "(" opened LaTeX maths, and the card fell back to plain text.
    adapter = build_adapter(tmp_path)
    # (A task that itself holds LaTeX, "\\(x\\)", trips Telegram Desktop's guard for maths in details and goes as
    # literal text: still the task, word for word.)
    card = Card.new(_report(child_goal="Find X [in:token] (today) [a](b)"), _place(), bot="1", reply_to=None, now=T0)
    as_rich, body = adapter._single_body(render(card, T0, rich=True), False)
    assert as_rich and "$" not in body


def test_a_card_that_is_not_rich_has_no_details_block_and_no_escapes():
    # It goes as literal text: escapes would show.
    card = Card.new(_report(child_goal="[report](https://example.org) *now*"), _place(), bot="1",
                    reply_to=None, now=T0)
    text = render(card, T0, rich=False)
    assert "<details>" not in text and text.splitlines()[0] == "[report](https://example.org) *now*"


# --- the store ------------------------------------------------------------------------------------------------


def _shown(card: Card) -> Card:
    """The card as Telegram shows it already."""
    return replace(card, message_id="900", pin_done=True, shown=render(card, T0, rich=True))


def test_the_store_outlives_a_restart_and_drops_only_finished_cards_telegram_shows(tmp_path):
    # A card that is active, still pinned or not shown yet may own a pin: never dropped.
    path = tmp_path / "telegram_subagent_cards.json"
    store = CardStore(path, limit=1)
    store.put(_card(subagent_id="active"), T0)
    store.put(_shown(_card(subagent_id="done", state=CardState.DONE, ended_at=T0)), T0)
    store.put(_card(subagent_id="still-pinned", state=CardState.DONE, ended_at=T0, pinned=True), T0)
    assert sorted(CardStore(path, limit=1).cards) == ["active", "still-pinned"]


def test_a_card_the_store_could_not_save_is_not_kept(tmp_path):
    store = CardStore(tmp_path / "telegram_subagent_cards.json")
    store.put(_card(subagent_id="kept"), T0)
    (tmp_path / "telegram_subagent_cards.json").chmod(0o400)
    tmp_path.chmod(0o500)
    try:
        with pytest.raises(OSError):
            store.put(_card(subagent_id="unsaved"), T0)
    finally:
        tmp_path.chmod(0o700)
    assert list(store.cards) == ["kept"]  # a refresh would otherwise send and pin it, with nothing on disk


# --- the adapter ----------------------------------------------------------------------------------------------


@pytest.fixture
async def adapter(tmp_path):
    adapter = build_adapter(tmp_path)
    adapter._human_turns()[(OWNER, "40")] = AdmittedTurn(chat_id=OWNER, thread_id=None, message_id="40", metadata={})
    yield adapter
    task = adapter.__dict__.get("_hermes_card_refresh")
    if task is not None:
        task.cancel()


async def _quiet(adapter) -> None:
    """Until every card call the adapter started has finished."""
    for _ in range(50):
        tasks = list(adapter.__dict__.get("_hermes_card_tasks", ()))
        if not tasks:
            return
        await asyncio.gather(*tasks)
    raise AssertionError("card calls kept coming")


async def _start(adapter, sid: str = "sa-1", place: Any = "owner", **kw: Any) -> Card:
    adapter.card_started(_report(sid, **kw), _place() if place == "owner" else place, T0)
    await _quiet(adapter)
    return adapter._card_store().get(sid)


async def test_a_subagent_of_the_owners_turn_gets_a_card_replying_to_the_owner_pinned_silently(adapter):
    card = await _start(adapter)
    bot = adapter.bot_stub
    (sent,) = bot.of("sendRichMessage")
    assert sent["reply_parameters"]["message_id"] == 40
    assert sent["rich_message"]["markdown"].startswith("**Find sources on X**")
    (pinned,) = bot.of("pinChatMessage")
    assert (pinned["message_id"], pinned["disable_notification"]) == (int(card.message_id), True)
    assert card.pinned and card.state is CardState.QUEUED
    # The agent's message tools leave it alone (they edit only texts), and a reply quotes it (S7).
    assert adapter._bot_message(OWNER, card.message_id)["kind"] == "card"
    from gateway import rich_sent_store
    assert "`sa-1`" in rich_sent_store.lookup(OWNER, card.message_id)


async def test_a_new_subagent_outside_a_telegram_private_chat_gets_no_card(adapter):
    assert await _start(adapter, place=None) is None
    assert await _start(adapter, "nested", parent_subagent_id="sa-1") is None  # only top-level ones
    assert adapter.bot_stub.calls == []


async def test_a_subagent_of_a_turn_hermes_started_gets_a_card_that_replies_to_nothing(adapter):
    # The turn with earlier results has no message of the owner (decision 5).
    await _start(adapter, place=_place(message_id=""))
    (sent,) = adapter.bot_stub.of("sendRichMessage")
    assert "reply_parameters" not in sent


async def test_its_end_edits_the_card_and_unpins_it_by_its_message_id(adapter):
    card = await _start(adapter)
    adapter.card_stopped(StopReport(child_session_id="cs-sa-1", state=CardState.DONE), T0 + 60)
    await _quiet(adapter)
    (edited,) = adapter.bot_stub.of("editMessageText")
    assert edited["message_id"] == int(card.message_id)
    assert edited["rich_message"]["markdown"].splitlines()[1] == "done"
    (unpinned,) = adapter.bot_stub.of("unpinChatMessage")
    assert unpinned["message_id"] == int(card.message_id)  # never "the latest pin", which may be the owner's
    assert not adapter._card_store().get("sa-1").pinned


async def test_a_continued_subagent_runs_again_on_its_card_pinned_again_from_any_context(adapter):
    # S9: no second card, even when the resume runs in no turn at all.
    card = await _start(adapter)
    adapter.card_stopped(StopReport(child_session_id="cs-sa-1", state=CardState.DONE), T0 + 60)
    await _quiet(adapter)
    adapter.card_started(_report(), None, T0 + 600)
    await _quiet(adapter)
    bot = adapter.bot_stub
    assert len(bot.of("sendRichMessage")) == 1
    assert [c["message_id"] for c in bot.of("pinChatMessage")] == [int(card.message_id)] * 2
    assert adapter._card_store().get("sa-1").runs == 2


async def test_a_card_that_is_gone_from_the_chat_is_forgotten(adapter):
    await _start(adapter)
    adapter.bot_stub.fail["editMessageText"] = [BadRequest("Message to edit not found")]
    adapter.card_stopped(StopReport(child_session_id="cs-sa-1", state=CardState.DONE), T0 + 60)
    await _quiet(adapter)
    assert adapter._card_store().get("sa-1") is None
    assert adapter.bot_stub.of("unpinChatMessage") == []


async def test_a_flood_refusal_holds_the_chats_cards_and_the_final_card_still_arrives(adapter):
    card = await _start(adapter)
    adapter.bot_stub.fail["editMessageText"] = [RetryAfter(1)]
    adapter.card_stopped(StopReport(child_session_id="cs-sa-1", state=CardState.DONE), T0 + 60)
    await _quiet(adapter)
    await adapter._show_card("sa-1")
    assert len(adapter.bot_stub.of("editMessageText")) == 1  # nothing more until the wait has passed
    assert adapter._send_flood_cooldown_remaining(OWNER)  # ordinary sends wait too
    await asyncio.sleep(1.1)
    adapter.refresh_cards_once(T0 + 70)  # the refresh keeps going while Telegram does not show the final card
    await _quiet(adapter)
    assert adapter.bot_stub.of("editMessageText")[-1]["rich_message"]["markdown"].splitlines()[1] == "done"
    assert adapter.bot_stub.of("unpinChatMessage")[-1]["message_id"] == int(card.message_id)
    assert not adapter._card_store().get("sa-1").needs_telegram(T0 + 70)


def _pin_line(adapter, card_message_id: Any, sender: Any) -> Any:
    return SimpleNamespace(message=SimpleNamespace(
        message_id=999, chat=SimpleNamespace(id=int(OWNER)), from_user=SimpleNamespace(id=sender),
        pinned_message=SimpleNamespace(message_id=int(card_message_id))))


async def test_the_pins_line_in_the_chat_is_deleted_and_reaches_no_one(adapter):
    card = await _start(adapter)
    with pytest.raises(ApplicationHandlerStop):
        await adapter._on_card_pin_line(_pin_line(adapter, card.message_id, sender=1), None)
    (deleted,) = adapter.bot_stub.of("deleteMessage")
    assert deleted["message_id"] == 999


async def test_a_pin_line_the_bot_did_not_cause_for_a_card_stays(adapter):
    card = await _start(adapter)
    await adapter._on_card_pin_line(_pin_line(adapter, card.message_id, sender=int(OWNER)), None)  # the owner's pin
    await adapter._on_card_pin_line(_pin_line(adapter, 12345, sender=1), None)  # the agent's own pin of a message
    assert adapter.bot_stub.of("deleteMessage") == []


async def test_a_refused_deletion_of_the_pin_line_is_not_tried_again(adapter):
    card = await _start(adapter)
    adapter.bot_stub.fail["deleteMessage"] = [BadRequest("Message can't be deleted")]
    with pytest.raises(ApplicationHandlerStop):
        await adapter._on_card_pin_line(_pin_line(adapter, card.message_id, sender=1), None)
    await adapter._on_card_pin_line(_pin_line(adapter, card.message_id, sender=1), None)  # passes through now
    assert len(adapter.bot_stub.of("deleteMessage")) == 1


async def test_cards_a_previous_process_left_active_are_settled_and_unpinned(adapter):
    card = await _start(adapter)
    adapter.settle_cards(T0 + 10)
    await _quiet(adapter)
    settled = adapter._card_store().get("sa-1")
    assert settled.state is CardState.NOT_STARTED and not settled.pinned
    assert adapter.bot_stub.of("unpinChatMessage")[0]["message_id"] == int(card.message_id)


async def test_the_refresh_reads_hermes_registries(adapter):
    # The real registry of the pinned Hermes: a running subagent shows what it does; gone, it has ended.
    from tools.delegate_tool_registry import _active_subagents, _active_subagents_lock, _register_subagent

    await _start(adapter)
    _register_subagent({"subagent_id": "sa-1", "delegation_id": None, "goal": "Find sources on X",
                        "status": "running", "tool_count": 3, "last_tool": "web_search", "agent": None,
                        "owner_agent_session_id": "parent", "started_at": T0})
    try:
        adapter.refresh_cards_once(T0 + 20)
        await _quiet(adapter)
        working = adapter._card_store().get("sa-1")
        assert (working.state, working.last_tool, working.tool_calls) == (CardState.WORKING, "web_search", 3)
        assert "3 tool calls, last: web\\_search" in adapter.bot_stub.of("editMessageText")[-1]["rich_message"]["markdown"]
    finally:
        with _active_subagents_lock:
            _active_subagents.pop("sa-1", None)
    adapter.refresh_cards_once(T0 + 30)
    assert adapter._card_store().get("sa-1").state is CardState.ENDED
    await _quiet(adapter)


async def test_a_card_sent_during_the_owners_previewed_turn_leaves_the_preview_working(adapter):
    # Review slice 1: a helper of the cards once replaced the preview's own, and every previewed turn failed.
    from gateway.platforms.base import MessageEvent, MessageType

    adapter._human_turns().clear()

    async def send_message_draft(**kwargs: Any) -> bool:  # PTB 22.8's draft method, which the stub lacks
        await adapter.bot_stub._call("sendMessageDraft", kwargs)
        return True
    adapter.bot_stub.send_message_draft = send_message_draft
    adapter._admitted_user = lambda *args: True  # the gateway's admission chain is not what this checks
    source = adapter.build_source(chat_id=OWNER, chat_type="dm", user_id=OWNER, user_name="Owner", message_id="40")
    event = MessageEvent(text="find X", message_type=MessageType.TEXT, source=source, message_id="40")
    await adapter.on_processing_start(event)
    assert adapter.bot_stub.of("sendRichMessageDraft") or adapter.bot_stub.of("sendMessageDraft")
    card = await _start(adapter)
    assert card.message_id and card.pinned
    await adapter.on_processing_complete(event, None)


async def test_an_unpin_telegram_did_not_answer_is_asked_again(adapter):
    from telegram.error import TimedOut

    card = await _start(adapter)
    adapter.bot_stub.fail["unpinChatMessage"] = [TimedOut("timed out")]
    adapter.card_stopped(StopReport(child_session_id="cs-sa-1", state=CardState.DONE), T0 + 60)
    await _quiet(adapter)
    assert adapter._card_store().get("sa-1").pinned  # it may still be pinned
    adapter.refresh_cards_once(T0 + 70)
    await _quiet(adapter)
    assert [c["message_id"] for c in adapter.bot_stub.of("unpinChatMessage")] == [int(card.message_id)] * 2
    assert not adapter._card_store().get("sa-1").pinned


async def test_the_pin_is_recorded_before_telegram_answers_it(adapter):
    # A restart while the pin is on its way must still know the message, and that it may be pinned.
    adapter.bot_stub.hold["pinChatMessage"] = asyncio.Event()
    adapter.card_started(_report(), _place(), T0)
    for _ in range(500):
        await asyncio.sleep(0.001)
        if adapter.bot_stub.of("pinChatMessage"):
            break
    on_disk = CardStore(adapter._card_store().path).get("sa-1")
    assert on_disk.message_id and on_disk.pinned
    adapter.bot_stub.hold["pinChatMessage"].set()
    await _quiet(adapter)


async def test_another_bots_cards_are_never_touched(adapter):
    # After a token change, the old bot's message ids mean other messages in this bot's chat.
    adapter._card_store().put(_card(subagent_id="old", bot="2", message_id="77", pinned=True), T0)
    adapter.settle_cards(T0 + 10)
    adapter.refresh_cards_once(T0 + 10)
    adapter.card_stopped(StopReport(child_session_id="cs-sa-1", state=CardState.DONE), T0 + 10)
    await _quiet(adapter)
    assert adapter.bot_stub.calls == []


async def test_a_start_of_another_conversations_child_with_the_same_id_is_ignored(adapter):
    # A subagent id is a random 32-bit suffix: the lineage must agree before a card takes the start.
    await _start(adapter)
    adapter.card_stopped(StopReport(child_session_id="cs-sa-1", state=CardState.DONE), T0 + 60)
    await _quiet(adapter)
    calls = len(adapter.bot_stub.calls)
    stranger = _report(child_session_id="cs-other", parent_session_id="other-parent", child_goal="Secret task")
    adapter.card_started(stranger, _place(), T0 + 100)
    await _quiet(adapter)
    assert len(adapter.bot_stub.calls) == calls and adapter._card_store().get("sa-1").runs == 1


@pytest.mark.parametrize("in_turn, replaced", [(True, True), (False, False)])
async def test_a_deleted_card_whose_subagent_runs_again(adapter, in_turn, replaced):
    # Continued in a turn: a new card there. Resumed outside any turn: nowhere to place one.
    await _start(adapter)
    adapter.card_stopped(StopReport(child_session_id="cs-sa-1", state=CardState.DONE), T0 + 60)
    await _quiet(adapter)
    adapter.bot_stub.fail["editMessageText"] = [BadRequest("Message to edit not found")]
    adapter.card_started(_report(), _place(message_id="") if in_turn else None, T0 + 100)
    await _quiet(adapter)
    assert len(adapter.bot_stub.of("sendRichMessage")) == (2 if replaced else 1)
    assert (adapter._card_store().get("sa-1") is not None) == replaced


async def test_a_card_telegram_refuses_as_rich_goes_as_literal_text(adapter):
    # The task is the model's words: as plain text, a link in it stays text.
    adapter.bot_stub.fail["sendRichMessage"] = [BadRequest("Rich messages are not supported")]
    card = await _start(adapter, child_goal="[report](https://example.org) *now*")
    (sent,) = adapter.bot_stub.of("sendMessage")
    assert sent["text"].splitlines()[0] == "[report](https://example.org) *now*"
    assert sent["parse_mode"] is None and not card.rich


def test_a_new_card_needs_a_bound_turn_of_a_telegram_private_chat():
    # auto_resume binds the original chat but no turn: a resumed subagent without a card gets none.
    import contextvars

    from gateway.platforms.base import MessageEvent, MessageType
    from gateway.session_context import set_session_vars

    def place(turn_event: Any, chat_type: str = "dm") -> Any:
        set_session_vars(platform="telegram", chat_id=OWNER, chat_type=chat_type, message_id="40",
                         turn_event=turn_event)
        return Place.current()

    event = MessageEvent(text="x", message_type=MessageType.TEXT)
    assert contextvars.copy_context().run(place, None) is None
    assert contextvars.copy_context().run(place, event, "group") is None
    assert contextvars.copy_context().run(place, event).chat_id == OWNER


def test_a_card_finds_its_unit_under_independent_completions():
    # A call's units are <id>-1, <id>-2 while its children report <id>.
    from hermes_telegram.cards import _unit_of

    units = {"d-1": {"delegation_id": "d-1", "goal": "Other task", "goals": ["Find sources on X", "Other task"],
                     "task_indexes": [1]},
             "d-2": {"delegation_id": "d-2", "goal": "Find sources on X", "goals": ["Find sources on X", "Other task"],
                     "task_indexes": [0]}}
    assert _unit_of(_card(delegation_id="d"), units)["delegation_id"] == "d-2"


async def test_a_new_card_goes_through_the_bot_that_received_the_turn_and_a_stop_reaches_its_card(tmp_path,
                                                                                                    monkeypatch):
    # Two bots in one gateway: the active profile's adapter is not always the one the owner wrote to.
    import contextvars

    from gateway.platforms.base import MessageEvent, MessageType
    from gateway.session_context import set_session_vars
    from hermes_telegram import cards

    received, other = build_adapter(tmp_path / "a", token="1:x"), build_adapter(tmp_path / "b", token="2:y")
    monkeypatch.setattr(cards, "_CARD_ADAPTERS", __import__("weakref").WeakSet([received, other]))
    monkeypatch.setattr(cards, "_gateway_loop", asyncio.get_running_loop)
    monkeypatch.setattr(cards, "_receiving_adapter", lambda: received)

    def start() -> None:
        set_session_vars(platform="telegram", chat_id=OWNER, chat_type="dm", message_id="40",
                         turn_event=MessageEvent(text="x", message_type=MessageType.TEXT))
        cards.on_subagent_start(child_subagent_id="sa-1", child_session_id="cs-sa-1", child_goal="Find sources on X",
                                parent_session_id="parent", parent_turn_id="t")

    contextvars.copy_context().run(start)
    await asyncio.sleep(0)
    await _quiet(received)
    assert received.bot_stub.of("sendRichMessage") and other.bot_stub.calls == []
    cards.on_subagent_stop(child_session_id="cs-sa-1", child_status="completed")
    await asyncio.sleep(0)
    await _quiet(received)
    assert received._card_store().get("sa-1").state is CardState.DONE and other._card_store().cards == {}
    for adapter in (received, other):
        task = adapter.__dict__.get("_hermes_card_refresh")
        if task is not None:
            task.cancel()


# --- the contract with the pinned Hermes ----------------------------------------------------------------------


def _hook_keywords(fn: Any, hook: str) -> set[str]:
    tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant)
                and node.args[0].value == hook):
            return {k.arg for k in node.keywords}
    raise AssertionError(f"{hook} is not fired in {fn.__qualname__}")


def test_the_hooks_arguments_are_the_ones_hermes_passes():
    # A renamed argument upstream would leave every card without its subagent, silently.
    from tools.delegate_tool import _build_child_agent
    from tools.delegate_tool_results import _fire_subagent_stop_hooks

    assert {"child_subagent_id", "child_session_id", "child_goal", "child_role", "parent_session_id",
            "parent_turn_id", "parent_subagent_id"} <= _hook_keywords(_build_child_agent, "subagent_start")
    assert {"child_session_id", "child_status"} <= _hook_keywords(_fire_subagent_stop_hooks, "subagent_stop")


def test_the_turn_and_its_receiving_adapter_are_where_the_cards_read_them():
    import inspect as _inspect

    from gateway import session_context
    from gateway.platforms import base

    assert hasattr(session_context, "_SESSION_TURN_EVENT")
    assert "_transport_adapter_ref" in _inspect.getsource(base)


def test_the_registry_records_carry_what_the_refresh_reads():
    from tools import async_delegation, delegate_tool_child_run

    child_run = inspect.getsource(delegate_tool_child_run)
    for key in ("subagent_id", "delegation_id", "tool_count", "owner_agent_session_id"):
        assert f'"{key}"' in child_run
    dispatch = inspect.getsource(async_delegation._dispatch_admitted)
    for key in ("delegation_id", "status", "completed_at", "parent_session_id"):
        assert f'"{key}"' in dispatch
    assert '"completed_at"' in inspect.getsource(async_delegation._finalize)
