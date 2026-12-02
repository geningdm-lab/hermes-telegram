"""A subagent card's Stop button (docs/subagent-card.md, slice 2; hermes_telegram/cards.py), on the composed
adapter with the recording Bot API client of checks/fake_bot.py and the pinned Hermes' own registry of running
subagents, whose child is a double that records the interrupt.
"""

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from checks.fake_bot import KID, OWNER, STRANGER, Query, build_adapter, message, user
from checks.test_cards import T0, _place, _quiet, _report
from hermes_telegram.cards import STOP_PREFIX, CardState, StopReport
from hermes_telegram.turn import AdmittedTurn


class _Child:
    """A running child agent as Hermes' interrupt reaches it (the legacy ``interrupt`` ABI)."""

    def __init__(self) -> None:
        self.interrupts: list[Any] = []
        self.answered_before: list[bool] = []  # whether the tap was answered when the interrupt came
        self.query: Any = None

    def interrupt(self, message: Any = None) -> None:
        self.interrupts.append(message)
        self.answered_before.append(bool(self.query and self.query.answers))


@pytest.fixture
async def working(tmp_path):
    """An adapter with one card whose subagent runs, as Hermes' registry lists it."""
    from tools.delegate_tool_registry import _active_subagents, _active_subagents_lock, _register_subagent

    adapter = build_adapter(tmp_path)
    adapter._human_turns()[(OWNER, "40")] = AdmittedTurn(chat_id=OWNER, thread_id=None, message_id="40", metadata={})
    adapter.card_started(_report(), _place(), T0)
    await _quiet(adapter)
    child = _Child()
    _register_subagent({"subagent_id": "sa-1", "delegation_id": None, "goal": "Find sources on X", "status": "running",
                        "tool_count": 2, "last_tool": "web_search", "agent": child,
                        "owner_agent_session_id": "parent", "started_at": T0})
    adapter.refresh_cards_once(T0 + 10)
    await _quiet(adapter)
    yield adapter, child
    with _active_subagents_lock:
        _active_subagents.pop("sa-1", None)
    task = adapter.__dict__.get("_hermes_card_refresh")
    if task is not None:
        task.cancel()


_ids = iter(range(1, 10_000))


async def _tap(adapter, who: str, message_id: Any, data: str, child: Any = None) -> Query:
    query = Query(id=f"q{next(_ids)}", data=data, from_user=user(who), message=message(OWNER, message_id),
                  answers=[], answer_fails=False)
    if child is not None:
        child.query = query
    await adapter._handle_callback_query(SimpleNamespace(callback_query=query), None)
    await _quiet(adapter)
    return query


def _stop_data(adapter) -> str:
    return STOP_PREFIX + adapter._card_store().get("sa-1").stop_token


async def test_a_working_card_shows_stop_and_a_tap_stops_that_subagent(working):
    adapter, child = working
    card = adapter._card_store().get("sa-1")
    (shown,) = [e for e in adapter.bot_stub.of("editMessageText") if e["reply_markup"]["inline_keyboard"]]
    assert shown["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == _stop_data(adapter)
    query = await _tap(adapter, OWNER, card.message_id, _stop_data(adapter), child)
    assert query.answers == ["Stopping"] and len(child.interrupts) == 1
    assert child.answered_before == [True]  # the tap is answered at once, whatever the interrupt waits for
    assert adapter._card_store().get("sa-1").state is CardState.STOPPING
    last = adapter.bot_stub.of("editMessageText")[-1]
    assert last["reply_markup"] == {"inline_keyboard": []}  # no second Stop while it stops
    assert last["rich_message"]["markdown"].splitlines()[1].startswith("stopping")
    assert adapter.received == []  # a Stop is not a message to the agent


async def test_a_second_tap_and_a_tap_after_the_end_change_nothing(working):
    adapter, child = working
    card = adapter._card_store().get("sa-1")
    await _tap(adapter, OWNER, card.message_id, _stop_data(adapter))
    assert (await _tap(adapter, OWNER, card.message_id, _stop_data(adapter))).answers == ["Already stopping"]
    adapter.card_stopped(StopReport(child_session_id="cs-sa-1", state=CardState.STOPPED), T0 + 30)
    await _quiet(adapter)
    assert (await _tap(adapter, OWNER, card.message_id, _stop_data(adapter))).answers == \
        ["This subagent has finished"]
    assert len(child.interrupts) == 1


@pytest.mark.parametrize("who, on_card, answer", [
    (STRANGER, True, "You cannot use these buttons."),  # admitted as their text would be: not
    (OWNER, False, "This button has expired"),  # the data shown on another message is not this card's
])
async def test_a_tap_that_is_not_the_owners_on_this_card_stops_nothing(working, who, on_card, answer):
    adapter, child = working
    card = adapter._card_store().get("sa-1")
    query = await _tap(adapter, who, card.message_id if on_card else "12345", _stop_data(adapter))
    assert query.answers == [answer] and child.interrupts == []
    assert adapter._card_store().get("sa-1").state is CardState.WORKING


async def test_the_cards_language_is_the_buttons_language(tmp_path):
    adapter = build_adapter(tmp_path)
    adapter.card_started(_report(), _place(lang="ru"), T0)
    await _quiet(adapter)
    from hermes_telegram.cards import card_markup

    card = adapter._card_store().get("sa-1")
    working = card.__class__(**{**card.__dict__, "state": CardState.WORKING})
    assert card_markup(working)["inline_keyboard"][0][0]["text"] == "Остановить"
    task = adapter.__dict__.get("_hermes_card_refresh")
    if task is not None:
        task.cancel()


async def test_slice_4s_taps_still_reach_the_agent(tmp_path):
    # The cards' handler is first in line for callbacks: anything else passes through to the buttons'.
    from checks.fake_bot import tap
    from hermes_telegram import tools
    from hermes_telegram.turn import Turn

    adapter = build_adapter(tmp_path)
    turn = Turn(session_key="s", chat_id=OWNER, thread_id=None, inbound_message_id="40", profile="")
    admitted = AdmittedTurn(chat_id=OWNER, thread_id=None, message_id="40", metadata={})
    adapter.admitted_turn = lambda t: admitted
    sent = await tools._deliver(adapter, turn, [], False, "",
                                tools._parse_message({"text": "Pick", "buttons": [{"label": "A", "value": "a"}]}),
                                tools._parse_extras({}))
    shown = (adapter.bot_stub.of("sendMessage") or adapter.bot_stub.of("sendRichMessage"))[0]
    token = shown["reply_markup"]["inline_keyboard"][0][0]["callback_data"].split(":", 1)[1]
    await tap(adapter, KID, message(OWNER, sent["message"]["message_id"]), token)
    assert [e.text for e in adapter.received] == [f'[button] "A" value="a" on message {sent["message"]["message_id"]}']
    await asyncio.sleep(0)


def _registry_record(**changes: Any) -> None:
    from tools.delegate_tool_registry import _active_subagents, _active_subagents_lock

    with _active_subagents_lock:
        _active_subagents["sa-1"].update(changes)


@pytest.mark.parametrize("record, why", [
    ({"accepting_steer": False}, "its result is being built: Hermes closed its steering"),
    ({"owner_agent_session_id": "another-conversation"}, "the id now names another conversation's child"),
])
async def test_stop_refuses_a_subagent_that_is_no_longer_the_cards_running_one(working, record, why):
    adapter, child = working
    _registry_record(**record)
    card = adapter._card_store().get("sa-1")
    query = await _tap(adapter, OWNER, card.message_id, _stop_data(adapter))
    assert query.answers == ["This subagent has finished"] and child.interrupts == [], why


async def test_a_tap_after_the_chat_was_routed_to_another_profile_stops_nothing(working):
    from dataclasses import replace

    adapter, child = working
    card = adapter._card_store().get("sa-1")
    adapter._card_store().put(replace(card, profile="family"), T0)
    assert (await _tap(adapter, OWNER, card.message_id, _stop_data(adapter))).answers == ["This button has expired"]
    assert child.interrupts == []


async def test_a_late_tap_from_an_earlier_run_does_not_stop_the_next_one(working):
    # continue keeps the subagent id and the card: each run gets its own Stop.
    adapter, child = working
    card = adapter._card_store().get("sa-1")
    first_run = _stop_data(adapter)
    adapter.card_stopped(StopReport(child_session_id="cs-sa-1", state=CardState.DONE), T0 + 30)
    adapter.card_started(_report(), None, T0 + 60)
    adapter.refresh_cards_once(T0 + 70)
    await _quiet(adapter)
    assert adapter._card_store().get("sa-1").state is CardState.WORKING and _stop_data(adapter) != first_run
    assert (await _tap(adapter, OWNER, card.message_id, first_run)).answers == ["This button has expired"]
    assert child.interrupts == []


async def test_a_root_chat_that_takes_no_texts_takes_no_stop(working):
    # extra.ignore_root_dm with DM topics: the root is a command lobby, for taps as for texts.
    adapter, child = working
    adapter.config.extra["ignore_root_dm"] = True
    adapter._dm_topic_chat_ids = {OWNER}
    card = adapter._card_store().get("sa-1")
    assert (await _tap(adapter, OWNER, card.message_id, _stop_data(adapter))).answers == \
        ["You cannot use these buttons."]
    assert child.interrupts == []
