"""The live status on a real preview (hermes_telegram/status.py, docs/design-status.md): events reach the preview
of the turn that started them, through the turn's token, and change only its line and plan.

The composed adapter with a real python-telegram-bot ``Bot`` against the stand-in (checks/e2e/wire.py). Hermes'
middleware and hooks are this module's own callbacks, called on worker threads the way Hermes calls them: with a
copy of the turn's context (``asyncio.to_thread`` copies it, as hermes_cli/plugins_dispatch.py:388 and the
gateway's executor do), or without one. Subagents run inside Hermes' real ``delegated_child_context``.
"""

import asyncio
import json
import re
import threading
import time
from collections.abc import Callable
from typing import Any

import pytest

from agent.delegation_context import delegated_child_context
from checks.e2e.wire import CHAT, sender_fixture  # noqa: F401  (the sender fixture)
from gateway.platforms.base import MessageEvent, ProcessingOutcome
from hermes_telegram import preview, status

pytestmark = pytest.mark.e2e

FRAMES = ("sendRichMessageDraft", "sendMessageDraft")


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(preview, "STATUS_FRAME_GAP", 0.05)
    monkeypatch.setattr(preview, "RESHOW_DELAY", 0.1)


def _event(adapter, *, message_id: str = "9", source_message_id: Any = "9", thread_id: str | None = None,
           internal: bool = False) -> MessageEvent:
    source = adapter.build_source(chat_id=CHAT, chat_type="dm", user_id=CHAT, message_id=source_message_id,
                                  thread_id=thread_id)
    return MessageEvent(text="work on it", source=source, message_id=message_id, internal=internal)


def _frames(sender) -> list:
    return [c for c in sender.standin.calls_of(*FRAMES) if not c.faulted]


def _markdown(call: Any) -> str:
    return str((call.params.get("rich_message") or {}).get("markdown") or call.params.get("text") or "")


def _line(call: Any) -> str:
    found = re.search(r"<tg-thinking>(.*?)</tg-thinking>", _markdown(call), re.DOTALL)
    return found.group(1) if found else _markdown(call).split("\n", 1)[0]


async def _until(check: Callable[[], Any], what: str, timeout: float = 3.0) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if found := check():
            return found
        await asyncio.sleep(0.02)
    raise AssertionError(f"timed out waiting for {what}")


def _shown_line(sender, text: str) -> Callable[[], Any]:
    return lambda: next((f for f in _frames(sender) if _line(f) == text), None)


class _Call:
    """A tool call held inside the status middleware on a worker thread until ``release``."""

    def __init__(self, tool: str, args: Any = None, result: Any = "done", *, subagent: bool = False) -> None:
        self.tool, self.args, self.result, self.subagent = tool, args or {}, result, subagent
        self.gate = threading.Event()

    def _next(self) -> Any:
        self.gate.wait(5)
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result

    def run(self) -> Any:
        call = lambda: status.tool_execution(tool_name=self.tool, args=self.args, next_call=self._next)  # noqa: E731
        if self.subagent:
            with delegated_child_context("child-session"):
                return call()
        return call()

    def start(self) -> "asyncio.Task[Any]":
        return asyncio.get_running_loop().create_task(asyncio.to_thread(self.run))  # copies this context

    def release(self) -> None:
        self.gate.set()


async def test_the_preview_line_follows_the_turns_work_and_the_tool_gets_its_result_unchanged(sender):
    # S1, S3: the running tool by what it does, then thinking again; the middleware is transparent.
    adapter = sender.adapter
    await adapter.on_processing_start(_event(adapter))
    assert _line(_frames(sender)[0]) == "Думаю..."
    search = _Call("web_search", {"query": "секретный запрос"}, result={"hits": 3})
    task = search.start()
    await _until(_shown_line(sender, "Ищу в интернете"), "the running search on the line")
    search.release()
    assert await task == {"hits": 3}
    shown = await _until(_shown_line(sender, "Думаю..."), "thinking again after the search")
    assert all("секретный" not in _markdown(f) for f in _frames(sender)), "an argument reached the preview"
    assert shown.params.get("can_stop") is True


async def test_events_change_only_the_preview_of_the_turn_that_started_them(sender):
    # S11: the token decides, not the chat: no token, a released one, and an internal event's work change nothing.
    adapter = sender.adapter
    loop = asyncio.get_running_loop()
    await adapter.on_processing_start(_event(adapter))
    detached = _Call("web_search")
    stray = loop.run_in_executor(None, detached.run)  # an executor that copies no context: no token
    earlier_turn = _Call("read_file")
    earlier = earlier_turn.start()
    await _until(_shown_line(sender, "Читаю"), "the turn's own call on the line")
    await adapter.on_processing_complete(_event(adapter), ProcessingOutcome.SUCCESS)

    await adapter.on_processing_start(_event(adapter, message_id="10", source_message_id="10"))
    before = len(_frames(sender))
    earlier_turn.release()  # the earlier turn's call ends inside this turn
    detached.release()
    await asyncio.gather(earlier, stray)
    await adapter.on_processing_start(_event(adapter, message_id="11", source_message_id="11", internal=True))
    background = _Call("web_extract")  # work of the internal event, in the same task
    background.release()
    await background.start()
    await asyncio.sleep(0.3)
    assert [_line(f) for f in _frames(sender)[before:]] == [], "another turn's or no turn's work reached the preview"


async def test_a_turn_moved_into_a_new_topic_without_its_message_id_still_gets_its_status(sender):
    # S11: Hermes moved a root DM into a new topic and cleared the source's message id
    # (plugins/platforms/telegram/telegram_topic_transfer.py:53); the event keeps its own.
    adapter = sender.adapter
    await adapter.on_processing_start(_event(adapter, source_message_id=None, thread_id="7"))
    call = _Call("terminal")
    task = call.start()
    shown = await _until(_shown_line(sender, "Выполняю"), "the topic's preview following the call")
    assert str(shown.params.get("message_thread_id")) == "7"
    call.release()
    await task


async def test_a_subagent_is_shown_as_the_agents_and_its_plan_does_not_replace_the_turns(sender):
    # S7, S9, S10.
    adapter = sender.adapter
    await adapter.on_processing_start(_event(adapter))
    plan = {"todos": [{"id": "1", "content": "Найти письмо", "status": "completed"},
                      {"id": "2", "content": "Проверить адрес", "status": "in_progress"}]}
    written = _Call("todo_list", {"todos": plan["todos"]}, result=json.dumps(plan, ensure_ascii=False))
    written.release()
    await written.start()
    await _until(lambda: any("- [ ] **Проверить адрес**" in _markdown(f) for f in _frames(sender)), "the plan")
    child_plan = {"todos": [{"id": "x", "content": "Чужой шаг", "status": "in_progress"}]}
    child = _Call("todo_list", {"todos": child_plan["todos"]}, result=json.dumps(child_plan, ensure_ascii=False),
                  subagent=True)
    child.release()
    read = _Call("todo_list", {"todos": None}, result=json.dumps(child_plan, ensure_ascii=False))  # null reads
    read.release()
    await asyncio.gather(child.start(), read.start())
    search = _Call("web_search", subagent=True)
    task = search.start()
    shown = await _until(_shown_line(sender, "Агент: Ищу в интернете"), "the subagent's call on the line")
    assert "- [x] Найти письмо\n- [ ] **Проверить адрес**" in _markdown(shown)
    assert all("Чужой шаг" not in _markdown(f) for f in _frames(sender)), "another agent's plan was shown"
    search.release()
    await task


async def test_a_failure_in_the_status_code_never_changes_the_tool_outcome(sender, monkeypatch, caplog):
    # S12: Hermes skips a middleware that raises before next_call; this one must not raise at all, return the
    # result as it came, and let the tool's own failure through unchanged.
    adapter = sender.adapter
    await adapter.on_processing_start(_event(adapter))

    def broken(event: Any) -> None:
        raise RuntimeError("the status code failed")
    monkeypatch.setattr(status, "_deliver", broken)
    ok = _Call("web_search", result="found")
    ok.release()
    assert await ok.start() == "found"
    failure = ValueError("the tool failed")
    failing = _Call("terminal", result=failure)
    failing.release()
    with pytest.raises(ValueError) as raised:
        await failing.start()
    assert raised.value is failure
    await adapter.on_processing_complete(_event(adapter), ProcessingOutcome.SUCCESS)
    assert "status event(s) failed" in caplog.text


async def test_an_interim_message_that_is_no_heartbeat_is_sent_beside_the_preview(sender):
    # S4: a clarify explanation carries the same marker as the heartbeat and may begin with the same words.
    adapter = sender.adapter
    await adapter.on_processing_start(_event(adapter))
    result = await adapter.send(CHAT, "⏳ Работаю — так звучит вопрос", metadata={"_interim_send": True})
    assert result.success and result.message_id
    assert any("так звучит вопрос" in v.text for v in sender.shown(CHAT))


async def test_a_pending_status_frame_does_not_land_after_the_final(sender, monkeypatch):
    # S13, row 8: a status change waiting for its frame while the final goes out.
    monkeypatch.setattr(preview, "STATUS_FRAME_GAP", 0.3)
    adapter = sender.adapter
    await adapter.on_processing_start(_event(adapter))
    call = _Call("web_search", result="x")
    call.release()
    await call.start()  # two changes, one frame due in 0.3 s
    adapter.pause_typing_for_chat(CHAT)
    await adapter.send(CHAT, "The final answer")
    final = time.monotonic()
    await asyncio.sleep(0.6)
    assert not [f for f in _frames(sender) if f.at > final], "a frame landed after the final"
