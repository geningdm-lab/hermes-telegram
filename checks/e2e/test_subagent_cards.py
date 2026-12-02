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


def test_stop_on_a_card_stops_its_subagent(rig):
    # Slice 2: the Stop button of a working card interrupts that subagent; Lumi gets an interrupted result.
    from tests.e2e.core.platforms._helpers import wait_until

    parent, child = "sc-stop", "sc-stop-child"
    rig.director.script(child, _slow("Reading the long archive, page after page, " * 12))
    rig.director.script(parent, tool_call(rig, "scs", "delegate_task",
                                          {"goal": f"Read the archive [in:{child}]", "context": "none"}),
                        C.answer("A-sc-stop", "started"))
    inbound = rig.drv.dm(f"read the archive [in:{parent}]")
    C.wait_reply(rig, inbound.chat_id, "A-sc-stop")
    stop = C._button(rig, inbound.chat_id, r"^Stop$")  # shown once the refresh sees the subagent working
    rig.drv.click(inbound.chat_id, stop)
    message_id = str(stop["message_id"])
    standin = rig.drv.standin

    def stopped() -> bool:
        edits = [c for c in standin.calls_of("editMessageText")
                 if not c.faulted and str(c.params.get("message_id")) == message_id]
        return bool(edits) and _markdown(edits[-1]).splitlines()[1] == "stopped" \
            and (str(inbound.chat_id), message_id) not in standin.pinned

    wait_until(stopped, "the card shows stopped and is unpinned", timeout=120, on_timeout=rig.ctx)
    answers = [c.params.get("text") for c in rig.drv.callback_answers()]
    assert "Stopping" in answers
