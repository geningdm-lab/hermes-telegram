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
    # Queued behind its siblings: still waiting while anything of its parent runs.
    (CardState.QUEUED, None, None, True, T0 + 3600, CardState.QUEUED),
    # Nothing runs it and nothing of its parent runs: it never started.
    (CardState.QUEUED, None, None, False, T0 + 59, CardState.QUEUED),
    (CardState.QUEUED, None, None, False, T0 + 60, CardState.NOT_STARTED),
    # A stalled unit's subagent may still be listed: the stall decides (no subagent_stop comes).
    (CardState.WORKING, LIVE, {"status": "stalled", "completed_at": T0}, True, T0 + 5, CardState.STALLED),
    # A unit that just turned terminal waits for its stops, which are queued before it.
    (CardState.WORKING, None, {"status": "error", "completed_at": T0}, False, T0 + 4, CardState.ENDED),
    (CardState.ENDED, None, {"status": "error", "completed_at": T0}, False, T0 + 5, CardState.FAILED),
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


def test_a_start_for_a_final_card_is_its_next_run_and_a_repeat_changes_nothing():
    # continue and auto_resume keep the subagent_id; the card runs again instead of a second card.
    done = _card(state=CardState.DONE, ended_at=T0 + 30, message_id="900", tool_calls=7, last_tool="x")
    again = done.started(_report(), T0 + 100)
    assert (again.state, again.runs, again.message_id, again.tool_calls, again.ended_at) == \
        (CardState.QUEUED, 2, "900", 0, None)
    assert again.started(_report(), T0 + 101) is again


def test_a_card_left_active_by_a_restart_is_settled():
    assert _card(state=CardState.QUEUED).settled(T0).state is CardState.NOT_STARTED
    assert _card(state=CardState.WORKING).settled(T0).state is CardState.STOPPED


# --- the text -------------------------------------------------------------------------------------------------


def test_the_card_names_its_task_first_and_hides_the_details():
    card = _card(state=CardState.WORKING, last_tool="web_search", tool_calls=7)
    text = render(card, T0 + 185, rich=True)
    lines = text.splitlines()
    assert lines[0] == "**Find sources on X**"  # the pinned bar names the work
    assert lines[1] == "working: web\\_search, 7 tool calls"
    details = text[text.index("<details>"):]
    assert "Running for 3 min" in details and "`sa-1`" in details and details.endswith("</details>")


def test_the_card_speaks_the_profiles_language():
    card = Card.new(_report(), _place(lang="ru"), bot="1", reply_to=None, now=T0)
    text = render(card, T0 + 30, rich=True)
    assert text.splitlines()[1] == "ждёт запуска" and "Работает меньше минуты" in text


def test_a_task_cannot_add_markup_to_the_card():
    # The task is the model's words: shown as text, never as a button, a link or a heading.
    card = Card.new(_report(child_goal="# Hi <tg-button>x</tg-button> [a](http://e) **b** $5"), _place(),
                    bot="1", reply_to=None, now=T0)
    first = render(card, T0, rich=True).splitlines()[0]
    assert first == "**\\# Hi \\<tg\\-button\\>x\\</tg\\-button\\> \\[a\\]\\(http://e\\) \\*\\*b\\*\\* \\$5**"


def test_a_card_that_is_not_rich_has_no_details_block():
    text = render(_card(), T0, rich=False)
    assert "<details>" not in text and text.splitlines()[0] == "Find sources on X" and "sa-1" in text


# --- the store ------------------------------------------------------------------------------------------------


def test_the_store_outlives_a_restart_and_drops_finished_cards_first(tmp_path):
    path = tmp_path / "telegram_subagent_cards.json"
    store = CardStore(path, limit=2)
    store.put(_card(subagent_id="active-old"))
    store.put(_card(subagent_id="done", state=CardState.DONE))
    store.put(_card(subagent_id="active-new"))
    assert sorted(CardStore(path, limit=2).cards) == ["active-new", "active-old"]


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


async def test_a_flood_refusal_holds_the_chats_cards(adapter):
    await _start(adapter)
    adapter.bot_stub.fail["editMessageText"] = [RetryAfter(30)]
    adapter.card_stopped(StopReport(child_session_id="cs-sa-1", state=CardState.DONE), T0 + 60)
    await _quiet(adapter)
    await adapter._show_card("sa-1")
    assert len(adapter.bot_stub.of("editMessageText")) == 1  # nothing more until the wait has passed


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
        assert "web\\_search, 3 tool calls" in adapter.bot_stub.of("editMessageText")[-1]["rich_message"]["markdown"]
    finally:
        with _active_subagents_lock:
            _active_subagents.pop("sa-1", None)
    adapter.refresh_cards_once(T0 + 30)
    assert adapter._card_store().get("sa-1").state is CardState.ENDED
    await _quiet(adapter)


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


def test_the_registry_records_carry_what_the_refresh_reads():
    from tools import async_delegation, delegate_tool_child_run

    child_run = inspect.getsource(delegate_tool_child_run)
    for key in ("subagent_id", "delegation_id", "tool_count", "owner_agent_session_id"):
        assert f'"{key}"' in child_run
    dispatch = inspect.getsource(async_delegation._dispatch_admitted)
    for key in ("delegation_id", "status", "completed_at", "parent_session_id"):
        assert f'"{key}"' in dispatch
    assert '"completed_at"' in inspect.getsource(async_delegation._finalize)
