"""The status line's own rules (hermes_telegram/status.py, docs/design-status.md): what the line says for the
turn's events, how long a state shows, and what of the plan is drawn. Pure logic, no Telegram."""

import json

import pytest

from hermes_telegram import status
from hermes_telegram.status import (ApprovalOpened, ApprovalSettled, CallEnded, CallStarted, LiveState, ModelAnswered,
                                    ModelFailed, ModelRequested, PlanItem)


@pytest.fixture
def catalogs(tmp_path, monkeypatch):
    """Hermes' bundled catalogs replaced by these files (agent/i18n.py reads HERMES_BUNDLED_LOCALES)."""
    from agent.i18n import reset_language_cache

    def write(**files: str) -> None:
        for lang, text in files.items():
            (tmp_path / f"{lang}.yaml").write_text(text, encoding="utf-8")
        monkeypatch.setenv("HERMES_BUNDLED_LOCALES", str(tmp_path))
        reset_language_cache()
    yield write
    monkeypatch.undo()
    reset_language_cache()


def test_a_tool_is_named_in_russian_by_what_it_does_never_in_english_or_by_its_name(catalogs):
    # S1, owner decision 4: Hermes' own Russian verb; one its Russian catalog lacks falls back to English inside
    # Hermes' t(), and is not shown; then the plugin's table; then a generic phrase, never the tool's name.
    catalogs(en='display:\n  verb:\n    read_file: "Reading"\n    web_search: "Searching the web"\n',
             ru='display:\n  verb:\n    read_file: "Читаю"\n')
    assert status.label("read_file") == "Читаю"
    assert status.label("web_search") == "Использую инструмент"
    assert status.label("browser_exec") == "Работаю с сайтом"
    assert status.label("mcp_gmail_send_message") == "Использую инструмент"


def test_running_calls_are_counted_by_their_own_start_and_end_whatever_order_they_end_in():
    # S2, S3: two calls without ids ending in reverse order; a FIFO by name would leave the finished one shown.
    state = LiveState(started_at=0.0)
    first, second = object(), object()
    state.apply(CallStarted(first, "Ищу в интернете", False), 1.0)
    state.apply(CallStarted(second, "Читаю", False), 1.0)
    assert state.text == "Читаю и ещё 1"
    state.apply(CallEnded(second), 2.0)
    assert state.text == "Ищу в интернете"
    state.apply(CallEnded(first), 3.0)
    assert state.text == "Думаю..."


@pytest.mark.parametrize(("events", "expected"), [
    # S5: any request after an error is a retry, a fallback or credential rotation included; success clears.
    ([ModelFailed()], "Модель ответила ошибкой"),
    ([ModelFailed(), ModelRequested()], "Повторяю запрос к модели"),
    ([ModelFailed(), ModelRequested(), ModelAnswered()], "Думаю..."),
    ([ModelRequested()], "Думаю..."),  # an ordinary request is no retry
    # S6: until the last open approval settles; an approval outranks a model error and a running tool.
    ([ApprovalOpened("a"), ApprovalOpened("b"), ApprovalSettled("a")], "Жду подтверждения"),
    ([ApprovalOpened("a"), ApprovalOpened("b"), ApprovalSettled("a"), ApprovalSettled("b")], "Думаю..."),
    ([ModelFailed(), ApprovalOpened("a")], "Жду подтверждения"),
])
def test_the_line_follows_model_errors_and_approvals_by_precedence(events, expected):
    state = LiveState(started_at=0.0)
    state.apply(CallStarted(object(), "Выполняю", False), 0.0)
    for event in events:
        state.apply(event, 1.0)
    if expected == "Думаю...":
        expected = "Выполняю"  # the tool started first is still running
    assert state.text == expected


def test_a_subagents_tool_is_shown_as_the_agents():
    # S7.
    state = LiveState(started_at=0.0)
    state.apply(CallStarted(object(), "Ищу в интернете", True), 0.0)
    assert state.text == "Агент: Ищу в интернете"


def test_the_line_shows_how_long_a_state_has_lasted_from_ten_seconds_on():
    # S3, owner decision 5: the time of the current state, not of the turn.
    state = LiveState(started_at=100.0)
    assert state.line("", 109.9) == "Думаю..."
    assert state.line("", 112.0) == "Думаю... · 12 с"
    state.apply(CallStarted(object(), "Ищу в интернете", False), 112.0)  # a new state starts its own clock
    assert state.line("", 115.0) == "Ищу в интернете"
    assert state.line("Проверяю доставку", 177.0) == "Проверяю доставку · Ищу в интернете · 1 мин 5 с"


@pytest.mark.parametrize(("seconds", "shown"), [(59, "59 с"), (60, "1 мин"), (61, "1 мин 1 с"), (3600, "1 ч"),
                                                 (3780, "1 ч 3 мин")])
def test_elapsed_time_reads_in_russian_units(seconds, shown):
    assert status.elapsed(seconds) == shown


def test_the_headline_is_one_line_and_a_long_one_is_cut_before_the_live_state():
    # S8: newlines would make the two-line frame that only the acceptance probe may send (S14).
    assert status.headline("Готовлю итог\n\n  по отчёту ") == "Готовлю итог по отчёту"
    assert len(status.headline("я" * 300)) == status.HEADLINE_MAX
    state = LiveState(started_at=0.0)
    for _ in range(40):  # a live state long enough to push the line past its cap
        state.apply(CallStarted(object(), "Использую инструмент", True), 0.0)
    line = state.line(status.headline("я" * 300), 100.0)
    assert len(line) <= status.LINE_MAX and line.endswith("Агент: Использую инструмент и ещё 39 · 1 мин 40 с")


def _items(*statuses: str) -> tuple[PlanItem, ...]:
    return tuple(PlanItem(f"step {i}", s) for i, s in enumerate(statuses))


@pytest.mark.parametrize(("statuses", "window"), [
    # Owner decision 6: previous, current, next; the first or last three at the ends of the list.
    (("completed", "completed", "in_progress", "pending", "pending"), (1, 2, 3)),
    (("in_progress", "pending", "pending", "pending"), (0, 1, 2)),
    (("pending", "pending", "pending", "pending"), (0, 1, 2)),  # no current item: the first pending one
    (("completed", "completed", "cancelled", "completed"), (1, 2, 3)),  # all done: the last three
    (("completed", "in_progress"), (0, 1)),
])
def test_the_plan_shows_three_items_around_the_current_one(statuses, window):
    items = _items(*statuses)
    assert status.plan_window(items) == tuple(items[i] for i in window)


def test_the_plan_is_drawn_as_a_task_list_with_its_text_shown_as_written():
    items = (PlanItem("Найти письмо", "completed"), PlanItem("Проверить *адрес* <b>", "in_progress"),
             PlanItem("Старый шаг", "cancelled"), PlanItem("Показать точку", "pending"))
    assert status.plan_markdown(items) == (
        "- [x] Найти письмо\n- [ ] **Проверить \\*адрес\\* \\<b\\>**\n- [ ] ~~Старый шаг~~")
    assert status.plan_plain(items) == "[x] Найти письмо\n[>] Проверить *адрес* <b>\n[~] Старый шаг"
    long = PlanItem("слово " * 30, "pending")
    assert status.plan_plain((long,)) == "[ ] " + ("слово " * 13).strip() + "…"


def test_only_a_valid_todo_list_result_becomes_a_plan():
    written = json.dumps({"todos": [{"id": "1", "content": "Найти письмо", "status": "done-ish"}], "revision": 2,
                          "summary": {}}, ensure_ascii=False)
    assert status.parse_plan(written) == (PlanItem("Найти письмо", "pending"),)  # an unknown status reads as pending
    assert status.parse_plan(json.dumps({"todos": [], "revision": 3})) == ()  # a cleared list removes the plan
    assert status.parse_plan(json.dumps({"error": "todos must be a list"})) is None  # a rejected write
    assert status.parse_plan("not json") is None
