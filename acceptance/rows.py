"""The acceptance rows: the 17 rows of the PRD (lumi-telegram@16ccae4, docs/prd/1-...md) and the owner's
additions (polls, reactions, stickers, edits and pins, quotes and effects), as live runs on vtadevbot.

The owner sends each row's code (``r2``) to the bot from the iOS app. The agent carries out that code's steps
from its playbook (``playbook()``, the acceptance home's SOUL.md). The run then checks the record of what the
bot sent and what Telegram made of it (``recorder``) and the agent's log, prints that record, and asks the
owner whether iOS shows the same. What only the owner's eyes can tell (how it looks, a screen recording, a
tap inside a widget, the Stop button) is asked at that moment. Both go into the report.
"""

import asyncio
import json
import os
import re
import secrets
import sqlite3
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Union

from hermes_telegram.messages import EFFECTS
from hermes_telegram.widgets import check_widget

from . import samples as S
from .evidence import (agent_log, deleted, frames, incoming, messages, of_type, shown, table_cells, timeline,
                       uploads)
from .home import HOME, STATE, Gateway
from .recorder import Call, Recorder, Update

Steps = Union[str, Callable[[dict[str, Path]], str]]


@dataclass
class Result:
    row: str
    title: str
    checks: list[tuple[str, bool, str]] = field(default_factory=list)
    observed: list[tuple[str, bool]] = field(default_factory=list)
    findings: list[str] = field(default_factory=list)  # what a row found out, neither a pass nor a fail
    error: str = ""

    @property
    def passed(self) -> bool:
        return not self.error and all(ok for _, ok, _ in self.checks) and all(ok for _, ok in self.observed)


def _norm(text: Any) -> str:
    return " ".join(str(text or "").lower().split())


@dataclass
class Run:
    rec: Recorder
    owner_id: int
    files: dict[str, Path]
    gateway: Gateway
    ask: Callable[[str], Awaitable[bool]]
    pause: Callable[[str], Awaitable[None]]
    say: Callable[[str], None] = print
    result: Result = None  # type: ignore[assignment]
    sha: dict[str, str] = field(default_factory=dict)

    def check(self, what: str, ok: Any, detail: Any = "") -> bool:
        self.result.checks.append((what, bool(ok), str(detail)[:300]))
        return bool(ok)

    def note(self, finding: str) -> None:
        """A finding for the report: what the run learned, not a verdict."""
        self.result.findings.append(finding)

    async def observe(self, question: str) -> bool:
        ok = await self.ask(question)
        self.result.observed.append((question, ok))
        return ok

    def _owners(self, update: Update) -> bool:
        # A Stop (MessageGenerationStopped) names only the chat; in the private chat its id is the owner's.
        body = update.body
        return (body.get("from") or body.get("user") or body.get("chat") or {}).get("id") == self.owner_id

    async def expect(self, kind: str, instruction: str, since: float, match: Callable[[Update], bool] = lambda u: True,
                     timeout: float = 600.0) -> Update:
        """Tell the owner what to do on iOS; the update it makes Telegram deliver."""
        self.say(f"\n>>> On iOS: {instruction}")
        return await self.rec.wait_for(
            lambda: next((u for u in self.rec.delivered(since, kind) if self._owners(u) and match(u)), None),
            timeout=timeout, what=instruction)

    async def send(self, code: str, note: str = "") -> Update:
        """The owner sends ``code`` to the bot; the message as it reached the bot (``.at`` starts the row)."""
        return await self.expect("message", f"send the bot:  {code}" + (f"\n    {note}" if note else ""),
                                 time.time(), lambda u: _norm(u.body.get("text")) == _norm(code))

    async def reply(self, since: float, marker: str, *, timeout: float = 300.0,
                    quiet: float = 6.0) -> list[tuple[Call, dict[str, Any]]]:
        """The bot's messages since ``since`` once one shows ``marker``, then ``quiet`` s with no new call."""
        await self.rec.wait_for(lambda: any(marker in shown(m) for _, m in messages(self.rec.sent(since))),
                                timeout=timeout, what=f"the bot's message with {marker!r}")
        await self.settle(since, quiet)
        return messages(self.rec.sent(since))

    async def settle(self, since: float, quiet: float, cap: float = 90.0) -> None:
        deadline = time.monotonic() + cap
        while quiet and time.monotonic() < deadline:
            count = len(self.rec.sent(since))
            await asyncio.sleep(quiet)
            if len(self.rec.sent(since)) == count:
                return

    async def compare(self, since: float, question: str) -> bool:
        """Print what the record holds since ``since``; ask the owner whether iOS shows the same."""
        self.say("\n--- What the bot sent and what Telegram made of it:")
        for line in timeline(self.rec.sent(since), self.rec.delivered(since)):
            self.say("  " + line)
        return await self.observe(question + " Does iOS show what the record above says?")

    def named(self, sha: str) -> str:
        return next((name for name, value in self.sha.items() if value == sha), "?")


ROWS: dict[str, tuple[str, Callable[[Run], Awaitable[None]]]] = {}
PLAYBOOK: dict[str, Steps] = {}


def row(key: str, title: str, **codes: Steps) -> Callable[[Callable[[Run], Awaitable[None]]], Callable[[Run], Awaitable[None]]]:
    def register(fn: Callable[[Run], Awaitable[None]]) -> Callable[[Run], Awaitable[None]]:
        ROWS[key] = (title, fn)
        PLAYBOOK.update(codes)
        return fn
    return register


_HEAD = """# Acceptance agent

You are the agent in an acceptance run of a Telegram plugin, in the private chat with its owner. The owner
sends a row code from the list below, alone in a message or at the start of it (for example `r2`); codes are
case-insensitive. For a code, carry out its steps exactly as written, in order, with nothing added: no
greeting, no comment, no summary, no question. Text between the lines BEGIN and END is copied exactly,
without those two lines. Where a step names a tool, call that tool with those arguments. File paths are on
this computer. A step that says what to do when a message comes back applies to the next such message. For
anything else the owner writes, answer in one short sentence.
"""


def playbook(files: dict[str, Path]) -> str:
    """The agent's SOUL.md: every code and its steps."""
    parts = [_HEAD]
    for code, steps in PLAYBOOK.items():
        parts.append(f"## {code}\n\n{steps(files) if callable(steps) else steps}\n")
    return "\n".join(parts)


def _exact(text: str, done: str) -> str:
    return ("Reply with exactly the Markdown between the lines BEGIN and END, unchanged and complete, then a last "
            f"line `{done}`.\nBEGIN\n{text}\nEND")


def _files(names: list[str], done: str, *, as_files: bool = False) -> Steps:
    return lambda f: (f"Call the telegram_send tool once with files {json.dumps([str(f[n]) for n in names])}"
                      + (" and as_files true" if as_files else "") + f". Then reply `{done}`.")


# --- rows 1, 2, 16: answers ------------------------------------------------------------------------------------

FORMULA = r"\int_0^1 x^2\,dx = \frac{1}{3}"
SAMPLE = f"""# Heading one
## Heading two

Plain, **bold**, *italic*, <u>underline</u>, ~~strikethrough~~ and ***bold italic with <u>underline</u>***.

- first item
- second item with `inline code`
  - nested item

1. one
2. two

> A quote.

A [link](https://core.telegram.org/bots/api).

```python
print("block code")
```

$${FORMULA}$$"""
# Longer than one rich message: Telegram takes 500 blocks in one (list items and nested blocks count), and
# a part is about 20; six parts fit in one message.
LONG_PARTS = 30
LONG = "\n\n".join(f"## Part {n} of {LONG_PARTS}\n\n{SAMPLE}" for n in range(1, LONG_PARTS + 1))
_LITERAL = re.compile(r"\*\*|__|~~|^#{1,6} |^\s*\||<u>|\$\$", re.MULTILINE)
_ELEMENTS = ("headings, bold, italic, underline, strikethrough, nested emphasis, both lists, the quote, the link, "
             "inline and block code, the formula")


@row("1", "Every formatting element, short and longer than one message",
     r1=_exact(SAMPLE, "R1 short done"),
     r1l=(f"Reply with the Markdown of r1 (between its BEGIN and END) {LONG_PARTS} times, unchanged and complete each "
          f"time, each copy under its own line `## Part <n> of {LONG_PARTS}` with n from 1 to {LONG_PARTS}, a blank "
          "line between the copies, then a last line `R1 long done`."))
async def row_1(run: Run) -> None:
    for code, size in (("r1", "short"), ("r1l", "long")):
        asked = await run.send(code)
        sent = await run.reply(asked.at, f"R1 {size} done")
        text = "\n".join(shown(m) for _, m in sent)
        run.check(f"{size}: Telegram's parse leaves no literal markup", not _LITERAL.search(text),
                  _LITERAL.findall(text)[:5])
        maths = [str(n.get("expression", "")) for _, m in sent for n in of_type(m, "mathematical_expression")]
        run.check(f"{size}: a formula whose LaTeX source is the agent's, character for character",
                  maths and all(FORMULA in s for s in maths), maths[:2])
        if size == "long":
            order = [int(n) for n in re.findall(rf"Part (\d+) of {LONG_PARTS}", text)]
            run.check(f"long: several messages, all {LONG_PARTS} parts, in order",
                      len(sent) > 1 and order == list(range(1, LONG_PARTS + 1)), f"{len(sent)} messages, parts {order}")
        await run.compare(asked.at, f"Row 1, {size} answer: is every element formatted ({_ELEMENTS}), with no "
                                    "literal markup? Take the screenshots.")


TABLE_ROWS = [["Planet", "Moons", "Day (h)", "Ring"], ["Mercury", "0", "4222.6", "no"], ["Venus", "0", "2802.0", "no"],
              ["Earth", "1", "24.0", "no"], ["Mars", "2", "24.7", "no"], ["Jupiter", "95", "9.9", "yes"],
              ["Saturn", "146", "10.7", "yes"]]
TABLE = "\n".join(["| " + " | ".join(TABLE_ROWS[0]) + " |", "|---|---|---|---|"]
                  + ["| " + " | ".join(r) + " |" for r in TABLE_ROWS[1:]])


@row("2", "A table of 4 columns and 6 rows", r2=_exact(TABLE, "R2 done"))
async def row_2(run: Run) -> None:
    asked = await run.send("r2")
    sent = await run.reply(asked.at, "R2 done")
    tables = [t for _, m in sent for t in of_type(m, "table")]
    cells = table_cells(tables[0]) if tables else []
    run.check("one native table, cell by cell equal to the source", len(tables) == 1 and cells == TABLE_ROWS, cells)
    run.check("no literal | or dashes", not re.search(r"\||---", "\n".join(shown(m) for _, m in sent)))
    await run.compare(asked.at, "Row 2: does the table show 4 columns and 6 rows, each value in its cell? Screenshot.")


SENTENCE = "Hello from the acceptance run."


@row("16", "A short plain answer is one ordinary message",
     r16=f"Reply with exactly this sentence and nothing else: {SENTENCE}")
async def row_16(run: Run) -> None:
    asked = await run.send("r16")
    sent = await run.reply(asked.at, SENTENCE)
    run.check("one message", len(sent) == 1, len(sent))
    run.check("an ordinary text message (sendMessage, no rich content) reading the sentence",
              all(c.method == "sendMessage" and not m.get("rich_message") and m.get("text", "").strip() == SENTENCE
                  for c, m in sent), [(c.method, shown(m)) for c, m in sent])
    await run.compare(asked.at, "Row 16: is it one plain message, laid out as plain messages were before the plugin?")


# --- rows 3, 4, 5, 15: files ---------------------------------------------------------------------------------

_KIND_METHOD = {"document": "sendDocument", "photo": "sendPhoto", "video": "sendVideo", "audio": "sendAudio",
                "voice": "sendVoice"}


def _carrying(sent: list[tuple[Call, dict[str, Any]]], sha: str) -> list[tuple[Call, dict[str, Any]]]:
    return [(c, m) for c, m in sent if any(u["sha256"] == sha for u in uploads(c))]


async def _served(run: Run, message: dict[str, Any], kind: str) -> str:
    """The SHA-256 of the file as Telegram serves it to the chat."""
    return S.sha256(await run.rec.download(message[kind]["file_id"]))


@row("3", "One file of each kind arrives as that kind",
     r3=_files(["document", "photo", "video", "audio", "voice"], "R3 done"))
async def row_3(run: Run) -> None:
    asked = await run.send("r3")
    sent = await run.reply(asked.at, "R3 done", quiet=8)
    for kind, method in _KIND_METHOD.items():
        found = _carrying(sent, run.sha[kind])
        run.check(f"the {kind} is uploaded once ({method}) and Telegram stored it as a {kind}",
                  len(found) == 1 and found[0][0].method == method and kind in found[0][1],
                  [(c.method, sorted(m)) for c, m in found])
        if kind == "document" and len(found) == 1 and "document" in found[0][1]:
            message = found[0][1]
            run.check("the document keeps its file name", message["document"].get("file_name") == run.files[kind].name,
                      message["document"].get("file_name"))
            run.check("the document's bytes, as Telegram serves them, are the sample's",
                      await _served(run, message, "document") == run.sha[kind])
    await run.compare(asked.at, "Row 3: does the photo show, and do the video, audio and voice play in the chat?")


def _albums(run: Run, since: float) -> list[Call]:
    return [c for c in run.rec.sent(since, {"sendMediaGroup"}) if c.ok]


# code: (the marker the agent ends with, the photos, the albums Telegram should show)
_ALBUMS = {"r4a": ("R4a done", 3, [list(range(1, 4))]), "r4b": ("R4b done", 12, [list(range(1, 11)), [11, 12]])}


@row("4", "2 to 10 photos are one album; 12 are albums of 10 and 2, in order",
     **{code: _files([f"photo-{n:02d}" for n in range(1, count + 1)], done)
        for code, (done, count, _) in _ALBUMS.items()})
async def row_4(run: Run) -> None:
    for code, (done, count, expected) in _ALBUMS.items():
        asked = await run.send(code)
        await run.reply(asked.at, done, quiet=8)
        albums = _albums(run, asked.at)
        order = [[run.named(u["sha256"]) for u in uploads(c)] for c in albums]
        want = [[f"photo-{n:02d}" for n in group] for group in expected]
        run.check(f"{count} photos: albums of {', '.join(str(len(g)) for g in want)}, in order", order == want, order)
        run.check(f"{count} photos: Telegram made each album one group of photos, in order",
                  all(isinstance(c.result, list) and all("photo" in m for m in c.result)
                      and len({m.get("media_group_id") for m in c.result}) == 1 for c in albums))
        colours = ", ".join(S.COLOUR_NAMES[n - 1] for group in expected for n in group)
        await run.compare(asked.at, f"Row 4, {count} photos: are they albums as above, in this order of colours: "
                                    f"{colours}?")


@row("5", "A photo, video, audio and voice \"as a file\" arrive as documents, unchanged",
     r5=_files(["photo", "video", "audio", "voice"], "R5 done", as_files=True))
async def row_5(run: Run) -> None:
    asked = await run.send("r5")
    sent = await run.reply(asked.at, "R5 done", quiet=8)
    for kind in ("photo", "video", "audio", "voice"):
        found = _carrying(sent, run.sha[kind])
        message = found[0][1] if len(found) == 1 else {}
        ok = (len(found) == 1 and found[0][0].method == "sendDocument" and "document" in message
              and not any(k in message for k in ("photo", "video", "audio", "voice"))
              and message["document"].get("file_name") == run.files[kind].name)
        run.check(f"the {kind}: one document with its file name, not a {kind}", ok,
                  [(c.method, sorted(m)) for c, m in found])
        if ok:
            run.check(f"the {kind}: its bytes, as Telegram serves them, are the sample's",
                      await _served(run, message, "document") == run.sha[kind])
    await run.compare(asked.at, "Row 5: are the four shown as downloadable files, not as a photo or a player?")


@row("15", "A file that cannot be delivered is named with the reason", r15=_files(["big", "empty"], "R15 done"))
async def row_15(run: Run) -> None:
    asked = await run.send("r15")
    sent = await run.reply(asked.at, "R15 done", quiet=8)
    text = "\n".join(shown(m) for _, m in sent)
    big, empty = run.files["big"].name, run.files["empty"].name
    run.check("the file over 50 MB is named, with the limit", big in text and "50" in text, text[:300])
    run.check("the empty file is named, with a reason", empty in text, text[:300])
    # The plugin refuses the file over the Bot API's limit before uploading it; the empty one is Telegram's to
    # refuse, and its reason is what the message names.
    run.check("the file over 50 MB was not uploaded", not any(u["upload"] == big for c in run.rec.sent(asked.at)
                                                             for u in uploads(c)))
    await run.compare(asked.at, "Row 15: does a message name each file and say why it did not arrive?")


# --- rows 6, 7, 8, 9, 10: the preview ---------------------------------------------------------------------------

def line(frame_text: str) -> str:
    """The status line of a frame: its ``<tg-thinking>`` text, or a plain draft's first line."""
    found = re.search(r"<tg-thinking>(.*?)</tg-thinking>", frame_text, re.DOTALL)
    return found.group(1) if found else frame_text.split("\n", 1)[0]


# The elapsed time a line ends with (hermes_telegram/status.py ``elapsed``): 12 с, 1 мин, 1 мин 5 с, 2 ч, 2 ч 3 мин.
_ELAPSED = re.compile(r" · (?:(\d+) ч(?: (\d+) мин)?|(\d+) мин(?: (\d+) с)?|(\d+) с)$")


def _seconds(text: str) -> Optional[int]:
    found = _ELAPSED.search(text)
    if not found:
        return None
    hours, hour_minutes, minutes, minute_seconds, seconds = found.groups()
    if hours:
        return int(hours) * 3600 + int(hour_minutes or 0) * 60
    if minutes:
        return int(minutes) * 60 + int(minute_seconds or 0)
    return int(seconds)


def state(text: str) -> str:
    """A status line without the elapsed time it may end with."""
    return _ELAPSED.sub("", text)


def _ticking(timed: list[tuple[float, int]]) -> bool:
    """At least two frames of one held state whose elapsed time grows with the clock (within 3 s)."""
    return any(b_secs > a_secs and abs((b_secs - a_secs) - (b_at - a_at)) <= 3
               for (a_at, a_secs), (b_at, b_secs) in zip(timed, timed[1:]))


async def _after_final(run: Run, since: float, marker: str) -> tuple[list[tuple[Call, dict[str, Any]]], float]:
    """The bot's messages once the one with ``marker`` arrived and a refresh cycle (12 s) passed without a call,
    and when that final was done."""
    sent = await run.reply(since, marker, quiet=12)
    final = next((c for c, m in sent if marker in shown(m)), None)
    return sent, final.done if final else time.time()


@row("6", "The preview's line follows the work by itself, with the agent's headline", r6=(
    # 25 s: the time shows from 10 s and moves with each 10 s refresh, so two timed frames need more than 20 s.
    "1. Run `sleep 25` in the terminal.\n2. Call telegram_status with text \"Читаю образцы\".\n"
    "3. Run `sleep 14` in the terminal.\n4. Reply `R6 done`."))
async def row_6(run: Run) -> None:
    # docs/design-status.md amends row 6: S1, S3 and S8 here, row 8 with them.
    await run.pause("Row 6: start a screen recording of the chat on iOS, then press Enter.")
    asked = await run.send("r6")
    sent, final_done = await _after_final(run, asked.at, "R6 done")
    shown_frames = frames(run.rec.sent(asked.at))
    lines = [line(f.text) for f in shown_frames]
    states = [state(t) for t in lines]
    run.check("the preview opens with Думаю...", states[:1] == ["Думаю..."], lines[:3])
    running = next((i for i, t in enumerate(states) if t == "Выполняю"), None)
    run.check("S1: the line names the running terminal by itself, before the agent sets any status",
              running is not None and all(t == "Думаю..." for t in states[:running]), lines[:8])
    timed = [(f.at, _seconds(t)) for f, t, st in zip(shown_frames, lines, states) if st == "Выполняю" and _seconds(t)]
    run.check("S3: from 10 s on, the line shows how long the terminal has run, and the time grows with the clock",
              any(secs >= 10 for _, secs in timed) and _ticking(timed), [secs for _, secs in timed])
    headed = next((i for i, t in enumerate(states) if t == "Читаю образцы<br>Выполняю"), None)
    run.check("S8: the agent's status is a headline beside the live state, during the second terminal run",
              headed is not None and running is not None and headed > running, lines[-4:])
    run.check("S8: the headline stays until the turn ends", headed is not None
              and all(t.startswith("Читаю образцы<br>") for t in states[headed:]), states[headed or 0:][-4:])
    run.check("S1: no frame shows the command", not any("sleep" in f.text for f in shown_frames))
    run.check("every frame has the Stop button", shown_frames and all(f.can_stop for f in shown_frames),
              sum(not f.can_stop for f in shown_frames))
    run.check("row 8: one answer message and nothing else from the bot",
              len(sent) == 1 and "R6 done" in shown(sent[0][1]), [shown(m) for _, m in sent])
    late = [f for f in shown_frames if f.at > final_done]
    run.check("row 8: no frame after the final answer, a refresh cycle later", not late, len(late))
    await run.compare(asked.at, "Rows 6 and 8: does the recording show Думаю..., then Выполняю with a time from 10 s "
                                "on, then «Читаю образцы» above «Выполняю», and after the answer no preview left? Stop the "
                                "recording and keep it.")


@row("7", "The preview shows the answer growing until the final replaces it", r7=(
    "Write the numbers from one to three hundred in English words, one per line, starting with `one`, then a "
    "last line `R7 done`."))
async def row_7(run: Run) -> None:
    await run.pause("Row 7: start a screen recording of the chat on iOS, then press Enter.")
    asked = await run.send("r7")
    sent = await run.reply(asked.at, "R7 done", timeout=420)
    partial = [f for f in frames(run.rec.sent(asked.at)) if "one" in f.text.split()]
    growing = any(len(b.text) > len(a.text) for a, b in zip(partial, partial[1:]))
    run.check("the preview held the beginning of the answer at least twice, longer the second time",
              len(partial) >= 2 and growing, [len(f.text) for f in partial][:10])
    run.check("the final answer arrived", bool(sent))
    await run.compare(asked.at, "Row 7: does the recording show the text growing in the preview before the final "
                                "answer?")


@row("9", "Stop stops the work within 5 seconds", r9=lambda f: (
    "1. Run `sleep 20` in the terminal.\n"
    f"2. Call telegram_send with files {json.dumps([str(f['stop'])])}.\n"
    "3. Run `sleep 15` in the terminal.\n4. Reply `R9 done`."))
async def row_9(run: Run) -> None:
    await run.pause("Row 9: start a screen recording of the chat on iOS, then press Enter.")
    asked = await run.send("r9")
    await run.rec.wait_for(lambda: any(f.can_stop for f in frames(run.rec.sent(asked.at))), timeout=60,
                           what="a preview with a Stop button")
    await asyncio.sleep(5)
    stop = await run.expect("stopped_message_generation", "tap Stop on the preview now.", asked.at, timeout=120)
    tapped = stop.at
    run.say("    Stop reached the bot; watching the chat for 60 s.")
    await asyncio.sleep(60)
    calls = run.rec.sent(asked.at)
    after = [m for c, m in messages(calls) if c.at >= tapped]
    run.check("a persisted Stopped message", any("stopped" in shown(m).lower() for m in after),
              [shown(m) for m in after][:4])
    run.check("neither the file nor the answer arrives in the 60 s after",
              not any(u["upload"] == run.files["stop"].name for c in calls for u in uploads(c))
              and not any("R9 done" in shown(m) for _, m in messages(calls)))
    late = [f for f in frames(calls) if f.at > tapped + 5]
    run.check("the preview stops changing within 5 s of the tap", not late, len(late))
    steps = [m for m in agent_log(run.owner_id, asked.at) if m["role"] in ("assistant", "tool")]
    last = max((m["at"] for m in steps), default=asked.at)
    run.check("the agent's last step is within 5 s of the tap", last <= tapped + 5,
              f"last step {last - tapped:+.1f} s from the tap")
    await run.compare(asked.at, "Row 9: does the recording show the preview frozen within 5 s of the tap, then "
                                "Stopped and the partial result, and nothing else for a minute?")


@row("10", "A failed answer leaves one message saying so and no preview", r10="Reply `hello`.")
async def row_10(run: Run) -> None:
    run.say("    Restarting the gateway with a model key the provider refuses...")
    await asyncio.to_thread(run.gateway.start, broken=True)
    try:
        asked = await run.send("r10")
        await run.rec.wait_for(lambda: messages(run.rec.sent(asked.at)), timeout=180, what="the bot's answer")
        await run.settle(asked.at, 20)
        sent = messages(run.rec.sent(asked.at))
        run.check("one message from the bot", len(sent) == 1, [shown(m) for _, m in sent])
        final_done = sent[-1][0].done if sent else time.time()
        run.check("no frame after it", not [f for f in frames(run.rec.sent(asked.at)) if f.at > final_done + 3])
        await run.compare(asked.at, "Row 10: one message saying the answer failed, and no preview?")
    finally:
        run.say("    Restarting the gateway normally...")
        await asyncio.to_thread(run.gateway.start)


# --- the preview's live status and plan (docs/design-status.md, slice 2) -------------------------------------

# Hermes' heartbeat as gateway.progress.working_heartbeat renders it, in Russian and English (locales/*.yaml).
_HEARTBEAT = re.compile(r"^⏳ (?:Работаю|Working) — \d+ (?:мин|min)")


@row("S4", "Hermes' still-working message stays out while the preview shows the time",
     s4="Run `sleep 50` in the terminal. Then reply `S4 done`.")
async def row_s4(run: Run) -> None:
    run.say("    Restarting the gateway with Hermes' heartbeat every 15 s...")
    await asyncio.to_thread(run.gateway.start, notify_interval=15)
    try:
        asked = await run.send("s4")
        sent, _ = await _after_final(run, asked.at, "S4 done")
        beats = [shown(m) for _, m in sent if _HEARTBEAT.match(shown(m))]
        run.check("S4: no still-working message in the chat during the 50 s turn", not beats, beats)
        shown_frames = frames(run.rec.sent(asked.at))
        timed = [(f.at, _seconds(line(f.text))) for f in shown_frames
                 if state(line(f.text)) == "Выполняю" and _seconds(line(f.text))]
        run.check("S3: the line's time kept moving with the clock past 30 s",
                  any(secs >= 30 for _, secs in timed) and _ticking(timed), [secs for _, secs in timed][-5:])
        run.check("the answer arrived", any("S4 done" in shown(m) for _, m in sent))
        await run.compare(asked.at, "Row S4: while the preview showed the time, did no «⏳ Работаю» message appear?")
    finally:
        run.say("    Restarting the gateway normally...")
        await asyncio.to_thread(run.gateway.start)


S6_TARGET = STATE / "row-s6-target"  # made by the row, so the approved deletion touches nothing else
_PLAN_FIRST = [{"id": "1", "content": "Найти письмо", "status": "completed"},
               {"id": "2", "content": "Проверить адрес", "status": "in_progress"},
               {"id": "3", "content": "Показать точку", "status": "pending"},
               {"id": "4", "content": "Ответить владельцу", "status": "pending"}]
_PLAN_THEN = [{"id": "2", "content": "Проверить адрес", "status": "completed"},
              {"id": "3", "content": "Показать точку", "status": "in_progress"},
              {"id": "4", "content": "Ответить владельцу", "status": "cancelled"}]
_PLAN_TEXTS = [i["content"] for i in _PLAN_FIRST]
# The windows (owner decision 6), as a rich task list and, where the plugin sends a plain draft, with Hermes'
# markers (hermes_telegram/status.py ``plan_markdown``, ``plan_plain``).
_WINDOW_FIRST = ("- [x] Найти письмо\n- [ ] **Проверить адрес**\n- [ ] Показать точку",
                 "[x] Найти письмо\n[>] Проверить адрес\n[ ] Показать точку")
_WINDOW_THEN = ("- [x] Проверить адрес\n- [ ] **Показать точку**\n- [ ] ~~Ответить владельцу~~",
                "[x] Проверить адрес\n[>] Показать точку\n[~] Ответить владельцу")


def _items(text: str) -> int:
    return len(re.findall(r"^(?:- )?\[[ x>~]\] ", text, re.MULTILINE))


def _approval_card(calls: list[Call]) -> Optional[tuple[Call, dict[str, Any]]]:
    """The exec approval card and its allow-once button (hermes_telegram/harvested/adapter_prompts.py:138)."""
    for call, message in messages(calls):
        buttons = [b for row_ in (message.get("reply_markup") or {}).get("inline_keyboard") or () for b in row_]
        if any(str(b.get("callback_data", "")).startswith("ea:once:") for b in buttons):
            return call, message
    return None


@row("S6", "The line says the turn waits for an approval", s6=(
    f"1. Call todo_list with todos {json.dumps(_PLAN_FIRST[:2], ensure_ascii=False)}.\n"
    f"2. Run `rm -rf {S6_TARGET}` in the terminal.\n3. Run `sleep 12` in the terminal.\n"
    "4. Call todo_list with todos [].\n5. Reply `S6 done`."))
async def row_s6(run: Run) -> None:
    import shutil

    shutil.rmtree(S6_TARGET, ignore_errors=True)
    S6_TARGET.mkdir(parents=True)
    (S6_TARGET / "made-by-the-acceptance-kit").write_text("row S6\n")
    asked = await run.send("s6")
    try:
        card_call, card = await run.rec.wait_for(lambda: _approval_card(run.rec.sent(asked.at)), timeout=120,
                                                 what="the approval card with an allow-once button")
        waiting = await run.rec.wait_for(
            lambda: next((f for f in frames(run.rec.sent(card_call.at)) if state(line(f.text)) == "Жду подтверждения"),
                         None), timeout=30, what="the preview reading Жду подтверждения under the card")
        tap = await run.expect("callback_query", "look at the preview under the approval prompt, then tap the button "
                                                 "that allows the command once.", asked.at,
                               match=lambda u: str(u.body.get("data", "")).startswith("ea:once:")
                               and (u.body.get("message") or {}).get("message_id") == card["message_id"])
    except BaseException:
        # Hermes waits for the decision; the next row must not start in its turn.
        run.say("    Row S6 did not see what it waits for: settle the approval before the next row.")
        await run.expect("callback_query", "tap Deny on the approval prompt.", asked.at,
                         match=lambda u: str(u.body.get("data", "")).startswith("ea:deny:"), timeout=300)
        raise
    sent, _ = await _after_final(run, asked.at, "S6 done")
    after = [state(line(f.text)) for f in frames(run.rec.sent(tap.at + 2))]
    run.check("S6: the preview under the card read Жду подтверждения", waiting is not None)
    run.check("S13: that preview kept the plan", "Проверить адрес" in waiting.text)
    run.check("S6: after the tap the line moved on, and never said so again",
              after and "Жду подтверждения" not in after, after)
    run.check("the approved command ran", not S6_TARGET.exists())
    run.check("the work went on after the tap", any("S6 done" in shown(m) for _, m in sent))
    await run.compare(asked.at, "Row S6: did the preview under the approval prompt read «Жду подтверждения» until "
                                "you tapped?")


@row("S9", "The agent's plan shows as three items under the line", s9=(
    f"1. Call todo_list with todos {json.dumps(_PLAN_FIRST, ensure_ascii=False)}.\n"
    "2. Run `sleep 12` in the terminal.\n"
    f"3. Call todo_list with merge true and todos {json.dumps(_PLAN_THEN, ensure_ascii=False)}.\n"
    "4. Run `sleep 12` in the terminal.\n5. Reply `S9 done`."),
     s9b="1. Call todo_list with no arguments.\n2. Run `sleep 8` in the terminal.\n3. Call todo_list with todos [].\n"
         "4. Reply `S9b done`.")
async def row_s9(run: Run) -> None:
    await run.pause("Row S9: start a screen recording of the chat on iOS, then press Enter.")
    asked = await run.send("s9")
    sent, final_done = await _after_final(run, asked.at, "S9 done")
    shown_frames = frames(run.rec.sent(asked.at))
    plain = any(any(w in f.text for w in (_WINDOW_FIRST[1], _WINDOW_THEN[1])) for f in shown_frames)
    at_first = next((i for i, f in enumerate(shown_frames) if any(w in f.text for w in _WINDOW_FIRST)), None)
    at_then = next((i for i, f in enumerate(shown_frames) if any(w in f.text for w in _WINDOW_THEN)), None)
    run.check("S9: the first write shows the previous, the current and the next item", at_first is not None)
    run.check("S9: the second write moves the window, the dropped item struck through",
              at_then is not None and at_first is not None and at_then > at_first)
    run.check("S9: no frame shows more than three items", all(_items(f.text) <= 3 for f in shown_frames),
              max((_items(f.text) for f in shown_frames), default=0))
    run.check("S13: one answer, and no message carries the plan", len(sent) == 1
              and not any(t in shown(m) for _, m in sent for t in _PLAN_TEXTS), [shown(m) for _, m in sent])
    run.check("S13: no frame after the final answer, a refresh cycle later",
              not [f for f in shown_frames if f.at > final_done])
    if plain:
        run.note("S9: Telegram refused the rich draft here, so the plan went as plain text lines; iOS's drawing of "
                 "the rich task list was not observed")
    await run.compare(asked.at, "Row S9: does iOS draw the plan under the line as a task list: the done step checked, "
                                "the current one bold, the dropped one struck through, three items? Keep a "
                                "screenshot.")
    read = await run.send("s9b", "a new turn: the plan kept from s9 is read, not written")
    await _after_final(run, read.at, "S9b done")
    run.check("S9: reading a kept plan in a new turn shows no plan",
              not any(_items(f.text) for f in frames(run.rec.sent(read.at))))


@row("S13", "Stop with a plan on screen keeps the partial answer without the plan", s13=(
    f"1. Call todo_list with todos {json.dumps(_PLAN_FIRST[:2], ensure_ascii=False)}.\n"
    # One thousand: in the live run three hundred streamed in about 15 s, before the owner could tap Stop.
    "2. Write the numbers from one to one thousand in English words, one per line, starting with `one`, then a "
    "last line `S13 done`.\n3. Then call todo_list with todos []."))
async def row_s13(run: Run) -> None:
    asked = await run.send("s13")
    await run.rec.wait_for(lambda: any("Проверить адрес" in f.text and "one" in f.text.split()
                                       for f in frames(run.rec.sent(asked.at))),
                           timeout=120, what="a preview with the plan and the beginning of the answer")
    stop = await run.expect("stopped_message_generation", "tap Stop on the preview now, while the numbers grow.",
                            asked.at, timeout=120)
    if any("S13 done" in shown(m) for c, m in messages(run.rec.sent(asked.at)) if c.at < stop.at):
        raise RuntimeError("the answer finished before the tap: run row S13 again and tap Stop sooner")
    run.say("    Stop reached the bot; watching the chat for 60 s.")
    await asyncio.sleep(60)
    calls = run.rec.sent(asked.at)
    after = [(c, m) for c, m in messages(calls) if c.at >= stop.at]
    stopped = [m for _, m in after if "stopped" in shown(m).lower()]
    run.check("S13: a Stopped message that stays", stopped and not {m["message_id"] for m in stopped} & deleted(calls),
              [shown(m) for _, m in after][:4])
    partial = [shown(m) for _, m in after if "one" in shown(m).split() and "stopped" not in shown(m).lower()]
    run.check("S13: the partial answer is kept once", len(partial) == 1, [p[:40] for p in partial])
    run.check("S13: no message carries the plan",
              not any(t in shown(m) for _, m in messages(calls) for t in _PLAN_TEXTS))
    run.check("S13: the preview stops within 5 s of the tap", not [f for f in frames(calls) if f.at > stop.at + 5])
    run.check("S13: the stopped turn did not finish", not any("S13 done" in shown(m) for _, m in after))
    steps = [m for m in agent_log(run.owner_id, asked.at) if m["role"] in ("assistant", "tool")]
    last = max((m["at"] for m in steps), default=asked.at)
    run.check("S13: the agent's last step is within 5 s of the tap", last <= stop.at + 5,
              f"last step {last - stop.at:+.1f} s from the tap")
    await run.compare(asked.at, "Row S13: after Stop, did the preview and its plan go, leaving Stopped and the "
                                "partial answer without the plan?")


_PROBES = (("a line break", "<tg-thinking>Первая строка\nВторая строка</tg-thinking>"),
           ("a <br>", "<tg-thinking>Первая строка<br>Вторая строка</tg-thinking>"))


@row("S14", "Whether a line break inside the thinking block shows as one")
async def row_s14(run: Run) -> None:
    # An acceptance-only probe: the plugin never sends two lines there (docs/design-status.md, Frames). The kit
    # sends the drafts itself, as the bot, every 10 s while the owner looks, since a draft lives 30 s. Each answer
    # is a finding for the owner's choice of layout, not a pass or a fail.
    for what, markdown in _PROBES:
        params = {"chat_id": run.owner_id, "draft_id": secrets.randbits(31) or 1, "rich_message": {"markdown": markdown}}
        first = await run.rec.probe("sendRichMessageDraft", params)
        if not run.check(f"Telegram took the probe with {what}", first.ok, first.error):
            continue
        refused: list[str] = []

        async def refresh() -> None:
            while True:
                await asyncio.sleep(10)
                again = await run.rec.probe("sendRichMessageDraft", params)
                if not again.ok:
                    refused.append(again.error)
        keeper = asyncio.get_running_loop().create_task(refresh())
        try:
            seen = await run.ask(f"Row S14 ({what}): do you see a preview with «Первая строка» in the chat now?")
            two = seen and await run.ask("Does it show «Первая строка» and «Вторая строка» on two lines?")
        finally:
            keeper.cancel()
        outcome = "not visible to the owner" if not seen else "two lines" if two else "one line"
        if refused:
            outcome += f" (a refresh was refused: {refused[0][:80]})"
        run.note(f"S14 probe with {what}: {outcome}")


# --- row 11 and the owner's additions: actions -----------------------------------------------------------------

@row("11", "A choice reaches the agent once; a second tap says already answered", r11=(
    "Call telegram_send with text \"Pick a city\" and three buttons Paris, Rome and Oslo with values paris, rome and "
    "oslo. Then reply `R11 offered`. When a [button] message comes back, reply `You chose ` and the city."))
async def row_11(run: Run) -> None:
    asked = await run.send("r11")
    await run.reply(asked.at, "R11 offered", quiet=3)
    first = await run.expect("callback_query", "tap Rome under \"Pick a city\".", asked.at)
    await run.reply(asked.at, "You chose", quiet=5)
    second = await run.expect("callback_query", "now tap Paris under \"Pick a city\".", first.at + 0.001)
    await asyncio.sleep(20)
    calls = run.rec.sent(asked.at)
    chosen = [shown(m) for _, m in messages(calls) if "You chose" in shown(m)]
    run.check("one answer, naming the tapped choice", len(chosen) == 1 and "Rome" in chosen[0], chosen)
    answers = [c for c in calls if c.method == "answerCallbackQuery"
               and str(c.params.get("callback_query_id")) == str(second.body.get("id"))]
    run.check("the second tap is answered Already answered",
              any("Already answered" in str(c.params.get("text", "")) for c in answers), [c.params for c in answers])
    taps = incoming(run.owner_id, asked.at, "[button]")
    run.check("the agent's log shows exactly one incoming choice, the tapped one",
              len(taps) == 1 and '"Rome"' in taps[0], taps)
    await run.compare(asked.at, "Row 11: were the three buttons shown, and did the second tap show the notice?")


@row("X1", "A poll's answer reaches the agent", x1=(
    "Call telegram_poll with question \"Capital of Italy?\" and options Paris and Rome. Then reply `X1 asked`. "
    "When a [poll] message comes back, reply `You voted ` and the option."))
async def row_x1(run: Run) -> None:
    asked = await run.send("x1")
    await run.reply(asked.at, "X1 asked", quiet=3)
    await run.expect("poll_answer", "vote Rome in the poll.", asked.at)
    sent = await run.reply(asked.at, "You voted", quiet=3)
    run.check("the agent names the option voted", any("Rome" in shown(m) for _, m in sent if "You voted" in shown(m)))
    run.check("the agent's log shows the vote", any('"Rome"' in t for t in incoming(run.owner_id, asked.at, "[poll]")))
    await run.compare(asked.at, "X1: was the poll shown with both options, and the answer after your vote?")


def _reactions_on(calls: list[Call], message_id: int) -> list[list[str]]:
    return [[str(r.get("emoji")) for r in c.params.get("reaction") or () if isinstance(r, dict)]
            for c in calls if c.ok and c.method == "setMessageReaction"
            and str(c.params.get("message_id")) == str(message_id)]


@row("X2", "Reactions both ways", x2="Call telegram_react with emoji 👍 on my message. Then reply `X2 reacted`.")
async def row_x2(run: Run) -> None:
    asked = await run.send("x2")
    await run.reply(asked.at, "X2 reacted", quiet=3)
    await run.expect("message_reaction", "react 🔥 to the bot's \"X2 reacted\" message.", asked.at,
                     lambda u: any(r.get("emoji") == "🔥" for r in u.body.get("new_reaction") or ()))
    await asyncio.sleep(20)
    set_on_mine = _reactions_on(run.rec.sent(asked.at), asked.body["message_id"])
    run.check("the bot's 👍 is on the owner's message and still the last reaction it set there",
              set_on_mine and "👍" in set_on_mine[-1], set_on_mine)
    run.check("the owner's 🔥 on the bot's answer reaches the agent",
              any("🔥" in t for t in incoming(run.owner_id, asked.at, "[reaction]")))
    await run.compare(asked.at, "X2: is 👍 on your x2 message, and did your 🔥 stay on the bot's message?")


@row("X3", "The agent finds the sticker the owner sent and sends it back", x3=(
    "Call telegram_sticker with op find and query set to the emoji of the sticker I sent you last, then "
    "telegram_sticker with op send and the first candidate's sticker_id. Then reply `X3 sent`."))
async def row_x3(run: Run) -> None:
    since = time.time()
    mine = await run.expect("message", "send the bot any sticker.", since, lambda u: bool(u.body.get("sticker")))
    run.say("    Waiting 20 s while Hermes describes it once...")
    await asyncio.sleep(20)
    asked = await run.send("x3")
    sent = await run.reply(asked.at, "X3 sent", quiet=3)
    unique = mine.body["sticker"].get("file_unique_id")
    run.check("the sticker sent back is the owner's", any((m.get("sticker") or {}).get("file_unique_id") == unique
                                                         for _, m in sent),
              [(m.get("sticker") or {}).get("file_unique_id") for _, m in sent])
    await run.compare(since, "X3: did the same sticker come back?")


@row("X4", "The agent edits, pins and deletes its own messages", x4=(
    "1. Call telegram_send with text \"X4 draft\".\n2. Call telegram_send with text \"X4 to delete\".\n"
    "3. Call telegram_message with op edit on the first message's id and text \"X4 final\".\n"
    "4. Call telegram_message with op pin on the first message's id.\n"
    "5. Call telegram_message with op delete on the second message's id.\n6. Reply `X4 done`."))
async def row_x4(run: Run) -> None:
    asked = await run.send("x4")
    sent = await run.reply(asked.at, "X4 done", quiet=5)
    calls = run.rec.sent(asked.at)
    first = next((m["message_id"] for _, m in sent if shown(m) == "X4 draft"), None)
    second = next((m["message_id"] for _, m in sent if shown(m) == "X4 to delete"), None)
    edits = [c for c in calls if c.ok and c.method.startswith("edit") and str(c.params.get("message_id")) == str(first)]
    run.check("the first message now reads X4 final (Telegram's edited message)",
              first is not None and edits and shown(edits[-1].result if isinstance(edits[-1].result, dict) else {})
              == "X4 final", [c.result for c in edits])
    run.check("it is pinned", any(c.ok and c.method == "pinChatMessage" and str(c.params.get("message_id")) == str(first)
                                  for c in calls))
    run.check("the second is deleted", second is not None and second in deleted(calls))
    await run.compare(asked.at, "X4: is X4 final pinned at the top, and X4 to delete gone?")


@row("X5", "A reply quoting the owner's words, with an effect", x5=(
    "My message starts with x5 and goes on. Call telegram_send with text \"Noted\", quote \"the plan\" and "
    "effect 🎉. Then reply `X5 done`."))
async def row_x5(run: Run) -> None:
    asked = await run.send("x5 the plan is ready")
    sent = await run.reply(asked.at, "X5 done", quiet=3)
    noted = next(((c, m) for c, m in sent if shown(m).strip() == "Noted"), None)
    reply = (noted[0].params.get("reply_parameters") or {}) if noted else {}
    run.check("it replies to the owner's message quoting \"the plan\"",
              noted is not None and str(reply.get("message_id")) == str(asked.body["message_id"])
              and reply.get("quote") == "the plan" and (noted[1].get("quote") or {}).get("text") == "the plan",
              (reply, noted[1].get("quote") if noted else None))
    run.check("Telegram applied the 🎉 effect (the id the plugin ships is real)",
              noted is not None and str(noted[1].get("effect_id")) == EFFECTS["🎉"],
              noted[1].get("effect_id") if noted else None)
    await run.compare(asked.at, "X5: does Noted quote \"the plan\" from your message, and did the 🎉 effect play?")


# --- rows 12, 13, 14: widgets ----------------------------------------------------------------------------------

WIDGETS = {
    "diagram": "a diagram of the request flow Telegram -> Hermes -> model -> tools -> answer, drawn with inline SVG",
    "chart": "a bar chart of the moons of Jupiter (95), Saturn (146), Uranus (28) and Neptune (16), in inline SVG, "
             "where tapping a bar shows its value",
    "explanation": "a step-by-step visual explanation of binary search on a sorted list of 8 numbers, with Next and "
                   "Back buttons that change the step inside the widget",
    "prototype": "a UI prototype of a two-screen settings app (a list screen and a detail screen), switching screens "
                 "inside the widget",
}


@row("12", "A diagram, a chart, an explanation and a prototype, each a widget that draws with no network",
     r12="\n".join(f"{n}. Call telegram_widget with {what}, with caption \"R12 {kind}\"."
                   for n, (kind, what) in enumerate(WIDGETS.items(), start=1)) + "\n5. Reply `R12 done`.")
async def row_12(run: Run) -> None:
    asked = await run.send("r12")
    await run.reply(asked.at, "R12 done", timeout=600, quiet=5)
    widgets = [c for c in run.rec.sent(asked.at, {"sendWidget"})]
    for kind in WIDGETS:
        mine = [c for c in widgets if c.params.get("caption") == f"R12 {kind}"]
        run.check(f"{kind}: a widget Telegram accepted", len(mine) == 1 and mine[0].ok,
                  [(c.ok, c.error) for c in mine])
        if mine:
            verdict = check_widget(str(mine[0].params.get("html", "")))
            run.check(f"{kind}: its HTML calls no network API and loads nothing from outside", verdict is None, verdict)
    await run.compare(asked.at, "Row 12: does each of the four widgets draw fully in the chat? Screenshot each.")


@row("13", "Interaction inside a widget changes it and reaches nobody")
async def row_13(run: Run) -> None:
    start = time.time()
    await run.pause("Row 13: on iOS, record the screen while you tap Next in the explanation, tap a bar of the chart "
                    "and switch the prototype's screen; then press Enter.")
    reached = [u.kind for u in run.rec.delivered(start) if u.kind in ("widget_query", "callback_query", "message")]
    run.check("Telegram delivered nothing to the bot", not reached, reached)
    run.check("the agent's log shows nothing new from the chat", not incoming(run.owner_id, start),
              incoming(run.owner_id, start))
    await run.observe("Row 13: did each widget change on each interaction?")


@row("14", "A widget action that needs the agent reaches it with its widget", r14=(
    "Call telegram_widget with a small card showing \"Step 2: compare\" and a button \"Ask Lumi\" whose click calls "
    "TelegramWidget.request(\"explain step 2\"), caption \"R14\". Then reply `R14 sent`. When a [widget] message "
    "comes back, reply naming its data and its widget id."))
async def row_14(run: Run) -> None:
    asked = await run.send("r14")
    await run.reply(asked.at, "R14 sent", quiet=3)
    widget = next((m for c, m in messages(run.rec.sent(asked.at, {"sendWidget"}))), None)
    query = await run.expect("widget_query", "tap Ask Lumi in the R14 widget.", asked.at)
    answer = await run.reply(query.at, "explain step 2", timeout=180, quiet=5)
    answered = [c for c in run.rec.sent(query.at, {"answerWidgetQuery"})
                if str(c.params.get("widget_query_id")) == str(query.body.get("id"))]
    run.check("the widget's request is answered within 15 s", answered and answered[0].ok
              and answered[0].at - query.at <= 15, [(c.ok, round(c.at - query.at, 1)) for c in answered])
    widget_id = str((widget or {}).get("message_id"))
    actions = incoming(run.owner_id, query.at, "[widget]")
    run.check("the agent's log shows one incoming action with that data and that widget",
              widget is not None and len(actions) == 1 and "explain step 2" in actions[0] and widget_id in actions[0],
              actions)
    run.check("the answer names both", widget is not None and any(
        "explain step 2" in shown(m) and widget_id in shown(m) for _, m in answer))
    await run.compare(asked.at, "Row 14: did the widget's tap bring an answer naming the request and the widget?")


# --- row 17: cron reports and approvals during a preview --------------------------------------------------------

@row("17", "A cron report and an approval during a previewed turn",
     r17a=("Create a one-time cron job that runs 2 minutes from now and delivers exactly the text `R17 cron report` "
           "to this chat. Then reply `R17 scheduled`."),
     # Hermes' cron ticks every 3 minutes, so the report comes 2 to 5 minutes after r17a: r17b starts at once and
     # its preview runs for 5 minutes.
     r17b=("1. Run `rm -rf /tmp/hermes-acceptance-row-17` in the terminal.\n2. Run `sleep 150` in the terminal.\n"
           "3. Run `sleep 150` in the terminal.\n4. Reply `R17 done`."))
async def row_17(run: Run) -> None:
    scheduled = await run.send("r17a")
    await run.reply(scheduled.at, "R17 scheduled", quiet=2)
    work = await run.send("r17b", "right away: the report is due while its preview runs")
    await run.rec.wait_for(lambda: next((m for _, m in messages(run.rec.sent(work.at)) if m.get("reply_markup")),
                                        None), timeout=120, what="the approval prompt")
    approval = next(m for _, m in messages(run.rec.sent(work.at)) if m.get("reply_markup"))
    await run.expect("callback_query", "on the approval prompt, tap the button that allows the command once.",
                     work.at)
    sent = await run.reply(work.at, "R17 done", timeout=480, quiet=5)
    calls = run.rec.sent(scheduled.at)
    report = next((c for c, m in messages(calls) if "R17 cron report" in shown(m)), None)
    run.check("the cron report arrived in the chat", report is not None)
    turn = frames(run.rec.sent(work.at))
    run.check("it arrived while the turn's preview ran", report is not None and turn
              and turn[0].at <= report.at <= turn[-1].at + 3,
              f"report {report.at - work.at:+.0f} s, frames {turn[0].at - work.at:+.0f}..{turn[-1].at - work.at:+.0f} s"
              if report and turn else "")
    run.check("the approval prompt is still there", approval["message_id"] not in deleted(calls))
    run.check("the work went on after one tap", any("R17 done" in shown(m) for _, m in sent))
    await run.compare(scheduled.at, "Row 17: did the report arrive while the preview ran, and does the approval "
                                    "prompt stay visible with its choice resolved?")


# --- the Business inbox (docs/business-inbox.md, slice 3) ----------------------------------------------------
#
# The owner connects vtadevbot to their own account (Settings > Business > Chatbots) and gives it one chat only:
# the chat with a second account the owner holds. The run sends nothing to the bot here; it watches what Telegram
# delivers, every call the bot makes (typing included), what reached the agent, and what `hermes telegram inbox`
# (slice 2's contract) reads back from the acceptance home. The report gets outcomes, kinds and counts, never a
# record's text, a name or a link with ids: those stay on the terminal and in the private record.

_BUSINESS: dict[str, Any] = {}  # what B1 learned, for the rows after it
QUIET = 20.0  # seconds without a new call before a row's "nothing happened" is final
_INBOX_ENV = ("HERMES_TELEGRAM_INBOX_RETENTION_HOURS", "HERMES_TELEGRAM_INBOX_MAX_PER_CHAT")


async def inbox(*args: str) -> dict[str, Any]:
    """``hermes telegram inbox ...`` in the acceptance home, as a reader would run it; in a thread, so the
    recording proxy on this event loop keeps passing the gateway's calls meanwhile."""
    return await asyncio.to_thread(_inbox, *args)


def _inbox(*args: str) -> dict[str, Any]:
    # The gateway's own limit overrides, if any, so the reader purges by the same limits as the writer.
    env = {k: v for k, v in os.environ.items() if not k.startswith(("HERMES_", "TELEGRAM_")) or k in _INBOX_ENV}
    env["HERMES_HOME"] = str(HOME)
    done = subprocess.run([sys.executable, "-m", "hermes_cli.main", "telegram", "inbox", *args], env=env,
                          cwd=str(HOME), capture_output=True, text=True, timeout=120)
    return json.loads(done.stdout or "{}")


def into_business(calls: list[Call], contact: int) -> list[str]:
    """The methods the bot called on the Business path: in the chat with ``contact``, or naming a connection.
    Only ``getBusinessConnection`` is allowed (B7). Give it the raw record: typing counts too."""
    return [c.method for c in calls if c.method != "getBusinessConnection"
            and (c.params.get("business_connection_id") or str(c.params.get("chat_id")) == str(contact))]


async def agent_saw(text: str, since: float) -> Optional[bool]:
    """Whether any session of the acceptance home recorded ``text`` since ``since``; None when there is no agent
    log to look in. Read in a thread, off the proxy's loop."""
    return await asyncio.to_thread(_agent_saw, text, since)


def _agent_saw(text: str, since: float) -> Optional[bool]:
    db = HOME / "state.db"
    if not db.exists():
        return None
    with sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5.0) as conn:
        return conn.execute("SELECT 1 FROM messages WHERE timestamp >= ? AND instr(content, ?) > 0 LIMIT 1",
                            (since, text)).fetchone() is not None


def _calls(run: Run, since: float) -> list[Call]:
    """Every call since ``since`` as the proxy recorded it, ``sendChatAction`` included."""
    return [c for c in run.rec.calls if c.at >= since]


async def _until(found: Callable[[], Awaitable[Any]], timeout: float = 30.0) -> Any:
    deadline = time.monotonic() + timeout
    while True:
        value = await found()
        if value or time.monotonic() > deadline:
            return value
        await asyncio.sleep(1.0)


async def _delivered(run: Run, kind: str, instruction: str, since: float, match: Callable[[Update], bool],
                     timeout: float = 600.0) -> Update:
    """Tell the owner what to do; the business update Telegram delivers for it (from either account)."""
    run.say(f"\n>>> On iOS: {instruction}")
    return await run.rec.wait_for(lambda: next((u for u in run.rec.delivered(since, kind) if match(u)), None),
                                  timeout=timeout, what=instruction)


def _from(update: Update) -> Optional[int]:
    return (update.body.get("from") or {}).get("id")


def _in_chat(update: Update) -> bool:
    """An update of B1's connection, in the chat with the second account."""
    body = update.body
    return (body.get("business_connection_id") == _BUSINESS.get("connection")
            and (body.get("chat") or {}).get("id") == _BUSINESS.get("contact"))


async def _find(text: str) -> Optional[tuple[str, dict[str, Any]]]:
    """The chat ref and the record holding ``text`` in one of its versions, through the contract's own refs; None
    while the inbox holds no such record."""
    for chat in (await inbox("chats")).get("chats") or ():
        for record in (await inbox("window", "--chat", chat["chat"], "--limit", "1000")).get("records") or ():
            if any(v.get("text") == text for v in record.get("versions") or ()):
                return chat["chat"], record
    return None


async def _record(chat: str, ref: str) -> Optional[dict[str, Any]]:
    records = (await inbox("window", "--chat", chat, "--limit", "1000")).get("records") or ()
    return next((r for r in records if r.get("ref") == ref), None)


def _shape(record: Optional[dict[str, Any]]) -> str:
    """A record for the report: its kinds and counts, never its text or names."""
    if not record:
        return "no record"
    return (f"author={record.get('author')}, versions={len(record.get('versions') or ())}, "
            f"deleted={record.get('deleted') is not None}")


async def _nothing_happened(run: Run, since: float, contact: int, texts: list[str]) -> None:
    """Once the bot has made no call for ``QUIET`` s: no call into the chat, and no agent turn saw ``texts``."""
    deadline = time.monotonic() + 120.0
    while time.monotonic() < deadline:
        count = len(_calls(run, since))
        await asyncio.sleep(QUIET)
        if len(_calls(run, since)) == count:
            break
    calls = into_business(_calls(run, since), contact)
    run.check("the bot did nothing in the chat", calls == [], calls)
    seen = [await agent_saw(text, since) for text in texts]
    run.check("no agent turn saw it", all(s is False for s in seen),
              "the acceptance home has no agent log to look in" if None in seen else "")


def _business_context() -> tuple[int, str]:
    if "contact" not in _BUSINESS:
        raise RuntimeError("run B1 first: it connects the bot and learns the second account")
    return _BUSINESS["contact"], _BUSINESS["token"]


def _granted(update: Update) -> list[str]:
    return sorted(k for k, v in (update.body.get("rights") or {}).items() if v)


@row("B1", "A message from the other person in a connected chat is kept, and nobody answers it")
async def row_b1(run: Run) -> None:
    since = time.time()
    token = secrets.token_hex(2)

    def owners(update: Update) -> bool:
        return (update.body.get("user") or {}).get("id") == run.owner_id and bool(update.body.get("is_enabled"))
    run.say("    If vtadevbot is among your chatbots already, remove it first: Telegram announces a connection "
            "when the bot is added or its settings change.")
    connected = await _delivered(
        run, "business_connection",
        "Settings > Telegram Business > Chatbots: add vtadevbot. Under chats, choose only the chat with your second "
        "account; turn every right off.", since, owners)
    while _granted(connected):  # the live condition is every right off: no probe before it holds
        connected = await _delivered(run, "business_connection", "in vtadevbot's chatbot settings, turn off: "
                                     + ", ".join(_granted(connected)), connected.at + 0.001, owners)
    _BUSINESS.clear()
    _BUSINESS.update(connection=connected.body.get("id"), token=token)
    code = f"b1-{token} are we still on for dinner?"
    message = await _delivered(run, "business_message", f"from your second account, send this account:  {code}",
                               connected.at, lambda u: _norm(u.body.get("text")) == _norm(code)
                               and _from(u) != run.owner_id
                               and u.body.get("business_connection_id") == _BUSINESS["connection"])
    text = message.body["text"]  # as delivered: the checks after this compare it exactly
    _BUSINESS.update(contact=int(message.body["chat"]["id"]), b1=int(message.body["message_id"]), b1_text=text,
                     username=(message.body.get("from") or {}).get("username"))
    chat, record = await _until(lambda: _find(text)) or (None, None)
    _BUSINESS.update(chat=chat, b1_ref=(record or {}).get("ref"))
    run.check("the inbox keeps it as the other person's", (record or {}).get("author") == "contact", _shape(record))
    status = await inbox("status")
    run.check("status shows that connection, enabled, with every right off",
              any(c.get("connection") == _BUSINESS["connection"] and c.get("enabled")
                  and not any((c.get("rights") or {}).values()) for c in status.get("connections") or ()))
    await run.observe("B1: does the chat with your second account show no reply and no 'read' mark the bot made? "
                      "And did the bot send nothing in its own chat with you?")
    await _nothing_happened(run, since, _BUSINESS["contact"], [text])


@row("B2", "The owner's own message in that chat is kept as the owner's")
async def row_b2(run: Run) -> None:
    contact, token = _business_context()
    since = time.time()
    code = f"b2-{token} yes, at 8"

    def mine(update: Update) -> bool:
        return _norm(update.body.get("text")) == _norm(code) and _from(update) == run.owner_id and _in_chat(update)
    await run.pause(f">>> On iOS: switch to this account (your main one) and, in its chat with your second account, "
                    f"send:  {code}\n    Then press Enter here.")
    sent = time.time()
    try:  # counted from the instruction: a quick delivery may come before the Enter
        message = await run.rec.wait_for(lambda: next((u for u in run.rec.delivered(since, "business_message")
                                                        if mine(u)), None), timeout=60, what="the owner's message")
    except TimeoutError:
        message = None
    polled = any(c.method == "getUpdates" and c.ok and (c.done or c.at) >= sent for c in run.rec.calls)
    # Telegram does not document that a connected bot receives the account's own messages (docs/business-inbox.md).
    if message is None and not polled:
        run.check("the gateway polled Telegram while the message was awaited (else the run is inconclusive)", False)
        return
    run.check("Telegram delivered the owner's own message to the bot", message is not None)
    texts = [code]
    if message is not None:
        text = message.body["text"]
        texts = [text]
        _, record = await _until(lambda: _find(text)) or (None, None)
        run.check("the inbox keeps it as the owner's", (record or {}).get("author") == "owner", _shape(record))
    await _nothing_happened(run, since, contact, texts)


@row("B3", "An edit adds a version; a deletion marks the record and keeps its text")
async def row_b3(run: Run) -> None:
    contact, token = _business_context()
    since = time.time()
    original, b1 = _BUSINESS["b1_text"], _BUSINESS["b1"]
    asked = f"b1-{token} are we still on, at 9?"
    edit = await _delivered(run, "edited_business_message", f"on your second account, edit the B1 message to:  {asked}",
                            since, lambda u: _in_chat(u) and u.body.get("message_id") == b1
                            and _norm(u.body.get("text")) == _norm(asked))
    edited = edit.body["text"]

    async def versions_are(texts: list[str]) -> Optional[dict[str, Any]]:
        record = await _record(_BUSINESS["chat"], _BUSINESS["b1_ref"])
        return record if record and [v.get("text") for v in record.get("versions") or ()] == texts else None
    record = await _until(lambda: versions_are([original, edited]))
    run.check("after the edit: both versions, the newest as the text, not deleted",
              bool(record) and record.get("text") == edited and record.get("deleted") is None, _shape(record))
    await _delivered(run, "deleted_business_messages", "on your second account, delete that message for both of you.",
                     edit.at, lambda u: u.body.get("business_connection_id") == _BUSINESS["connection"]
                     and (u.body.get("chat") or {}).get("id") == contact and b1 in (u.body.get("message_ids") or ()))

    async def deleted() -> Optional[dict[str, Any]]:
        record = await _record(_BUSINESS["chat"], _BUSINESS["b1_ref"])
        return record if record and record.get("deleted") is not None else None
    record = await _until(deleted)
    run.check("after the deletion: marked deleted, both versions kept",
              bool(record) and [v.get("text") for v in record.get("versions") or ()] == [original, edited],
              _shape(record))
    await _nothing_happened(run, since, contact, [edited])


@row("BL", "Which link opens a kept message on iOS")
async def row_bl(run: Run) -> None:
    contact, token = _business_context()
    since = time.time()
    code = f"bl-{token} the link test"
    message = await _delivered(run, "business_message", f"from your second account, send this account:  {code}",
                               since, lambda u: _in_chat(u) and _norm(u.body.get("text")) == _norm(code)
                               and _from(u) != run.owner_id)
    _, record = await _until(lambda: _find(message.body["text"])) or (None, None)
    run.check("the contract links the other person",
              (record or {}).get("link") == {"kind": "chat", "url": f"tg://user?id={contact}"})
    mid, username = int(message.body["message_id"]), _BUSINESS.get("username")
    candidates = [("the contract's", f"tg://user?id={contact}"),
                  ("openmessage", f"tg://openmessage?user_id={contact}&message_id={mid}")]
    if username:
        candidates += [("resolve", f"tg://resolve?domain={username}&post={mid}"),
                       ("t.me", f"https://t.me/{username}/{mid}")]
    run.say("\n    Switch back to this account (your main one). In its Saved Messages, paste each link below, then tap "
            f"it. Each should open the message `{code}` from your second account, in your chat with that account:")
    for n, (name, url) in enumerate(candidates, 1):
        run.say(f"      {n}. {name}:  {url}")
    outcomes = []
    for n, (name, _url) in enumerate(candidates, 1):
        opened = await run.ask(f"BL link {n} ({name}): did it open that message itself, in the chat?")
        outcomes.append(f"{name}: {'opens the message' if opened else 'does not'}")
    # An answer is a finding, not a pass or a fail: that no link works is a result too.
    run.check("the link experiment ran on every candidate", len(outcomes) == len(candidates), "; ".join(outcomes))
    await run.pause("Last: Settings > Telegram Business > Chatbots, remove vtadevbot. The next run adds it again.")
