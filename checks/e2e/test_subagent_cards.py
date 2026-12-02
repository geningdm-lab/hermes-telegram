"""Subagent cards end to end (docs/subagent-card.md, slice 1): a real gateway child with this plugin, a fake model
scripted per inbound, and the Bot API stand-in of checks/e2e/standin.py. The model calls ``delegate_task``; the
child, scripted by the token in its goal, answers slowly, so its card is seen while it runs. What the owner sees
on iOS, and Telegram's pin line, are live acceptance.
"""

import json
import sys
from typing import Any

import pytest

from checks.e2e.rig import C, rig_fixtures, tool_call

pytestmark = [pytest.mark.e2e, pytest.mark.skipif(sys.platform == "win32", reason="POSIX gateway harness")]

rig, rig_stream = rig_fixtures()


def _markdown(call: Any) -> str:
    rich = call.params.get("rich_message")
    rich = json.loads(rich) if isinstance(rich, str) else rich or {}
    return str(rich.get("markdown") or call.params.get("text") or "")


def _slow(text: str) -> Any:
    """The child's answer, streamed over a few seconds."""
    from tests.fakes.fake_llm_provider import Text

    return Text(text, chunk_chars=8, delay_per_chunk=0.25)


def test_a_background_subagent_gets_a_card_that_follows_it_and_unpins_when_it_ends(rig):
    from tests.e2e.core.platforms._helpers import wait_until

    parent, child = "sc-bg", "sc-bg-child"
    task = f"Find sources on X [in:{child}]"
    rig.director.script(child, _slow("Found three sources on X, all of them primary, with links and dates."))
    rig.director.script(parent, tool_call(rig, "scd", "delegate_task", {"goal": task, "context": "none"}),
                        C.answer("A-sc-bg", "started"))
    inbound = rig.drv.dm(f"research X [in:{parent}]")
    C.wait_reply(rig, inbound.chat_id, "A-sc-bg")
    standin = rig.drv.standin

    def card() -> Any:
        sent = [c for c in standin.calls_of("sendRichMessage", "sendMessage")
                if not c.faulted and _markdown(c).startswith("**Find sources on X")]
        return sent[0] if sent else None

    wait_until(lambda: card() is not None, "the subagent's card is sent", timeout=30, on_timeout=rig.ctx)
    sent = card()
    reply = sent.params.get("reply_parameters")
    reply = json.loads(reply) if isinstance(reply, str) else reply
    assert int(reply["message_id"]) == int(inbound.message_id)  # the cards of a request sit under it
    message_id = str(sent.response["message_id"])
    wait_until(lambda: (str(inbound.chat_id), message_id) in standin.pinned,
               "the card is pinned while its subagent runs", timeout=30, on_timeout=rig.ctx)

    def final() -> bool:
        edits = [c for c in standin.calls_of("editMessageText")
                 if not c.faulted and str(c.params.get("message_id")) == message_id]
        return bool(edits) and _markdown(edits[-1]).splitlines()[1] == "done" \
            and (str(inbound.chat_id), message_id) not in standin.pinned

    wait_until(final, "the card shows done and is unpinned", timeout=90, on_timeout=rig.ctx)
    (pin,) = [c for c in standin.calls_of("pinChatMessage") if str(c.params.get("message_id")) == message_id]
    assert str(pin.params.get("disable_notification")).lower() == "true"
    unpins = [c for c in standin.calls_of("unpinChatMessage") if str(c.params.get("message_id")) == message_id]
    assert unpins, "the card is unpinned by its own message id, never the chat's latest pin"


def test_stop_on_one_card_stops_that_subagent_only_and_lumi_gets_its_interrupted_result(rig):
    # Slice 2 (S10): of two subagents, the stopped one ends stopped and the other done; the result that comes back
    # to the parent says which was interrupted.
    from tests.e2e.core.platforms._helpers import wait_until

    parent, slow, quick = "sc-stop", "sc-stop-slow", "sc-stop-quick"
    rig.director.script(slow, _slow("Reading the long archive, page after page, " * 12))
    rig.director.script(quick, _slow("Counted the pages: there are forty."))
    tasks = [{"goal": f"Read the archive [in:{slow}]"}, {"goal": f"Count the pages [in:{quick}]"}]
    rig.director.script(parent, tool_call(rig, "scs", "delegate_task", {"tasks": tasks, "context": "none"}),
                        C.answer("A-sc-stop", "started"))
    inbound = rig.drv.dm(f"read the archive [in:{parent}]")
    C.wait_reply(rig, inbound.chat_id, "A-sc-stop")
    standin = rig.drv.standin

    def card_of(task: str) -> Any:
        sent = [c for c in standin.calls_of("sendRichMessage", "sendMessage")
                if not c.faulted and _markdown(c).startswith(f"**{task}")]
        return str(sent[0].response["message_id"]) if sent else None

    wait_until(lambda: card_of("Read the archive") and card_of("Count the pages"), "both cards are sent",
               timeout=30, on_timeout=rig.ctx)
    archive, pages = card_of("Read the archive"), card_of("Count the pages")

    def stop_button() -> Any:  # this card's Stop, once the refresh sees its subagent working
        return next((b for b in rig.drv.buttons(inbound.chat_id)
                     if str(b["message_id"]) == archive and b.get("text") == "Stop"), None)

    wait_until(stop_button, "the archive card shows Stop", timeout=30, on_timeout=rig.ctx)
    query_id = rig.drv.click(inbound.chat_id, stop_button())

    def shows(message_id: str, state: str) -> bool:
        edits = [c for c in standin.calls_of("editMessageText")
                 if not c.faulted and str(c.params.get("message_id")) == message_id]
        return bool(edits) and _markdown(edits[-1]).splitlines()[1] == state \
            and (str(inbound.chat_id), message_id) not in standin.pinned

    wait_until(lambda: shows(archive, "stopped") and shows(pages, "done"),
               "the stopped card shows stopped, the other done, both unpinned", timeout=120, on_timeout=rig.ctx)
    answers = {str(c.params.get("callback_query_id")): c.params.get("text") for c in rig.drv.callback_answers()}
    assert answers[str(query_id)] == "Stopping"

    def parent_heard() -> bool:  # the completion Hermes delivers to the parent names the interrupted child
        return any("interrupted" in rig.director._text(m) and "Read the archive" in rig.director._text(m)
                   for reqs in rig.director.requests.values() for r in reqs for m in r.get("messages", [])
                   if m.get("role") == "user")

    wait_until(parent_heard, "the parent gets the interrupted result", timeout=60, on_timeout=rig.ctx)
