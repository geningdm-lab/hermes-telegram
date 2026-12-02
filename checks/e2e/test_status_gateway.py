"""The live status through a real gateway (docs/design-status.md, slice 1): Hermes' own middleware, hooks and
heartbeat in a ``hermes gateway run`` child with this plugin, a fake model scripted per inbound, and the Bot API
stand-in. This is where the turn token is shown to travel from ``on_processing_start`` into the agent's tool
calls, and the heartbeat to come from the Hermes function the plugin recognises.

The gateway here beats every 2 s (``HERMES_AGENT_NOTIFY_INTERVAL``) instead of 180, so a turn of a few seconds
would get the "still working" message. Row 6 of docs/design.md, as docs/design-status.md amends it, is checked
here; its old check of bare statuses is gone from test_lifecycle.py.
"""

import re
import sys
import time
from typing import Any

import pytest

from checks.e2e.rig import C, PluginTelegramDriver, rig_fixtures, tool_call
from tests.fakes.fake_llm_provider import ToolCall
from tests.fakes.platforms._standin import wait_until

pytestmark = [pytest.mark.e2e, pytest.mark.skipif(sys.platform == "win32", reason="POSIX gateway harness")]

FRAMES = ("sendRichMessageDraft", "sendMessageDraft")
MESSAGES = ("sendMessage", "sendRichMessage")
QUIET = 3.0


class _BeatingDriver(PluginTelegramDriver):
    def gateway_env(self) -> dict[str, str]:
        return {**super().gateway_env(), "HERMES_AGENT_NOTIFY_INTERVAL": "2"}


rig, rig_stream = rig_fixtures(_BeatingDriver)


def _calls(rig: Any, chat_id: Any, since: int, *methods: str) -> list[Any]:
    return [c for c in rig.drv.standin.calls[since:]
            if c.method in methods and str(c.params.get("chat_id")) == str(chat_id) and not c.faulted]


def _markdown(call: Any) -> str:
    return str((call.params.get("rich_message") or {}).get("markdown") or call.params.get("text") or "")


def _line(call: Any) -> str:
    found = re.search(r"<tg-thinking>(.*?)</tg-thinking>", _markdown(call), re.DOTALL)
    return found.group(1) if found else ""


def _distinct(values: list[str]) -> list[str]:
    return [v for i, v in enumerate(values) if i == 0 or v != values[i - 1]]


def test_the_preview_follows_the_turn_with_the_agents_headline_and_plan_and_no_heartbeat(rig):
    # Row 6 as amended; S1, S3, S4, S8, S9 at the gateway: the line changes by itself while the terminal runs,
    # the agent's status is a one-line headline beside it, its todo_list is drawn under it, and the 2 s heartbeat
    # never reaches the chat.
    token, aid = "st-follow", "A-st-follow"
    todos = [{"id": "1", "content": "Прочитать отчёт", "status": "in_progress"},
             {"id": "2", "content": "Написать итог", "status": "pending"}]
    rig.director.script(token,
                        tool_call(rig, "stf1", "todo_list", {"todos": todos}),
                        tool_call(rig, "stf2", "telegram_status", {"text": "Готовлю итог\nпо отчёту"}),
                        ToolCall("terminal", {"command": "sleep 6"}),
                        tool_call(rig, "stf3", "telegram_status", {"text": "Пишу итог"}),
                        ToolCall("terminal", {"command": "sleep 2"}),
                        C.answer(aid, "summary done"))
    user = rig.fresh_user()
    since = len(rig.drv.standin.calls)
    inbound = rig.drv.dm(f"summarise it [in:{token}]", user_id=user)
    C.wait_reply(rig, inbound.chat_id, aid)
    time.sleep(QUIET)
    frames = _calls(rig, user, since, *FRAMES)
    lines = _distinct([_line(f) for f in frames])
    assert lines[0] == "Думаю...", lines
    # Owner decision 11: the headline and the live state on two lines, joined by <br>.
    assert "Готовлю итог по отчёту<br>Выполняю" in lines, lines
    assert "Пишу итог<br>Выполняю" in lines[lines.index("Готовлю итог по отчёту<br>Выполняю"):], lines
    assert any("- [ ] **Прочитать отчёт**\n- [ ] Написать итог" in _markdown(f) for f in frames), lines
    assert not any("sleep" in _markdown(f) for f in frames), "the command reached the preview"
    assert all(f.params.get("can_stop") is True for f in frames), "a frame without the Stop button"
    messages = [_markdown(m) for m in _calls(rig, user, since, *MESSAGES)]
    assert not any("⏳" in m for m in messages), messages
    final = next(m for m in _calls(rig, user, since, *MESSAGES) if C.head(aid) in C.norm(_markdown(m)))
    assert not [f for f in frames if f.at > final.at], "the preview came back after the final answer"


def test_a_chat_without_a_preview_still_gets_the_heartbeat(rig):
    # S4: groups have no drafts and no preview, so Hermes' "still working" message is theirs as before.
    token, aid = "st-group", "A-st-group"
    rig.director.script(token, ToolCall("terminal", {"command": "sleep 6"}), C.answer(aid, "group done"))
    since = len(rig.drv.standin.calls)
    inbound = rig.drv.group(f"@{rig.drv.bot_username} nap [in:{token}]" if hasattr(rig.drv, "bot_username")
                            else f"nap [in:{token}]", mention=True)
    C.wait_reply(rig, inbound.chat_id, aid)
    messages = [_markdown(m) for m in _calls(rig, inbound.chat_id, since, *MESSAGES)]
    assert any("⏳" in m for m in messages), messages


def test_an_approval_wait_shows_on_the_line(rig, tmp_path):
    # S6 through Hermes' own on_human_input_* hooks, while the prompt is open. S5 is not staged here: at the pin a
    # stream that fails before delivery is retried inside the same request, with no api_request_error (seen with a
    # scripted 500: one pre_api_request, one post_api_request), and a 429 ends the turn.
    token, aid = "st-approve", "A-st-approve"
    victim = tmp_path / "victim"
    victim.mkdir()
    rig.director.script(token, ToolCall("terminal", {"command": f"rm -rf {victim}"}), C.answer(aid, "cleaned"))
    user = rig.drv.user_id
    since = len(rig.drv.standin.calls)
    inbound = rig.drv.dm(f"clean up [in:{token}]")
    approve = C._button(rig, inbound.chat_id, r"once")
    prompt = next(c for c in _calls(rig, user, since, "sendMessage") if c.params.get("reply_markup"))
    wait_until(lambda: [f for f in _calls(rig, user, since, *FRAMES)
                          if f.at > prompt.at and _line(f) == "Жду подтверждения"],
               "the line waiting for the approval", timeout=C.TURN_TIMEOUT, on_timeout=rig.ctx)
    rig.drv.click(inbound.chat_id, approve)
    C.wait_reply(rig, inbound.chat_id, aid, "the turn completed after the approval")
