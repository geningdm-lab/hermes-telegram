"""The live status on a real preview (hermes_telegram/status.py, docs/design-status.md): events reach the preview
of the turn that started them, through the turn's token, and change only its line and plan.

The composed adapter with a real python-telegram-bot ``Bot`` against the stand-in (checks/e2e/wire.py). Tool calls
go through Hermes' own ``run_tool_execution_middleware`` with this plugin's middleware registered in Hermes'
plugin manager, on worker threads the way Hermes runs them: with a copy of the turn's context (``asyncio.to_thread``
copies it, as hermes_cli/plugins_dispatch.py:388 and the gateway's executor do), or without one. Subagents run
inside Hermes' real ``delegated_child_context``, queued follow-ups under its ``set_session_vars(turn_event=...)``.
"""

import asyncio
import contextvars
import json
import re
import threading
import time
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from agent.delegation_context import delegated_child_context
from checks.e2e.wire import CHAT, sender_fixture  # noqa: F401  (the sender fixture)
from gateway.platforms.base import MessageEvent, ProcessingOutcome
from gateway.session_context import clear_session_vars, set_session_vars
from hermes_cli.middleware import run_tool_execution_middleware
from hermes_cli.plugins import get_plugin_manager
from hermes_telegram import preview, status
import tools.todo_tool  # noqa: E402,F401  (todo_list's schema in Hermes' registry, as the gateway's discovery puts it)

pytestmark = pytest.mark.e2e

FRAMES = ("sendRichMessageDraft", "sendMessageDraft")


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(preview, "STATUS_FRAME_GAP", 0.05)
    monkeypatch.setattr(preview, "RESHOW_DELAY", 0.1)


@pytest.fixture(autouse=True)
def middleware() -> Iterator[None]:
    """This plugin's middleware in Hermes' own manager, as ``register`` puts it there in a gateway."""
    chain = get_plugin_manager()._middleware.setdefault("tool_execution", [])
    chain.append(status.tool_execution)
    yield
    chain.remove(status.tool_execution)


def _event(adapter, *, message_id: str = "9", source_message_id: Any = "9", thread_id: str | None = None,
           internal: bool = False) -> MessageEvent:
    source = adapter.build_source(chat_id=CHAT, chat_type="dm", user_id=CHAT, message_id=source_message_id,
                                  thread_id=thread_id)
    return MessageEvent(text="work on it", source=source, message_id=message_id, internal=internal)


def _frames(sender, since: int = 0) -> list:
    return [c for c in sender.standin.calls_of(*FRAMES)[since:] if not c.faulted]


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


def _a_frame(sender, test: Callable[[Any], bool], since: int = 0) -> Callable[[], Any]:
    return lambda: next((f for f in _frames(sender, since) if test(f)), None)


async def _quiet(sender, since: int, seconds: float = 0.3) -> list:
    await asyncio.sleep(seconds)
    return _frames(sender, since)


class _Call:
    """A tool call through Hermes' execution middleware chain, on a worker thread, held until ``release``. The
    terminal records what reached the tool."""

    def __init__(self, tool: str, args: Any = None, result: Any = "done", *, subagent: bool = False,
                 follow_up: Any = None) -> None:
        self.tool, self.result, self.subagent, self.follow_up = tool, result, subagent, follow_up
        self.args = {} if args is None else args
        self.gate = threading.Event()
        self.received: list[Any] = []

    def _terminal(self, args: Any) -> Any:
        self.received.append(args)
        self.gate.wait(5)
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result

    def run(self) -> Any:
        tokens = set_session_vars(turn_event=self.follow_up) if self.follow_up is not None else None
        try:
            if self.subagent:
                with delegated_child_context("child-session"):
                    return run_tool_execution_middleware(self.tool, self.args, self._terminal)
            return run_tool_execution_middleware(self.tool, self.args, self._terminal)
        finally:
            if tokens is not None:
                clear_session_vars(tokens)

    def start(self) -> "asyncio.Task[Any]":
        return asyncio.get_running_loop().create_task(asyncio.to_thread(self.run))  # copies this context

    def release(self) -> "_Call":
        self.gate.set()
        return self


def _todo(*items: tuple[str, str]) -> list[dict[str, str]]:
    return [{"id": str(i), "content": c, "status": s} for i, (c, s) in enumerate(items)]


def _result(todos: list[dict[str, str]]) -> str:
    return json.dumps({"todos": todos, "revision": 1, "summary": {}}, ensure_ascii=False)


async def test_the_line_names_the_running_tool_in_russian_and_thinks_again_after_it(sender):
    # S1, S3 with Hermes' own catalog: the running tool by what it does, then a new thinking frame after it.
    adapter = sender.adapter
    await adapter.on_processing_start(_event(adapter))
    assert _line(_frames(sender)[0]) == "Думаю..."
    search = _Call("web_search", {"query": "секретный запрос"}, result={"hits": 3})
    task = search.start()
    shown = await _until(_a_frame(sender, lambda f: _line(f) == "Ищу в интернете"), "the running search")
    after = _frames(sender).index(shown) + 1
    search.release()
    assert await task == {"hits": 3}
    thinking = await _until(_a_frame(sender, lambda f: _line(f) == "Думаю...", after), "thinking after the search")
    assert thinking.params.get("can_stop") is True
    assert all("секретный" not in _markdown(f) for f in _frames(sender)), "an argument reached the preview"


async def test_the_middleware_passes_the_call_through_untouched_even_when_the_status_code_fails(
        sender, monkeypatch, caplog):
    # S12, through Hermes' chain: the tool runs once, with the very arguments, and its result or failure comes back
    # as it was, whether the status code fails before the call or after it.
    adapter = sender.adapter
    await adapter.on_processing_start(_event(adapter))
    real = status._deliver

    def failing_on(kind: type) -> Callable[[Any], None]:
        def deliver(event: Any) -> None:
            if isinstance(event, kind):
                raise RuntimeError("the status code failed")
            real(event)
        return deliver

    for broken in (status.CallStarted, status.CallEnded):
        monkeypatch.setattr(status, "_deliver", failing_on(broken))
        args, result = {"query": "q"}, object()
        call = _Call("web_search", args, result=result).release()
        assert await call.start() is result
        assert len(call.received) == 1 and call.received[0] == args
        failure = ValueError("the tool failed")
        failing = _Call("terminal", result=failure).release()
        with pytest.raises(ValueError) as raised:
            await failing.start()
        assert raised.value is failure and len(failing.received) == 1
    await adapter.on_processing_complete(_event(adapter), ProcessingOutcome.SUCCESS)
    assert "status event(s) failed" in caplog.text


async def test_only_the_turn_that_started_the_work_gets_its_events(sender):
    # S11: the token decides. An earlier turn's call, a context with no token, an internal event's work and a
    # synthetic queued follow-up (Hermes binds its event, and calls no on_processing_start for it) change nothing.
    adapter = sender.adapter
    loop = asyncio.get_running_loop()
    await adapter.on_processing_start(_event(adapter))
    first_token, first_turn = adapter._preview(CHAT).token, contextvars.copy_context()
    earlier = _Call("read_file")
    earlier_task = earlier.start()  # started in the first turn, held across the second's start
    await _until(_a_frame(sender, lambda f: _line(f) == "Читаю"), "the first turn's call")
    await adapter.on_processing_complete(_event(adapter), ProcessingOutcome.SUCCESS)
    assert first_token not in status._TARGETS, "the ended turn's token is still registered"

    await adapter.on_processing_start(_event(adapter, message_id="10", source_message_id="10"))
    since = len(sender.standin.calls_of(*FRAMES))
    late = _Call("web_extract")  # a call the earlier turn starts now, from its own context
    late_task = loop.run_in_executor(None, first_turn.run, late.run)
    detached = _Call("browser_exec").release()
    stray = loop.run_in_executor(None, detached.run)  # an executor that copies no context: no token
    synthetic = MessageEvent(text="", source=adapter._preview(CHAT).source, internal=True)
    follow_up = _Call("terminal", follow_up=synthetic)  # the second turn's context, running another event
    follow_up_task = follow_up.start()
    await adapter.on_processing_start(_event(adapter, message_id="11", source_message_id="11", internal=True))
    background = _Call("session_search").release()  # work of the internal event, in the same task
    await background.start()
    shown = [_line(f) for f in await _quiet(sender, since, 0.5)]
    for call in (earlier, late, follow_up):
        call.release()
    await asyncio.gather(earlier_task, late_task, stray, follow_up_task)
    assert not [s for s in shown if s != "Думаю..."], shown


async def test_a_turn_moved_into_a_new_topic_without_its_message_id_still_gets_its_status(sender):
    # S11: Hermes moved a root DM into a new topic and cleared the source's message id
    # (plugins/platforms/telegram/telegram_topic_transfer.py:53); the event keeps its own.
    adapter = sender.adapter
    await adapter.on_processing_start(_event(adapter, source_message_id=None, thread_id="7"))
    call = _Call("terminal")
    task = call.start()
    shown = await _until(_a_frame(sender, lambda f: _line(f) == "Выполняю"), "the topic's preview following it")
    assert str(shown.params.get("message_thread_id")) == "7"
    call.release()
    await task


async def test_a_headline_reaches_only_the_preview_of_the_calling_turn(sender):
    # S8, S11: telegram_status of a turn whose preview a queued follow-up replaced sets nothing there.
    adapter = sender.adapter
    await adapter.on_processing_start(_event(adapter))
    old = adapter._preview(CHAT).token
    assert await adapter.set_preview_status(CHAT, None, status.headline("Готовлю\nитог"), old)
    await _until(_a_frame(sender, lambda f: _line(f) == "Готовлю итог<br>Думаю..."), "the headline, one line of its own")
    await adapter.on_processing_start(_event(adapter, message_id="10", source_message_id="10"))
    since = len(sender.standin.calls_of(*FRAMES))
    assert not await adapter.set_preview_status(CHAT, None, "Чужой заголовок", old)
    assert all("Чужой" not in _markdown(f) for f in await _quiet(sender, since))


async def test_the_plan_follows_writes_only(sender):
    # S9: a write shows three items and every later write replaces them; reads (todos omitted or null) and a
    # rejected write leave it; a write that empties the list removes it.
    adapter = sender.adapter
    await adapter.on_processing_start(_event(adapter))
    first = _todo(("Найти письмо", "completed"), ("Проверить адрес", "in_progress"), ("Показать точку", "pending"),
                  ("Ответить", "pending"))
    second = _todo(("Найти письмо", "completed"), ("Проверить адрес", "cancelled"), ("Спросить адрес", "in_progress"))
    plan_frame = lambda text: _a_frame(sender, lambda f: text in _markdown(f))  # noqa: E731

    async def call(args: Any, result: str) -> None:
        await _Call("todo_list", args, result=result).release().start()

    await call({}, _result(first))  # a read of a list hydrated from history
    assert not [f for f in await _quiet(sender, 0) if "Проверить адрес" in _markdown(f)], "a read showed the plan"
    # Live run of slice 2: a model wrote `todos` as a JSON string, which Hermes coerces before the tool runs.
    await call({"todos": json.dumps(first, ensure_ascii=False)}, _result(first))
    await _until(plan_frame("- [x] Найти письмо\n- [ ] **Проверить адрес**\n- [ ] Показать точку"), "the plan")
    await call({"todos": second, "merge": True}, _result(second))
    await _until(plan_frame("- [ ] ~~Проверить адрес~~\n- [ ] **Спросить адрес**"), "the replaced plan")
    since = len(sender.standin.calls_of(*FRAMES))
    await call({"todos": None}, _result(first))
    await call({"todos": [{"id": "1"}]}, json.dumps({"error": "content is required"}))
    assert not [f for f in await _quiet(sender, since) if "Показать точку" in _markdown(f)]
    await call({"todos": []}, _result([]))
    cleared = await _until(_a_frame(sender, lambda f: "- [" not in _markdown(f), since), "the plan removed")
    assert _line(cleared) == "Думаю..."


async def test_a_subagent_is_shown_as_the_agents_and_its_plan_does_not_replace_the_turns(sender):
    # S7, S10.
    adapter = sender.adapter
    await adapter.on_processing_start(_event(adapter))
    mine = _todo(("Найти письмо", "completed"), ("Проверить адрес", "in_progress"))
    await _Call("todo_list", {"todos": mine}, result=_result(mine)).release().start()
    await _until(_a_frame(sender, lambda f: "- [ ] **Проверить адрес**" in _markdown(f)), "the plan")
    theirs = _todo(("Чужой шаг", "in_progress"))
    await _Call("todo_list", {"todos": theirs}, result=_result(theirs), subagent=True).release().start()
    search = _Call("web_search", subagent=True)
    task = search.start()
    shown = await _until(_a_frame(sender, lambda f: _line(f) == "Агент: Ищу в интернете"), "the subagent's call")
    assert "- [x] Найти письмо\n- [ ] **Проверить адрес**" in _markdown(shown)
    assert all("Чужой шаг" not in _markdown(f) for f in _frames(sender)), "another agent's plan was shown"
    search.release()
    await task


async def test_a_plan_in_cjk_goes_as_a_plain_draft_with_hermes_markers(sender):
    # The Telegram Desktop guard reads the whole frame (preview.py ``_rich_unsafe_here``), the plan included.
    adapter = sender.adapter
    await adapter.on_processing_start(_event(adapter))
    plan = _todo(("読む", "completed"), ("書く", "in_progress"))
    await _Call("todo_list", {"todos": plan}, result=_result(plan)).release().start()
    plain = await _until(_a_frame(sender, lambda f: f.method == "sendMessageDraft"), "a plain draft")
    assert "[x] 読む\n[>] 書く" in _markdown(plain)


async def test_the_heartbeat_is_dropped_only_beside_this_topics_preview_while_its_draft_is_shown(sender, monkeypatch):
    # S4. Who sends a heartbeat is read from the stack (status.sent_by_heartbeat), and checked against Hermes'
    # real heartbeat in test_status_gateway.py; here every interim send counts as one.
    adapter = sender.adapter
    monkeypatch.setattr(status, "sent_by_heartbeat", lambda: True)
    beat = {"_interim_send": True}
    await adapter.on_processing_start(_event(adapter, thread_id="5"))
    dropped = await adapter.send(CHAT, "⏳ Работаю — 3 мин", metadata={**beat, "thread_id": "5"})
    assert dropped.success and not dropped.message_id
    root = await adapter.send(CHAT, "⏳ Работаю — 3 мин", metadata=beat)  # the root chat, not topic 5
    assert root.success and root.message_id
    adapter._preview(CHAT, "5").last_push = time.monotonic() - preview.DRAFT_LIFETIME  # the draft expired unseen
    late = await adapter.send(CHAT, "⏳ Работаю — 6 мин", metadata={**beat, "thread_id": "5"})
    assert late.success and late.message_id


async def test_an_interim_message_that_is_no_heartbeat_is_sent_beside_the_preview(sender):
    # S4: a clarify explanation carries the same marker as the heartbeat and may begin with the same words.
    adapter = sender.adapter
    await adapter.on_processing_start(_event(adapter))
    result = await adapter.send(CHAT, "⏳ Работаю — так звучит вопрос", metadata={"_interim_send": True})
    assert result.success and result.message_id


async def test_a_cancelled_first_frame_leaves_no_preview_and_no_token(sender, monkeypatch):
    # A Stop while a queued follow-up's first frame is on its way: Hermes awaits that start hook before the
    # follow-up's completion can run (gateway/run_turn.py:1759), so the preview must not outlive it.
    adapter = sender.adapter
    held = asyncio.Event()

    async def hold(_preview: Any) -> str:
        held.set()
        await asyncio.sleep(10)
        return preview.OK
    monkeypatch.setattr(adapter, "_push_frame", hold)
    start = asyncio.get_running_loop().create_task(adapter.on_processing_start(_event(adapter)))
    await held.wait()
    token = adapter._preview(CHAT).token
    start.cancel()
    with pytest.raises(asyncio.CancelledError):
        await start
    assert adapter._preview(CHAT) is None and token not in status._TARGETS


async def test_stop_keeps_the_partial_answer_without_the_plan(sender):
    # S13, row 9: the plan is drawn beside the answer, never part of what Stop keeps.
    adapter = sender.adapter
    await adapter.on_processing_start(_event(adapter))
    plan = _todo(("Найти письмо", "in_progress"))
    await _Call("todo_list", {"todos": plan}, result=_result(plan)).release().start()
    await adapter.send_draft(CHAT, 77, "Половина ответа")
    await _until(_a_frame(sender, lambda f: "Найти письмо" in _markdown(f) and "Половина" in _markdown(f)), "both")
    from types import SimpleNamespace
    pressed = {"chat": {"id": int(CHAT)}, "draft_id": 77}
    await adapter._on_generation_stopped(SimpleNamespace(api_kwargs={"stopped_message_generation": pressed}), None)
    kept = await _until(lambda: [v.text for v in sender.shown(CHAT) if "Половина" in v.text], "the kept partial")
    assert all("Найти письмо" not in text for text in kept), kept


async def test_a_pending_status_frame_never_lands_after_the_final(sender, monkeypatch):
    # S13, row 8: a plan on screen, a status change waiting for its frame, then the final.
    adapter = sender.adapter
    await adapter.on_processing_start(_event(adapter))
    plan = _todo(("Найти письмо", "in_progress"))
    await _Call("todo_list", {"todos": plan}, result=_result(plan)).release().start()
    await _until(_a_frame(sender, lambda f: "Найти письмо" in _markdown(f)), "the plan")
    monkeypatch.setattr(preview, "STATUS_FRAME_GAP", 0.5)
    await _Call("web_search").release().start()  # changes whose frame is due in up to 0.5 s
    assert adapter._preview(CHAT).status_frame_due
    adapter.pause_typing_for_chat(CHAT)
    await adapter.send(CHAT, "The final answer")
    final = next(c for c in sender.standin.calls_of("sendMessage", "sendRichMessage")
                 if "final answer" in _markdown(c))
    await asyncio.sleep(0.8)
    assert not [f for f in _frames(sender) if f.at > final.at], "a frame landed after the final"
