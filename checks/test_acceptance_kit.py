"""The acceptance kit (acceptance/): its proxy, readers and playbook decide what a live run checks, so a wrong
one makes a good run fail or a bad one pass. Checked here offline: the proxy with python-telegram-bot's own
requests in front of a fake Telegram, the readers on Bot API types as core.telegram.org documents them."""

import argparse
import hashlib
import json
import re
from pathlib import Path

from aiohttp import web
from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup

from acceptance import rows
from acceptance.evidence import messages, of_type, shown, table_cells, timeline, uploads
from acceptance.recorder import Recorder

TOKEN = "123456:acceptance-test-token-value"
_CHAT = {"id": 42, "type": "private", "first_name": "Owner"}


async def _fake_telegram(received: list[tuple[str, bytes]]) -> tuple[web.AppRunner, str]:
    updates = [[{"update_id": 9, "message": {"message_id": 5, "date": 0, "chat": _CHAT, "from": {"id": 42, "is_bot": False, "first_name": "Owner"},
                                             "text": "r2"}}]]

    async def api(request: web.Request) -> web.Response:
        method = request.match_info["method"]
        received.append((method, await request.read()))
        base = {"message_id": 7, "date": 0, "chat": _CHAT}
        if method == "getUpdates":
            return web.json_response({"ok": True, "result": updates.pop(0) if updates else []})
        result = {
            "getMe": {"id": 1, "is_bot": True, "first_name": "Bot", "username": "bot"},
            "sendDocument": {**base, "document": {"file_id": "f", "file_unique_id": "u", "file_name": "sample.zip"}},
            "sendMessage": {**base, "text": "Pick", "reply_markup": {"inline_keyboard": [[{"text": "Rome",
                                                                                           "callback_data": "rome"}]]}},
            "sendRichMessageDraft": True,
        }[method]
        return web.json_response({"ok": True, "result": result})

    app = web.Application()
    app.router.add_post("/bot{token}/{method}", api)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    return runner, f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"


async def test_the_proxy_passes_calls_through_unchanged_and_records_them_without_the_token(tmp_path: Path) -> None:
    received: list[tuple[str, bytes]] = []
    upstream, upstream_url = await _fake_telegram(received)
    log = tmp_path / "record.jsonl"
    recorder = Recorder(log, TOKEN, upstream=upstream_url)
    api = await recorder.start()
    # Bytes a sloppy multipart reader changes: CRLFs and a boundary-like line inside the file.
    data = b"\r\n--x\r\nnot a part\r\n\r\n" + bytes(range(256)) * 40 + b"\r\n"
    try:
        async with Bot(TOKEN, base_url=f"{api}/bot", base_file_url=f"{api}/file/bot") as bot:
            sent = await bot.send_document(42, document=data, filename="sample.zip")
            await bot.send_message(42, "Pick", reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("Rome", callback_data="rome")]]))
            await bot.get_updates(timeout=0)
            await bot.get_updates(timeout=0)
        # Row S14's probe: the kit's own call as the bot, through the same upstream, recorded like the bot's.
        probe = await recorder.probe("sendRichMessageDraft", {"chat_id": 42, "draft_id": 5,
                                                              "rich_message": {"markdown": "<tg-thinking>a</tg-thinking>"}})
    finally:
        await recorder.stop()
        await upstream.cleanup()
    assert probe.ok and recorder.calls[-1] is probe
    assert any(method == "sendRichMessageDraft" for method, _ in received)

    assert sent.document.file_name == "sample.zip"  # Telegram's answer reached the bot
    upload = next(body for method, body in received if method == "sendDocument")
    assert data in upload  # forwarded as python-telegram-bot sent it
    (document,) = [c for c in recorder.calls if c.method == "sendDocument"]
    assert uploads(document) == [{"upload": "sample.zip", "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}]
    (choice,) = [c for c in recorder.calls if c.method == "sendMessage"]
    assert choice.params["reply_markup"] == {"inline_keyboard": [[{"text": "Rome", "callback_data": "rome"}]]}
    assert str(choice.params["chat_id"]) == "42" and choice.params["text"] == "Pick"
    assert [u.kind for u in recorder.updates] == ["message"] and recorder.updates[0].body["text"] == "r2"
    assert not [c for c in recorder.calls if c.method == "getUpdates"]  # empty polls are not calls
    assert TOKEN not in log.read_text() and TOKEN.split(":")[1] not in log.read_text()


def _rich(*blocks: dict) -> dict:
    return {"message_id": 3, "date": 0, "chat": _CHAT, "rich_message": {"blocks": list(blocks)}}


def test_the_readers_see_a_rich_message_as_the_owner_reads_it() -> None:
    from acceptance.recorder import Call

    table = {"type": "table", "cells": [[{"text": {"type": "bold", "text": c}, "align": "left", "valign": "top"}
                                         for c in r] for r in rows.TABLE_ROWS]}
    message = _rich({"type": "heading", "size": 1, "text": "Heading one"},
                    {"type": "paragraph", "text": ["Plain, ", {"type": "bold", "text": "bold"}, " and a ",
                                                   {"type": "url", "text": "link", "url": "https://x.example"}]},
                    {"type": "mathematical_expression", "expression": rows.FORMULA}, table,
                    {"type": "list", "items": [{"label": "1.", "type": "1", "value": 1,
                                                "blocks": [{"type": "paragraph", "text": "one"}]}]})
    text = shown(message)
    assert "Heading one" in text and "Plain, bold and a link" in text and rows.FORMULA in text
    assert "x.example" not in text and not rows._LITERAL.search(text) and "\n1. one" in text
    assert [n["type"] for n in of_type(message, "1")] == []  # a list item is not a block
    assert rows._LITERAL.search("Plain, **bold**")
    (found,) = of_type(message, "table")
    assert table_cells(found) == rows.TABLE_ROWS
    assert [n["expression"] for n in of_type(message, "mathematical_expression")] == [rows.FORMULA]

    album = Call(0.0, "sendMediaGroup", {"media": [{"type": "photo", "media": "attach://b"},
                                                   {"type": "photo", "media": "attach://a"}],
                                         "a": {"upload": "a.png", "size": 1, "sha256": "aa"},
                                         "b": {"upload": "b.png", "size": 1, "sha256": "bb"}}, True,
                 result=[{"message_id": 1, "photo": [], "media_group_id": "g"},
                         {"message_id": 2, "photo": [], "media_group_id": "g"}])
    assert [u["upload"] for u in uploads(album)] == ["b.png", "a.png"]  # the album's order, not the form's
    assert [m["message_id"] for _, m in messages([album])] == [1, 2]
    assert any("table 4 columns x 7 rows:" in line for line in timeline([Call(0.0, "sendRichMessage", {}, True,
                                                                               result=message)], []))


def test_every_code_a_row_asks_for_is_in_the_playbook_and_the_playbook_fits_soul_md() -> None:
    source = Path(rows.__file__).read_text()
    asked = {code.split()[0] for code in re.findall(r'run\.send\("([^"]+)"', source)}
    asked |= {code for code in re.findall(r'\(\("(r\w+)", ', source)}  # row 4's loop over its codes
    asked |= set(re.findall(r'\("(r1l?)", "(?:short|long)"\)', source))
    assert asked and asked <= set(rows.PLAYBOOK), asked - set(rows.PLAYBOOK)
    # Each marker a row waits for is one the playbook tells the agent to write (row 4 once waited for "R4A done").
    awaited = set(re.findall(r'run\.reply\([^,]+, "([^"]+)"', source)) | {done for done, _, _ in rows._ALBUMS.values()}
    steps = rows.playbook({n: Path(n) for n in _SAMPLE_NAMES})
    assert awaited and all(marker in steps for marker in awaited), [m for m in awaited if m not in steps]
    from acceptance.samples import SAMPLES

    text = rows.playbook({n: SAMPLES / f"acceptance-{n}.png" for n in _SAMPLE_NAMES})  # paths as long as the real
    assert len(text) < 20_000  # Hermes truncates a SOUL.md beyond CONTEXT_FILE_MAX_CHARS (agent/prompt_builder.py)


_SAMPLE_NAMES = ["document", "photo", "video", "audio", "voice", "big", "empty", "stop",
                 *(f"photo-{n:02d}" for n in range(1, 13))]


def test_the_report_names_each_failed_check_and_the_owners_no() -> None:
    from acceptance.__main__ import _report
    from acceptance.rows import Result

    ok = rows.Result("2", "A table", checks=[("cells equal", True, "")], observed=[("looks right?", True)])
    bad = Result("11", "A choice", checks=[("one incoming choice", False, "['a', 'b']")], observed=[("notice?", False)])
    probe = Result("S14", "A probe", findings=["S14 probe with a <br>: one line"])  # a finding, not a verdict
    report = _report([ok, bad, probe], 0.0, argparse.Namespace(bot="vtadevbot", provider="anthropic", model="m"),
                     "rec.jsonl")
    assert "| 2 | A table | pass |" in report and "| 11 | A choice | FAIL |" in report
    assert "- FAIL: one incoming choice (['a', 'b'])" in report and "- owner NO: notice?" in report
    assert "| S14 | A probe | pass |" in report and "- finding: S14 probe with a <br>: one line" in report


def test_the_long_sample_of_row_1_is_longer_than_one_message() -> None:
    from hermes_telegram.rich import split_markdown

    # Six parts fit in one rich message, so the first live run's "several messages" could not pass.
    assert len(split_markdown(rows.LONG)) > 1


def test_a_run_empties_only_a_home_the_kit_made(tmp_path: Path, monkeypatch) -> None:
    import pytest

    from acceptance import home

    foreign = tmp_path / "someone-else"
    foreign.mkdir()
    (foreign / "config.yaml").write_text("theirs")
    monkeypatch.setattr(home, "HOME", foreign)
    with pytest.raises(SystemExit):
        home._fresh_home()
    assert (foreign / "config.yaml").read_text() == "theirs"

    ours = tmp_path / "ours"
    monkeypatch.setattr(home, "HOME", ours)
    home._fresh_home()
    (ours / "skills" / "devops").mkdir(parents=True)
    (ours / "state.db").write_text("x")
    (ours / "logs").mkdir()
    (ours / "logs" / "gateway.log").write_text("kept")
    home._fresh_home()
    assert sorted(p.name for p in ours.iterdir()) == [home._MARK, "logs"]
    assert (ours / "logs" / "gateway.log").read_text() == "kept"


def test_the_acceptance_home_keeps_the_owners_business_chats(tmp_path: Path, monkeypatch) -> None:
    # Rows B1 to BL. Bug: the home without business_inbox, so the run sees an inbox that stores nothing.
    from ruamel.yaml import YAML

    from acceptance import home

    monkeypatch.setattr(home, "HOME", tmp_path / "hermes")
    home.prepare(42, provider="anthropic", model="m", api="http://127.0.0.1:1", playbook="# p")
    config = YAML().load((tmp_path / "hermes" / "config.yaml").read_text())
    assert config["platforms"]["telegram"]["extra"]["business_inbox"] == {"owners": {"42": "default"}}


def test_the_business_rows_flag_any_call_into_the_chat_but_a_connection_lookup() -> None:
    # B7 live. Bugs: a send into the chat passing because it names no connection; the allowed lookup flagged.
    from acceptance.recorder import Call

    calls = [Call(0.0, "getBusinessConnection", {"business_connection_id": "bc"}, True),
             Call(0.0, "sendMessage", {"chat_id": 4242, "text": "hi"}, True),
             Call(0.0, "readBusinessMessage", {"business_connection_id": "bc", "chat_id": 4242}, True),
             Call(0.0, "sendMessage", {"chat_id": 42, "text": "the owner's own chat"}, True),
             Call(0.0, "getUpdates", {}, True)]
    assert rows.into_business(calls, 4242) == ["sendMessage", "readBusinessMessage"]
    # Review, slice 3: the rows read the raw record, where typing in the chat is a call like any other.
    rec = Recorder(Path("unused"), "x")
    rec.calls = [Call(5.0, "sendChatAction", {"chat_id": 4242, "action": "typing"}, True)]
    assert rows.into_business(rows._calls(argparse.Namespace(rec=rec), 0.0), 4242) == ["sendChatAction"]


async def test_the_business_rows_pass_a_dry_run_on_synthetic_updates(tmp_path: Path, monkeypatch) -> None:
    # Rows B1 to BL offline, before an owner spends a live session on them. Telegram's updates are synthetic and
    # the inbox is written as the gateway would; the rows read it back with the real `hermes telegram inbox` from
    # the acceptance home. Bugs: a row waiting for an update shape Telegram does not send; a row reading the
    # contract's output by a key it does not have.
    import asyncio
    import sqlite3
    import time

    from acceptance import home
    from acceptance.recorder import Recorder, Update
    from hermes_telegram.inbox import (ChatId, ConnectionId, ConnectionSeen, InboxStore, Limits, MessageId,
                                       MessageSeen, MessagesDeleted, OwnerId, STORE_NAME)

    owner, contact, cid = 42, 4242, ConnectionId("bc-live")
    monkeypatch.setattr(home, "HOME", tmp_path / "hermes")
    monkeypatch.setattr(rows, "HOME", tmp_path / "hermes")
    monkeypatch.setattr(rows.secrets, "token_hex", lambda n: "abcd")
    real_sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda s: real_sleep(min(s, 0.05)))
    home.prepare(owner, provider="anthropic", model="m", api="http://127.0.0.1:1", playbook="# p")
    with sqlite3.connect(tmp_path / "hermes" / "state.db") as log:  # the agent's log, which no turn wrote to
        log.execute("CREATE TABLE messages (timestamp REAL, content TEXT)")
    store, limits = InboxStore(tmp_path / "hermes" / STORE_NAME), Limits(72, 1000)
    rec = Recorder(tmp_path / "record.jsonl", "x")
    asked: list[str] = []

    async def yes(question: str) -> bool:
        asked.append(question)
        return not question.startswith("BL link 2")  # an honest "no" is a finding, not a failure

    async def nothing(line: str) -> None:
        say(line)  # B2's instruction comes with a pause: the owner sends, then presses Enter

    steps: list = []

    def say(line: str) -> None:  # the owner does what each instruction says, a moment after reading it
        if ">>> On iOS" in line:
            asyncio.get_running_loop().call_later(0.2, steps.pop(0))

    run = rows.Run(rec=rec, owner_id=owner, files={}, gateway=None, ask=yes, pause=nothing, say=say)
    ids = iter(range(100, 200))

    def telegram(kind: str, body: dict) -> None:
        rec.updates.append(Update(time.time(), {"update_id": next(ids), kind: body}))

    def message(mid: int, sender: int, text: str, edited: int = 0) -> None:
        body = {"message_id": mid, "date": int(time.time()), "business_connection_id": cid, "text": text,
                "chat": {"id": contact, "type": "private", "first_name": "Second"},
                "from": {"id": sender, "is_bot": False, "first_name": "x", "username": "second_account"}}
        telegram("edited_business_message" if edited else "business_message", {**body, **({"edit_date": edited}
                                                                                          if edited else {})})
        seen = MessageSeen(connection=cid, chat=ChatId(contact), chat_name="Second", message=MessageId(mid),
                           sender=sender, sender_name="x", via_bot=False, date=body["date"], edited=edited, text=text,
                           reply_to=None, forwarded=False, offline=False, attachments=(), media_group=None)
        store.keep_message(seen, OwnerId(owner), limits, None, int(time.time()))

    steps += [
        lambda: telegram("business_connection", {"id": cid, "user": {"id": owner, "is_bot": False, "first_name": "O"},
                                                 "user_chat_id": owner, "date": 0, "is_enabled": True,
                                                 "rights": {"can_reply": True}}),  # B1 asks for it off first
        lambda: (telegram("business_connection", {"id": cid, "user": {"id": owner, "is_bot": False,
                                                                       "first_name": "Owner"},
                                                  "user_chat_id": owner, "date": 0, "is_enabled": True,
                                                  "rights": {}}),
                 store.save_connection(ConnectionSeen(cid, OwnerId(owner), True, {}), None, int(time.time()))),
        lambda: message(7, contact, "b1-abcd are we still on for dinner?"),
        lambda: message(8, owner, "b2-abcd yes, at 8"),
        lambda: message(7, contact, "b1-abcd are we still on, at 9?", edited=int(time.time()) + 1),
        lambda: (telegram("deleted_business_messages", {"business_connection_id": cid, "message_ids": [7],
                                                         "chat": {"id": contact, "type": "private"}}),
                 store.mark_deleted(MessagesDeleted(cid, ChatId(contact), (MessageId(7),)), OwnerId(owner),
                                    limits, None, int(time.time()))),
        lambda: message(9, contact, "bl-abcd the link test"),
    ]
    results = []
    for key in ("B1", "B2", "B3", "BL"):
        title, fn = rows.ROWS[key]
        run.result = rows.Result(key, title)
        await fn(run)
        results.append(run.result)
    assert steps == []
    failed = [(r.row, what, detail) for r in results for what, ok, detail in r.checks if not ok]
    assert failed == []
    outcomes = next(detail for r in results for what, _, detail in r.checks if what.startswith("the link"))
    assert outcomes == ("the contract's: opens the message; openmessage: does not; resolve: opens the message; "
                        "t.me: opens the message")  # the username's forms are offered too
    assert all(r.passed for r in results)
    assert not any("4242" in q or "second_account" in q for q in asked)  # no ids in what the report keeps


def test_the_agent_log_check_tells_no_log_from_a_log_without_the_text(tmp_path: Path, monkeypatch) -> None:
    # Review, slice 3. Bug: "no agent turn saw it" passing because the agent's log is missing.
    import sqlite3

    monkeypatch.setattr(rows, "HOME", tmp_path)
    assert rows._agent_saw("b1-abcd", 0.0) is None
    with sqlite3.connect(tmp_path / "state.db") as log:
        log.execute("CREATE TABLE messages (timestamp REAL, content TEXT)")
        log.execute("INSERT INTO messages VALUES (10.0, 'user: b1-abcd are we still on?')")
    assert (rows._agent_saw("b1-abcd", 5.0), rows._agent_saw("b1-abcd", 20.0)) == (True, False)


async def test_without_an_agent_log_the_row_does_not_certify_that_no_turn_saw_it(tmp_path: Path, monkeypatch) -> None:
    # Review, slice 3. Bug: the missing log read as "nobody saw it".
    from acceptance.recorder import Recorder

    monkeypatch.setattr(rows, "HOME", tmp_path)
    monkeypatch.setattr(rows, "QUIET", 0.01)
    run = rows.Run(rec=Recorder(tmp_path / "record.jsonl", "x"), owner_id=42, files={}, gateway=None, ask=None,
                   pause=None, say=lambda _: None)
    run.result = rows.Result("B1", "t")
    await rows._nothing_happened(run, 0.0, 4242, ["b1-abcd"])
    assert [(what, ok, detail) for what, ok, detail in run.result.checks] == [
        ("the bot did nothing in the chat", True, "[]"),
        ("no agent turn saw it", False, "the acceptance home has no agent log to look in")]


async def test_the_status_rows_pass_a_dry_run_on_a_synthetic_record(monkeypatch, tmp_path: Path) -> None:
    # Rows 6, S4, S6, S9, S13 and S14 (docs/design-status.md, slice 2) offline, before an owner spends a live
    # session on them. The frames are the plugin's own rendering (status.plan_markdown, the line in
    # <tg-thinking>), the approval card carries Hermes' ea:<choice>:<id> buttons, and Telegram's updates are
    # synthetic. Bugs: a row reading the line or the plan in another shape than the plugin sends; a row waiting
    # for an update it never gets; a row passing a final that carries the plan.
    import asyncio
    import shutil
    import time

    from acceptance.recorder import Call, Recorder, Update
    from hermes_telegram import status

    owner = 42
    real_sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda s: real_sleep(min(s, 0.02)))
    monkeypatch.setattr(rows, "S6_TARGET", tmp_path / "row-s6-target")
    monkeypatch.setattr(rows, "agent_log", lambda owner_id, since: [])
    ids = iter(range(1, 1000))
    starts: list[dict] = []

    class Gateway:
        def start(self, **kwargs) -> None:
            starts.append(kwargs)

    def world(final_s9: str = "S9 done") -> tuple[Recorder, dict]:
        rec = Recorder(Path("unused"), "x")
        monkeypatch.setattr(rec, "_write", lambda entry: None)
        clock = [time.time()]

        def tick() -> float:  # the record's clock: a frame every 10 s, as the plugin refreshes
            clock[0] += 10
            return clock[0]

        def frame(text: str, plan=(), body: str = "") -> None:
            md = (f"<tg-thinking>{text}</tg-thinking>" + (f"\n\n{status.plan_markdown(plan)}" if plan else "")
                  + (f"\n\n{body}" if body else ""))
            rec.calls.append(Call(tick(), "sendRichMessageDraft",
                                  {"chat_id": owner, "draft_id": 7, "rich_message": {"markdown": md}, "can_stop": True},
                                  True))

        def message(text: str, **extra) -> dict:
            at = tick()
            result = {"message_id": next(ids), "text": text, **extra}
            rec.calls.append(Call(at, "sendMessage", {"chat_id": owner, "text": text}, True, result=result, done=at))
            return result

        def update(kind: str, body: dict) -> None:  # on the record's clock too, so rows' windows hold
            rec.updates.append(Update(tick(), {"update_id": next(ids), kind: body}))

        def sent(code: str) -> None:
            update("message", {"message_id": next(ids), "from": {"id": owner}, "chat": {"id": owner}, "text": code})

        def items(plan: list[dict]) -> tuple:
            return tuple(status.PlanItem(i["content"], i["status"]) for i in plan)

        first = items(rows._PLAN_FIRST)
        then = items([rows._PLAN_FIRST[0], *rows._PLAN_THEN])
        card: dict = {}

        def approval() -> None:
            card.update(message("Hermes wants to run a command", reply_markup={"inline_keyboard": [[
                {"text": "Once", "callback_data": "ea:once:1"}, {"text": "Deny", "callback_data": "ea:deny:1"}]]}))
            frame("Жду подтверждения", first[:2])

        def tapped() -> None:
            update("callback_query", {"id": "cb", "from": {"id": owner}, "data": "ea:once:1",
                                      "message": {"message_id": card["message_id"]}})
            shutil.rmtree(rows.S6_TARGET)  # the approved command ran
            frame("Выполняю", first[:2]), frame("Выполняю · 10 с", first[:2]), message("S6 done")

        acts = {
            "send the bot:  r6": lambda: (sent("r6"), frame("Думаю..."), frame("Выполняю"), frame("Выполняю · 10 с"),
                                          frame("Выполняю · 20 с"), frame("Читаю образцы<br>Выполняю"),
                                          frame("Читаю образцы<br>Выполняю · 10 с"), message("R6 done")),
            "send the bot:  s4": lambda: (sent("s4"), frame("Выполняю"), frame("Выполняю · 20 с"),
                                          frame("Выполняю · 30 с"), message("S4 done")),
            "send the bot:  s6": lambda: (sent("s6"), approval()),
            "tap the button that allows": tapped,
            "send the bot:  s9\n": lambda: (sent("s9"), frame("Думаю...", first), frame("Выполняю", first),
                                            frame("Выполняю", then), message(final_s9)),
            "send the bot:  s9b": lambda: (sent("s9b"), frame("Выполняю"), message("S9b done")),
            "send the bot:  s13": lambda: (sent("s13"), frame("Думаю...", first[:2], "one\ntwo")),
            "tap Stop on the preview": lambda: (update("stopped_message_generation", {"chat": {"id": owner}, "draft_id": 7}),
                                                message("⚡ Stopped."), message("one\ntwo\nthree")),
        }
        return rec, acts

    def say_for(acts: dict):
        def say(text: str) -> None:
            if ">>> On iOS" in text:
                act = next(a for key, a in acts.items() if key in text + "\n")
                asyncio.get_running_loop().call_later(0.05, act)
        return say

    async def nothing(_: str) -> None:
        return None

    probing: list[str] = []

    async def ask(question: str) -> bool:  # both probes are seen; the one with <br> shows one line
        if "do you see" in question:
            probing.append(question)
            return True
        return not (probing and "<br>" in probing[-1])

    async def probe(method: str, params: dict) -> Call:
        return Call(time.time(), method, params, True, result=True)

    async def run_rows(rec: Recorder, acts: dict, keys: tuple[str, ...]) -> list:
        monkeypatch.setattr(rec, "probe", probe)
        run = rows.Run(rec=rec, owner_id=owner, files={}, gateway=Gateway(), ask=ask, pause=nothing, say=say_for(acts))
        results = []
        for key in keys:
            title, fn = rows.ROWS[key]
            run.result = rows.Result(key, title)
            await fn(run)
            results.append(run.result)
        return results

    results = await run_rows(*world(), ("6", "S4", "S6", "S9", "S13", "S14"))
    failed = [(r.row, what, detail) for r in results for what, ok, detail in r.checks if not ok]
    assert failed == [], "\n".join(map(str, failed))
    assert starts == [{"notify_interval": 15}, {}]  # S4 restarts with the short heartbeat, then as before
    assert results[-1].findings == ["S14 probe with a line break: two lines", "S14 probe with a <br>: one line"]

    leaked = await run_rows(*world(final_s9="S9 done\n\nПоказать точку"), ("S9",))
    assert [what for what, ok, _ in leaked[0].checks if not ok] == ["S13: one answer, and no message carries the plan"]


def _card_message(message_id: int, text: str, chat: dict = _CHAT) -> dict:
    """A card as Telegram stores a rich message: its paragraphs as blocks (core.telegram.org, RichBlock)."""
    return {"message_id": message_id, "date": 0, "chat": chat,
            "rich_message": {"blocks": [{"type": "paragraph", "text": {"type": "plain", "text": text}}]}}


def test_the_card_rows_follow_each_card_through_its_edits_pins_and_pin_lines() -> None:
    # Rows C1 to C11 read a card's states from Telegram's answers. Bugs: Lumi's "C1 started" counted as a card;
    # an edit of another chat's message with the same id counted for the card; the status words read with their
    # activity; the owner's pin taken for the bot's pin line; a goal whose name the card's cut first line drops
    # (the first live run: every card row timed out on cards that worked).
    from acceptance.recorder import Call, Update
    from hermes_telegram.cards import Card, CardState, render

    goal = rows._goal(20, 20, "C1 alpha")
    card_as_sent = Card(subagent_id="sa-0-1234abcd", bot="vtadevbot", profile="", chat_id="42", thread_id=None,
                        reply_to="5", lang="en", task=goal, role="leaf", child_session_id="cs", parent_session_id="ps",
                        parent_turn_id="pt", state=CardState.QUEUED, started_at=0.0, updated_at=0.0)
    task = render(card_as_sent, 0.0, rich=False).splitlines()[0]
    other_chat = {"id": 77, "type": "private", "first_name": "Someone"}
    calls = [
        Call(0.5, "sendMessage", {"chat_id": 42}, True, {"message_id": 899, "date": 0, "chat": _CHAT,
                                                        "text": "C1 started"}, done=0.6),
        Call(1.0, "sendRichMessage", {"chat_id": 42, "reply_parameters": {"message_id": 5}}, True,
             _card_message(900, f"{task}\nwaiting to start")),
        Call(2.0, "pinChatMessage", {"chat_id": 42, "message_id": 900, "disable_notification": True}, True, True),
        Call(3.0, "editMessageText", {"chat_id": 42, "message_id": 900, "reply_markup": {"inline_keyboard": [[
            {"text": "Stop", "callback_data": "ts:tok"}]]}}, True,
             _card_message(900, f"{task}\nworking: 2 tool calls, last: terminal")),
        Call(4.0, "editMessageText", {"chat_id": 77, "message_id": 900}, True,
             _card_message(900, f"{task}\ndone", other_chat)),
        Call(5.0, "editMessageText", {"chat_id": 42, "message_id": 900, "reply_markup": {"inline_keyboard": []}}, True,
             _card_message(900, f"{task}\ndone\nSubagent id: sa-0-1234abcd")),
        Call(6.0, "unpinChatMessage", {"chat_id": 42, "message_id": 900}, True, True),
    ]
    (card,) = rows.cards_seen(calls, "C1 alpha", 42)  # Lumi's "C1 started" is no card
    assert (card.task, card.states) == (task, ["waiting to start", "working", "done"])
    assert (len(card.pins), len(card.unpins), card.subagent_id, card.settled) == (1, 1, "sa-0-1234abcd", True)
    assert card.stop_buttons() == [("Stop", "ts:tok")] and card.state_at(3.5) == "working"
    assert rows.strays(calls, "C1 alpha", 42) == []
    bot_line = Update(7.0, {"update_id": 1, "message": {"message_id": 950, "chat": _CHAT,
                                                        "from": {"id": 1, "is_bot": True},
                                                        "pinned_message": {"message_id": 900}}})
    owners_pin = Update(8.0, {"update_id": 2, "message": {"message_id": 951, "chat": _CHAT,
                                                          "from": {"id": 42, "is_bot": False},
                                                          "pinned_message": {"message_id": 900}}})
    assert [u.body["message_id"] for u in rows.pin_lines([bot_line, owners_pin], 900, 42)] == [950]


def test_a_card_is_judged_by_how_hermes_reported_its_subagent_ended() -> None:
    # Not by what the row asked the subagent to do: a failed subagent shown failed passes, one shown done fails.
    goal = "Run `sleep 75` in the terminal. Then run `sleep 75` in the terminal. Then reply `C10 long done`."
    batch = ("[ASYNC DELEGATION BATCH COMPLETE — d-1]\n...\n\n--- ✗ TASK 1/2: " + goal
             + "  (status=interrupted, 12.0s) ---\n\n--- ✓ TASK 2/2: other  (status=completed) ---")
    single = f"[ASYNC DELEGATION COMPLETE — d-2]\nOriginal goal: {goal}\nRole: leaf\nStatus: failed   API calls: 3"
    inline = json.dumps({"results": [{"task_index": 0, "status": "completed", "summary": "ok"}]})
    assert rows.delegation_outcome(["unrelated", batch], goal) == "stopped"
    assert rows.delegation_outcome([single], goal) == "failed"
    assert rows.delegation_outcome([inline], goal) == "done"
    assert rows.delegation_outcome(["interrupted, but about something else"], goal) is None


def test_a_row_restarts_the_gateway_with_its_settings_and_the_next_start_restores_the_homes(tmp_path: Path,
                                                                                              monkeypatch) -> None:
    # Rows C4 and C8. Bug: the inline delegation or the Russian language left on for every later row.
    from ruamel.yaml import YAML

    from acceptance import home

    monkeypatch.setattr(home, "HOME", tmp_path / "hermes")
    home.prepare(42, provider="anthropic", model="m", api="http://127.0.0.1:1", playbook="# p")
    home.write_config({"delegation": {"gateway_mode": "inline"}, "display": {"language": "ru"}})
    changed = YAML().load((tmp_path / "hermes" / "config.yaml").read_text())
    assert changed["delegation"] == {"gateway_mode": "inline"}
    assert changed["display"] == {"suppress_warning_notifications": True, "language": "ru"}  # merged, not replaced
    home.write_config()
    restored = YAML().load((tmp_path / "hermes" / "config.yaml").read_text())
    assert "delegation" not in restored and restored["display"] == {"suppress_warning_notifications": True}
