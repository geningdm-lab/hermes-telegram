# Live acceptance on vtadevbot

The PRD's acceptance (`docs/design.md`, Acceptance) is a live run of each row on `vtadevbot`, on production Telegram, from the owner's own account, observed on the official iOS client. This kit runs it from this Mac. The owner sends each row's code from iOS. The run shows what the bot sent and what Telegram made of it, checks that record, and asks the owner whether iOS shows the same.

- `acceptance/home.py` builds a throwaway Hermes home under `~/.local/state/hermes-telegram-acceptance/`, installs this working tree's plugin as `docs/install.md` says, and starts the real `hermes gateway run` for `vtadevbot`. It touches no existing Hermes home or profile. The agent's `SOUL.md` there is the rows' playbook: each code (`r2`) and its steps (`python -m acceptance playbook` prints it).
- `acceptance/recorder.py` is a proxy between that gateway and api.telegram.org (the plugin's `extra.base_url`). It passes every call through unchanged and records it: the method, its fields, uploads by name, size and SHA-256, and Telegram's answer. A send's answer is the message as Telegram stored it: a rich message's parsed blocks (tables cell by cell, formulas by their LaTeX source), the effect it applied, the quote. The updates Telegram delivers are what the owner did: messages, taps, votes, reactions, Stop, widget requests. The token, which is in the request path, is never recorded.
- `acceptance/rows.py` asks the owner to send each row's code, then checks the record and the agent's log (`state.db` of that home). It prints the record for the owner to compare with the iOS screen. It also asks at that moment for what only eyes on iOS can show: how it looks, screenshots and screen recordings, taps inside widgets, the Stop button.
- The report goes to `~/.local/state/hermes-telegram-acceptance/reports/` and the record to `records/` next to it, outside Git: they hold what the chat said.

## Before the first run

1. Bring the environment to the pin: `mise exec -- uv sync --all-groups` (Hermes with its Telegram and Anthropic extras) and `scripts/hermes-src.sh` (Hermes' source at the pin, whose translations the gateway reads, as the host's Nix wrapper gives them).
2. Stop the host's `vtadevbot` gateway. Telegram lets one process poll a bot; the run refuses to start while another does.
3. Copy `acceptance/op.env.example` to `acceptance/op.env` and fill in the 1Password references (`op://vault/item/field`) of the bot token and the model key. The file holds references only and is ignored by Git; `op run` resolves them into the run's environment, so no secret is written to disk or shown.
4. The first run asks you to send the bot any message from iOS and to confirm the account it came from; it keeps that user id for later runs (`owner-id` in the state directory). `TELEGRAM_OWNER_ID` in `op.env` sets it instead.

## A run

```bash
op run --env-file acceptance/op.env -- mise exec -- .venv/bin/python -m acceptance run
```

Everything runs by default; give row keys to run some (`run 2 11 X5`); `rows` lists them. `--model` and `--provider` choose the acceptance agent's model (default `anthropic` `claude-sonnet-5-5`; the key variable in `op.env` must be that provider's). Keep the iOS app open on the chat with `vtadevbot` and this terminal in view. A line starting with `>>> On iOS:` says what to send or tap; after each row the run prints the record and asks whether iOS shows the same.

| Row | The owner sends | What the run checks in the record | What the owner does on iOS |
|---|---|---|---|
| 1, 2, 16 | `r1`, `r1l`, `r2`, `r16` | no literal markup in Telegram's parse, the formula's source, the table's cells, one ordinary message | compares, screenshots |
| 3, 4, 5, 15 | `r3`, `r4a`, `r4b`, `r5`, `r15` | methods and the kinds Telegram stored, albums of 3, 10 and 2 in order (by checksum), names and checksums as Telegram serves the files, the notices | opens and plays the media, checks the albums' colours |
| 6, 8 | `r6` | as `docs/design-status.md` amends row 6: `Думаю...`, then `Выполняю` by itself, its time from 10 s on and growing with the clock, then `Читаю образцы · Выполняю` until the end; no command in a frame, the Stop button, one answer, no frame in the 12 s after it | screen recording |
| 7 | `r7` | the preview held the beginning of the answer twice, growing | screen recording |
| 9 | `r9` | Stopped, no file or answer for 60 s, no frame 5 s after the Stop, the agent's last step | taps Stop, screen recording |
| 10 | `r10` | the gateway restarted with a model key the provider refuses: one message, no preview; then restarted normally | says whether the message says the answer failed |
| 11, X1, X2 | `r11`, `x1`, `x2` | one incoming choice and "Already answered" on the second tap, the vote, the reactions both ways, the agent's log | taps, votes, reacts |
| X3, X4, X5 | a sticker, `x3`, `x4`, `x5 the plan is ready` | the same sticker back, the edit, pin and delete, the quote and the 🎉 effect id Telegram applied | says whether the effect played |
| 12, 13, 14 | `r12`, `r14` | four widgets Telegram accepted whose HTML needs no network; nothing delivered while the owner plays with them; one action with its widget, answered within 15 s | screenshots, interacts inside the widgets, taps Ask Lumi |
| 17 | `r17a`, `r17b` | the cron report during the next turn's preview, the approval prompt still there, the work going on after one tap | taps the approval once |

## The live status rows

Rows S4 to S14 are slice 2 of `docs/design-status.md`: the preview's status line and plan. Row 6 above is S1, S3 and S8.

| Row | The owner sends | What the run checks in the record | What the owner does on iOS |
|---|---|---|---|
| S4 | `s4` | the gateway restarted with Hermes' heartbeat every 15 s: no "⏳ Работаю — N мин" message during a 50 s turn, the line's time growing with the clock past 30 s; then restarted with the environment the run had | says whether a still-working message appeared |
| S6 | `s6` | the allow-once card, the preview under it reading `Жду подтверждения` with the plan the turn wrote, the tap on that very card, a different line after it; the command deletes a directory the row made under the state directory, and only that | looks at the preview, taps allow once; if the row stops early, taps Deny so the next row does not start inside a waiting turn |
| S9 | `s9`, `s9b` | three items of the plan, the current one bold, then the window moved with the dropped item struck through (or Hermes' plain markers, noted as such); never more than three; one answer without any plan item; no frame in the 12 s after it; then in a new turn, reading the kept list shows no plan | screen recording, a screenshot of the task list |
| S13 | `s13` | Stop while the answer grows under the plan: a Stopped message that stays, the partial answer once and without the plan, no frame 5 s after the tap, no answer in the 60 s after, the agent's last step within 5 s | taps Stop |
| S14 | nothing | the kit itself sends two probe drafts with two lines in `<tg-thinking>`, one with a line break, one with `<br>`, and keeps each alive while asking | says whether each is visible, then whether it shows two lines; each answer goes into the report as a finding, not a pass or fail |

A failed turn with a plan on screen has no row yet: the live failure row (10) breaks the model key before the turn starts, so no plan can be written first.

Rows 12 to 14 cannot pass for now: since 2026-11-13 Telegram refuses widgets from general bots (`INPUT_MEDIA_WIDGET_NOT_ALLOWED`; `docs/design.md`, Acceptance).

## The subagent card rows

Rows C1 to C11 are `docs/subagent-card.md`: a card per subagent Lumi starts, pinned while it runs, and its Stop button. The acceptance agent delegates with `delegate_task`'s tasks array; each subagent runs two `sleep`s in the terminal, so its card is seen working and its tool count moves. A row finds its cards by their first line, the task, in the owner's chat only, and judges each card's end by the result Hermes delivered to Lumi (the task headers with their `status=`), not by what the row asked for.

| Row | The owner sends | What the run checks in the record | What the owner does on iOS |
|---|---|---|---|
| C1 (C1, C2, C3, C6) | pins a message of their own, then `c1` | two cards, each a reply to `c1`, its first line exactly its task, one card per subagent and none elsewhere; each pinned silently before it was shown working and unpinned by its own id after its last edit; working again after Lumi's `C1 started` with a higher tool count; each ending as Hermes reported; a pin line per pin and the bot's attempt to delete it (a refusal is a finding); no unpin of the owner's pin; nothing sent to the bot while Details is opened | while both cards are pinned, says what the pinned bar shows; opens and closes Details on a card |
| C7 | a reply to the card of `C1 beta done` with `c7` | the text that reached Lumi holds the card as it reads now: its task, its final state and its subagent id (Lumi's own answer is noted, not judged) | swipes the card to reply |
| C4 | `/new`, then `c4`, then `/new` | the gateway restarted with `delegation.gateway_mode: inline` and a new session (a session keeps the mode it was built with): delegate_task returned the result before Lumi answered; the preview went on after the card; the card as C1's; then restarted normally, and a new session again | says whether the preview stayed under the card |
| C5 | `c5` | the gateway restarted while the card is pinned and working: the card then stopped and unpinned; if Hermes resumes the subagent, it runs again on the same card and ends unpinned | looks at the card |
| C8 | `c8` | the gateway restarted with `display.language: ru` (the acceptance gateway never inherits `HERMES_LANGUAGE`): the card's states, Details and Stop in Russian; then restarted normally | looks at the card |
| C9 | `c9` | Lumi keeps the subagent id `delegate_task` returns; in the turn with its result she continues it and starts a new one: one card each; the first unpinned, pinned again, shown working, naming run 2; the new one replies to nothing, pinned and unpinned; Lumi's turns for both results done before the next row | looks at both cards |
| C10 | `c10`, then a tap | Stop on the long card while the short one still works: the tap answered `Stopping` (and Telegram took the answer), the card stopping within 5 s, then stopped; the short one worked on and ended as reported; Hermes told Lumi the long one was interrupted and the short one completed | taps Stop once |
| C11 | `c11`, then two fast taps | each distinct tap answered, and Telegram took each answer: the first `Stopping`, a later one `Already stopping` (or "finished" after the end); one stop only; a second tap that never reached the bot is a finding | taps Stop twice fast |

Run C7 after C1: it replies to C1's card. Failed and stalled outcomes, a tap from an earlier run and a tap by a user the bot does not admit cannot be made live in a private chat; `checks/test_cards.py` and `checks/test_card_stop.py` cover them. A row that waits for a card to be final and unpinned, or for Lumi's turn with the results, does not start the next row before.

## The Business inbox rows

Rows B1 to BL are slice 3 of `docs/business-inbox.md`: the bot connected to the owner's own account, kept chats read back through `hermes telegram inbox`. The acceptance home sets `business_inbox` for the owner's id. They need a second Telegram account the owner holds (another phone number, added in the iOS app's account switcher): the "other person" of the chat. The bot is given only the chat with that account. One business bot may be connected to an account at a time (core.telegram.org/api/bots/connected-business-bots), so connecting vtadevbot replaces any other.

| Row | The owner does | What the run checks |
|---|---|---|
| B1 | removes vtadevbot from the account's chatbots if it is there, adds it (Settings > Telegram Business > Chatbots: only the chat with the second account, every right off), then sends a code from the second account | no probe until the connection grants no right at all; once the bot has made no call for 20 s, nothing it asked of Telegram (typing included) touched that chat and no agent turn saw the text; `chats` and `window` keep it as `contact`; `status` shows that connection |
| B2 | sends a code from the main account in that chat, then presses Enter | whether Telegram delivers the owner's own message at all (it is not documented): a miss counts only while the gateway kept polling, else the row says the run was inconclusive; then that it is kept as `owner`, with no call and no turn |
| B3 | edits the B1 message from the second account, then deletes it for both | after the edit, both versions with the newest as the text and not deleted; after the deletion, marked deleted with both versions |
| BL | sends one more code from the second account, switches back to the main account and opens each printed link from its Saved Messages | the contract's link is the chat link; for each candidate (`tg://user`, `tg://openmessage`, and with a username `tg://resolve?...&post=` and `t.me/<username>/<id>`), whether iOS opened the message itself. Each answer is recorded as a finding: no link working is a result, not a failure |

Run them in order (`run B1 B2 B3 BL`): B2 to BL use what B1 learned, and every update they wait for must come from B1's connection and chat. Afterwards remove vtadevbot from the account's chatbots. The report keeps outcomes, kinds and counts; texts, names and the links with their ids are shown on the terminal only. What BL finds goes into `docs/business-inbox.md` (Read contract, `link`): a form that opens the message becomes `exact`.

## After the runs

Restart the host's `vtadevbot` gateway. The state directory can then be deleted: `~/.local/state/hermes-telegram-acceptance/`.

With a `base_url` set, the harvested adapter assumes a local Bot API server for inbound downloads (2 GB instead of 20 MB); no row sends the bot a file that large.
