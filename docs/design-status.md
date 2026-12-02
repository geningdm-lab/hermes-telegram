# Design: live status and plan in the preview

Status: draft for owner review, the owner's questions answered; slice 1 built (`hermes_telegram/status.py`); slice 2 run live on `vtadevbot`, every row passing after the fixes it led to; the failure-after-plan scenario outstanding. Date: 2026-12-02. A feature of its own, next to the presentation design in [design.md](design.md), whose turn preview (slice 3) it extends. Not a Prism attempt.

## Why

While Lumi works, the preview of a turn in a private chat shows a status line: `Contemplating...` until the agent calls `telegram_status`, then the text it set last. In practice the line barely changes, because it changes only when the agent remembers to call the tool. The owner, in chat with Lumi on 2026-12-02:

> А еще я смотрю что ты почти не меняешь превью. Отсюда вопрос, если это скил или память наверное окей что ты забываешь, а если это сделать частью телеграмм плагина как то?

Lumi proposed two layers: a base status the plugin keeps from the run's own events, without a model call, and the agent's own status on top of it for what the work is for. The owner added the plan:

> Еще из идей - у тебя же есть обычно план того что ты делаешь, его отображать тоже осмысленно

and settled on both:

> Да, оба варианта я думаю совместить надо.

The rules Lumi gave for the base layer are the starting point here, not owner requirements: show the real state, not an animation of invented progress; while the model is slow to answer, say so instead of repeating the last action; never show secrets, command arguments or mail content; clear the status when the turn ends, is stopped or fails. For the plan: none for a simple question; a check mark only after the result; the plan changes when the approach changes; the plan does not replace the live status.

## What the owner sees

While a turn runs in a private chat, the preview shows:

```
<tg-thinking>Проверяю доставку на твой адрес<br>Работаю с сайтом · 12 с</tg-thinking>
- [x] Найти письмо
- [ ] **Проверить адрес**
- [ ] Показать точку

<the part of the answer not yet in the chat>
```

- The line is in Russian, whatever language the Hermes profile runs in.
- The live state (`Работаю с сайтом`) comes from the plugin: the tool running now, named by what it does, never by its arguments. Between tools it is the default, `Думаю...`. After a failed model request it says so, and while Hermes asks the model again it says that. While Hermes waits for an approval, it says that.
- A state that has lasted 10 s or more shows how long (`12 с`, `3 мин 5 с`). This replaces Hermes' "still working" messages (`⏳ Работаю — 3 мин — receiving stream response`): while the preview is there, they are not sent.
- The headline (`Проверяю доставку на твой адрес`) is what the agent set with `telegram_status`, on a line of its own above the live state (owner decision 11), kept until it sets another or the turn ends. Without one, the line is the live state alone.
- The plan is three items of the agent's task list, once it wrote the list in this turn: the previous, the current (bold) and the next. Done items are checked, dropped ones struck through. A simple question has no plan and shows none. The whole plan is something the owner asks Lumi for.
- When the final answer, a Stop or a failure ends the turn, the preview goes, and its status and plan with it, as today.

Nothing here sends a message, counts towards the turn's cap of extra messages, or appears in groups (which have no preview).

## Acceptance

Offline means the checks in `checks/` against the pinned Hermes and PTB with Telegram replaced by the Bot API stand-in. Live means `vtadevbot`, production Telegram, the owner's iOS client, a private chat. A passing test is not acceptance. Where a row says what a frame shows, it is the next frame built after the event while the state holds: a state that ends before a frame is built may never be shown (Frames).

| Row | Behaviour | Proved by |
|---|---|---|
| S1 | While a tool runs and the agent has set no status, the line names the tool by what it does, in Russian, whatever the profile's language. Nothing the plugin derives on its own (the live state) contains an argument or a result of a call | Offline, live |
| S2 | A tool the agent reaches through Hermes' tool search (`tool_call`) is named as itself; each call is counted as running from its start to its end, once, whatever order calls end in | Offline |
| S3 | When a tool ends, the line shows another tool still running, or `Думаю...` when none is. A state that lasts 10 s or more shows its elapsed time, and the time grows while it lasts | Offline, live |
| S4 | Hermes' long-running heartbeat (`⏳ Работаю — N мин ...`, or its `generic` phrase) is not sent to a chat and topic with a live preview; any other message, a clarify explanation beginning with the same words included, is sent; in a chat without a preview (a group, a chat that streams by editing) the heartbeat is sent as today | Offline, live |
| S5 | A failed model request that Hermes reports (`api_request_error`) shows `Модель ответила ошибкой`; the next request Hermes sends in that turn, a retry, a credential rotation or a fallback alike, shows `Повторяю запрос к модели`; a request that succeeds clears both; a turn whose retries ran out ends as a failure, as today. A failure Hermes retries without reporting it (below) leaves `Думаю...` | Offline |
| S6 | While Hermes waits for an approval in the turn, the line says `Жду подтверждения`, until the last open approval is settled; an approval decided without a person (smart approval) changes nothing | Offline, live |
| S7 | A tool of a subagent is shown as the subagent's (`Агент: Ищу в интернете`) | Offline |
| S8 | `telegram_status` sets the headline of its own turn's preview, one line of text above the live state; the live state stays under it and keeps changing; the headline lasts until the next call or the end of the turn | Offline, live |
| S9 | A successful `todo_list` write in the turn (`todos` a list) shows three items under the line, previous, current and next, and every later write updates them; a dropped item is struck through; a read (`todos` omitted or null), a rejected write, or a turn with no write shows no plan or leaves the shown one as it was; a write that leaves the list empty removes it | Offline, live |
| S10 | A subagent's `todo_list` does not replace the plan of the turn | Offline |
| S11 | Status and plan change only the preview of the admitted human turn that started them, a turn moved from the root DM into a new topic included. A later turn of the same chat, an automatic resume, a cron run, an internal event, and a profile whose own copy of the plugin runs the work change nothing. No message is sent and the cap is untouched | Offline |
| S12 | A failure in the status code never changes a tool's outcome, its arguments or its result, and never delays an approval prompt beyond a few dictionary operations | Offline |
| S13 | Rows 7 to 10 and 17 of design.md hold with a plan shown and a status change pending: the final, Stop and its kept partial answer, a failure, approvals | Offline, live |
| S14 | How iOS draws the line, the plan and their updates; and, on a separate two-line probe draft sent only by the acceptance kit, whether a line break inside `<tg-thinking>` shows as one | Live |

Precedence on the line, highest first: an approval wait (S6), a model error or retry (S5), a running tool (S1, S7), `Думаю...`.

Row 6 of design.md ("Preview shows `Contemplating...`, then the status the agent set last") is amended by S1, S3 and S8: the default is `Думаю...`, the line changes without the agent, and the agent's status is a headline beside it (owner decision 4). Its offline check, `checks/e2e/test_lifecycle.py` `test_the_preview_reads_contemplating_then_the_status_the_agent_set_last`, is replaced in slice 1; its live rows in the acceptance kit (`acceptance/rows.py`, rows 6 and 8) in slice 2, which keeps their `can_stop` checks.

## What exists today

In this plugin (`hermes_telegram/preview.py`):

- `PreviewMixin` keeps one preview per private chat and topic, from `on_processing_start` to `on_processing_complete`, for a user the adapter admits. A frame is `<tg-thinking>status</tg-thinking>`, then the part of the answer not yet in the chat, sent with `sendRichMessageDraft`, or `sendMessageDraft` (4096 characters) where the rich draft is refused or guarded. It is sent again every 20 s (`REFRESH_SECS`, `preview.py:54`). A Stop sends the part of the answer not yet in the chat, from `Preview.text` (`preview.py:432`).
- The status is `DEFAULT_STATUS = "Contemplating..."` (`preview.py:51`) until `telegram_status` calls `set_preview_status` (`preview.py:396`), which keeps any newline inside the text. Status and frames die with the preview, so the end of a turn, a Stop and a failure already clear them.
- The hint tells the agent to "set it with telegram_status when you start a longer step" (`hermes_telegram/hint.py:20`).
- The `telegram_*` tools find their turn by `HERMES_SESSION_MESSAGE_ID` (`hermes_telegram/turn.py:75`). When Hermes moves a root DM into a newly created topic, it clears the source's message id and keeps the event's (`plugins/platforms/telegram/telegram_topic_transfer.py:53` at the pin), so that turn's tools are refused as "not a user turn". That is likely the "background" refusal Lumi reported; it is not part of this design (Out of scope).

In Hermes at the pin (`hermes-agent@28ef6e4`):

- Tool execution middleware (`ctx.register_middleware("tool_execution", ...)`, `hermes_cli/plugins_context.py:803`, `hermes_cli/middleware.py:20`) wraps each tool call: the callback gets the tool's name, its arguments, the call's ids (`task_id`, `session_id`, `tool_call_id`, `turn_id`, `api_request_id`, `agent/inline_tool_executors.py:23`) and a `next_call`, which runs the rest of the chain and the tool and returns the result. It runs inline on the calling thread. A callback that raises before calling `next_call` is reported and skipped, the chain going on without it; one that raises after `next_call` succeeded has that result returned; a failure below it reaches the caller unchanged (`hermes_cli/middleware.py:162`, `_run_execution_chain`). It runs once per call on each path: the agent's executor (`agent/tool_executor.py:837`, around authorization and dispatch), inline tools such as `todo_list` (`agent/agent_runtime_helpers.py:2103`), and direct dispatch (`model_tools.py:889`).
- A valid `tool_call` through tool search is unwrapped while the agent parses it, so the call carries the real tool's name (`agent/tool_executor.py:414`).
- Lifecycle hooks (`ctx.register_hook`, `hermes_cli/plugins_context.py:799`): `pre_api_request` (`agent/turn_api_request.py:85`), `post_api_request` (`agent/turn_response_intake.py:66`) and `api_request_error` (`agent/api_request_hooks.py:163`) run on a daemon thread with a copy of the caller's context (`hermes_cli/plugins_dispatch.py:42`, `:388`). A retry does not always raise `retry_count` (credential recovery retries first; a fallback resets it, `agent/turn_response_check.py:288`), and `retryable` is true even on the last attempt (`:267`). Some failures are retried with no `api_request_error` at all: an Anthropic fast-mode 429 and a rejected image request (`agent/turn_api_error.py:83`), and, seen in slice 1's gateway run, a stream that fails before delivery, retried inside the same request (one `pre_api_request`, one `post_api_request`); a scripted 429 there ended the turn. `on_human_input_request` and `on_human_input_resolved` carry `kind` and a `request_id`; the gateway wraps every approval wait for a person in them, the resolved one in a `finally` (`tools/human_input_hooks.py:61`, `tools/approval_gateway_wait.py:265`). They run on the caller's thread before the prompt is handed to the gateway (`hermes_cli/plugins_dispatch.py:204`). The request hook fires before the prompt is delivered, and a failed delivery can leave the wait open until it times out (`gateway/run_turn_runner.py:898`). Smart approval fires `pre_approval_request` without a person (`tools/approval_smart.py:234`), not these.
- Context: the gateway binds the event of each turn it runs in the session context (`gateway/session.py:1483`, `turn_event`), a queued follow-up's while it runs (`gateway/session_context.py:117`); it is not the object the adapter's `on_processing_start` received, but carries the same message id (seen in slice 1's gateway run). A synthetic follow-up gets no `on_processing_start` and has no message id (`gateway/run_turn_followup_ack.py:25`). `on_processing_start` is awaited in the task that then handles the message (`gateway/platforms/base.py:4351`, `_run_processing_hook` awaits it directly), and the gateway runs blocking turn work with `copy_context()` (`gateway/run.py:3936`). Subagents run with a copy of the parent's context (`tools/delegate_tool_dispatch.py:188`) inside `delegated_child_context` (`agent/delegation_context.py:29`). A queued follow-up's `on_processing_start` is awaited in the same task before it runs (`gateway/run_turn.py:1759`). Each Hermes home has its own plugin manager and its own copy of a plugin's modules (`hermes_cli/plugins.py:835`).
- Hermes names built-in tools by what they do, translated: `display.verb.<tool>` for the tools in `_TOOL_VERB_TOOLS` (`agent/display.py:531`); in Russian `Ищу в интернете`, `Читаю`, `Выполняю код`, `Делегирую` (`locales/ru.yaml:3432`). `get_tool_verb` reads them in the profile's language and only while the process-wide `friendly_tool_labels` is on (`agent/display.py:580`, set per turn in `gateway/run_turn.py:835`); `t(key, lang=...)` reads a key in a given language (`agent/i18n.py:248`). Tools Lumi uses without such a verb include `browser_exec`, this plugin's `telegram_*` and MCP tools. The catalogs are `locales/*.yaml` in Hermes' source tree, or the directory `HERMES_BUNDLED_LOCALES` names in sealed packaging (`agent/i18n.py:72`); the Python package alone has none, and `t` then returns the key, so a label falls back to the plugin's table or `Использую инструмент`.
- `todo_list` is in the core tool set (`toolsets.py:21`): one list per agent, items `{id, content, status, parent?}` with `pending`, `in_progress`, `completed` or `cancelled`, kept across context compression and hydrated from history. `todos` omitted or null reads; a list writes, replacing or, with `merge`, merging by id. Both return `{"todos", "revision", "summary"}` (`tools/todo_tool.py:210`). An item's `content` is the model's text, up to 4000 characters. Its description already tells the model to use it for three or more steps and to mark an item completed "only after the work is verified done".
- Hermes' long-running heartbeat (`gateway/run_turn.py:1967`, `_run_agent_notify_long_running`): every 180 s of a turn (`agent.gateway_notify_interval`, `HERMES_AGENT_NOTIFY_INTERVAL`) the gateway awaits the adapter's `send` with `gateway.progress.working_heartbeat` (in Russian `⏳ Работаю — {minutes} мин{detail}`, `locales/ru.yaml:858`; the detail is the iteration count and the current tool or last activity, such as `receiving stream response`) or, in `generic` mode, a random phrase, and the `_interim_send` marker (`gateway/run.py:473`). Later beats edit that message. Approvals, clarify explanations (`gateway/run_turn_runner_clarify_delivery.py:246`) and other mid-turn notices carry the same marker. `display.long_running_notifications: off` turns the heartbeat off for a platform, groups included.
- Hermes' own live-status channel, `set_status_text(chat_id, phrase)` for adapters with `supports_status_text` (`gateway/run_turn_progress.py:280`), gives a finished phrase in the profile's language, with the call's arguments unless `display.live_status: verb`, for a chat without its topic, with no call or agent. Its generic status phrases (`gateway/status_phrases.py:140`) are random. Neither is used.
- Under the Codex runtime, the model's native command, file and search items go to the gateway's progress callbacks, not through tool execution middleware (`agent/codex_runtime.py:414`).

From core.telegram.org/bots/api, read 2026-12-02: `<tg-thinking>` is allowed only in `sendRichMessageDraft` and is "a block with a "Thinking…" placeholder" (RichBlockThinking). Its `text` is inline rich text, not blocks, so a list cannot go inside it; whether a line break inside it is shown is not documented. A draft is "a temporary 30-second preview". No rate limit for drafts is documented.

## Design

### Which turn an event belongs to

`on_processing_start` of an admitted human event in a private chat, the one that opens a preview, binds a turn token: a fresh object in a ContextVar of this plugin's `status` module, holding the event's message id, registered there with the adapter, its loop and the preview. Hermes awaits that hook in the task that goes on to run the turn, and copies that task's context into the agent's thread, into hook threads and into subagents, so every event of that turn's work carries the token. Every other event the adapter processes (internal, not admitted, a group) binds no token, which also clears one inherited from an earlier turn in the same task. A queued follow-up gets its own token from its own `on_processing_start`. When the preview closes, the token is unregistered.

An event is applied only through its token: no token, one that is no longer registered, or a context whose running event (Hermes' `turn_event`) has another message id of its own, and nothing happens (S11). The last case is a synthetic follow-up, which would otherwise inherit the token of the turn it follows. If the first frame's send is cancelled before the turn begins, the preview and its token go at once, since nothing would complete them. So an automatic resume, a cron run, an internal event or a late subagent of an earlier turn changes nothing, and a turn moved from the root DM into a new topic is matched without a message id. A profile that loads its own copy of this plugin has its own ContextVar and registry, so its work cannot address another profile's preview. Slice 1 confirms at the pin, through a gateway child, that the token reaches tool middleware, the API hooks and the approval hooks, and fails a check if Hermes stops carrying it.

### The live state

The `status` module registers:

- A `tool_execution` middleware. It reads the token and `is_delegated_child_context()`, records the call as started (a new entry object, the tool's label, whether a subagent made it), calls `next_call()` exactly once with no argument, records the call as ended in a `finally`, and returns `next_call`'s result unchanged. For `todo_list` it also passes on whether `todos` was a list and, after a successful call, the result (The plan). It never changes the arguments or the result, and never catches what `next_call` raises.
- `pre_api_request`, `post_api_request` and `api_request_error` callbacks, outside subagents.
- `on_human_input_request` and `on_human_input_resolved` callbacks for `kind` `approval`, keeping only the `request_id`.

Each one does a few reads and hands a small event to the gateway loop with `call_soon_threadsafe`. It takes no lock, does not log, and catches every exception, counting it; the adapter logs the count when a turn ends, not attributed to a turn (S12). The API and approval callbacks do no I/O. The middleware resolves the tool's label on the tool's own thread before the tool runs, which reads Hermes' locale catalog once per process; that keeps catalog I/O off the gateway loop and off the approval prompt's thread. Parsing `todo_list`'s result happens on the loop, where a failure is counted too.

On the loop, the state of the preview the token names:

- Running calls, one entry per middleware invocation, added at the start and removed by that invocation's own `finally`, so calls without ids, calls ending out of order and parallel calls are counted exactly (S2). The line names the latest call still running; with more, it adds how many (`Ищу в интернете и ещё 2`). `telegram_status` and `todo_list` are not shown as running: they change the headline and the plan. Nor is the `tool_call` wrapper where Hermes keeps it (a connector batch, which runs the middleware again for each call it carries).
- A tool's label: Hermes' own verb in Russian when its Russian catalog has one (`t("display.verb.<tool>", lang="ru")`, read directly, so neither the profile's language nor `friendly_tool_labels` changes it; a result equal to the English verb is Hermes' fallback and is not used); else the plugin's table, in labels true whatever the arguments (`browser_exec`: `Работаю с сайтом`; `telegram_send`: `Отправляю в чат`); else `Использую инструмент`. A tool name the plugin does not know is not shown.
- A call made in a delegated child context is shown with the prefix `Агент:` (S7).
- `api_request_error`: `Модель ответила ошибкой`. The next `pre_api_request` of the turn after an error: `Повторяю запрос к модели`. `post_api_request` clears both, as does the turn's end (S5).
- An open approval request: `Жду подтверждения` until every open request of the turn is resolved (S6). The wording says that Hermes waits, not that the owner has the prompt, because the request hook fires before delivery.
- With nothing else, `Думаю...` (S3). That is also the honest "waiting for the model": the agent is between tools.
- The time of the current state: from when its text last changed. From 10 s on, the line ends with it (`12 с`, `1 мин 5 с`). The keep-alive frame comes every 10 s instead of 20, so the time moves while it is shown.

Every phrase is Russian (owner decision 4): the plugin's own, `DEFAULT_STATUS` included, and Hermes' verbs read with `lang="ru"`. Other languages are out of scope.

Why middleware rather than `pre_tool_call`: `pre_tool_call` is a policy hook. Hermes blocks the tool when it cannot start a callback's thread, while it suppresses a callback that hung once, and when a callback with the same `tool_call_id` is still running for another agent (`hermes_cli/plugins_dispatch.py:60`, `:197`, `:306`), so even an empty status callback could change a tool's outcome. Execution middleware has no such gate, and a failure in it is skipped. It also brings the call's result, so `post_tool_call` is not needed.

### Hermes' heartbeat

While a turn's draft is on screen, the elapsed time in it replaces Hermes' long-running heartbeat (owner decision 5). The adapter's `send` recognises a heartbeat by who sends it: a send carrying `_interim_send` that is awaited from Hermes' `_run_agent_notify_long_running` (`gateway.run_turn`), read from the calling frames before `send`'s first await. The text plays no part, so the `generic` phrase is recognised and a clarify explanation never is. Such a send to the very chat and topic of a live preview (no thread is the root chat, not any topic), whose last frame went out less than a draft's lifetime (30 s) ago, is not sent: `send` returns success without a message id, so the gateway has nothing to edit and tries again at the next beat, which is dropped the same way. Once the preview is gone, unusable (a group, a chat that streams by editing, Telegram refusing drafts) or not on screen (no frame got through, or a flood wait outlasted the draft), heartbeats go out as today (S4); a heartbeat already in the chat is then edited by Hermes as usual. The profile's `display.long_running_notifications` still turns them off everywhere.

The check depends on the name of a Hermes function, so slice 1 runs the real heartbeat through a gateway child with a short `HERMES_AGENT_NOTIFY_INTERVAL`, and the Hermes upgrade steps (README, Upgrading Hermes) gain the heartbeat among the contracts to diff.

### The headline

`telegram_status(text)` keeps its schema and its guards. It now sets the headline of the preview of the turn that calls it, found through the token in the tool's own context, so a late call from a turn whose preview a queued follow-up replaced sets nothing. Every run of whitespace, newlines included, becomes one space before the 120-character cap, and the tool returns the headline as set. The status is the headline, `<br>`, then the live state (owner decision 11), or the live state alone. Its description and the hint say what it is for: what the work is for, in the user's terms ("Проверяю доставку на твой адрес"); the plugin already shows what is running.

### The plan

A successful call of `todo_list` (or its alias `todo`) whose `todos` was a list, made outside a delegated child context (S10), carries the whole list after the write. On the loop, a result that is a valid list replaces the plan; anything else leaves the plan as it was; an empty list removes it. The plugin draws three items as a rich task list right after the `<tg-thinking>` block (owner decision 6):

- The items in Hermes' order (list position is priority; subtasks follow their parent). The focus is the `in_progress` item, else the first `pending` one, else the last item. The window is three consecutive items with the focus in the middle; at the start of the list it is the first three, at the end the last three. A list of three or fewer is shown whole.
- `completed` checked, `in_progress` unchecked and bold, `pending` unchecked, `cancelled` unchecked and struck through.
- Each item at most 80 characters, cut at a word with `…`; its Markdown is escaped, so it shows as written.
- In the plain draft (Telegram Desktop's guarded shapes, read over the line, the plan and the answer together, or a refused rich draft) the same three as text lines with Hermes' own markers (`tools/todo_tool.py`, `_STATUS_MARKERS`): `[x]` done, `[>]` current, `[ ]` pending, `[~]` dropped. The line and the plan take at most about 470 of the 4096 characters, so the answer keeps the rest.
- The plan lives beside `Preview.text`, never in it, so Stop's kept partial answer and the sealed parts are unchanged.
- The preview shows nothing more of the plan. For the whole of it the owner asks Lumi, who reads it with `todo_list`.

Plan items and the headline are text the agent wrote for the user of this private chat, like its answer; a merge can bring back items written in an earlier turn of the same chat. The rule that the preview shows no arguments, results or mail content is the plugin's rule for what it derives itself (S1). The hint and `telegram_status`' description ask the agent to write both as short steps in the user's terms, without commands, paths or quotes from mail or files.

`todo_list`'s own description already carries Lumi's plan rules (three or more steps, completed only when verified). The hint adds one sentence, information rather than instruction: in Telegram the user sees the current items of the `todo_list` in the preview.

### Frames

A change of state, headline or plan is shown by the next frame, at most one per second per preview, through one pending frame per preview; when a frame built after the latest change has already gone out (a stream frame, a refresh), the pending one is not sent. A frame shows the state as it is when it is built, so a tool that starts and ends between two frames may never be shown, and a plan written twice within a second shows its second version. A frame goes through the preview's existing fence (`showable` and its lock, `preview.py:214`, `:302`), so none lands after the final, after a Stop, or into a preview Telegram refused; a flood wait holds them all as today. Stream frames (`send_draft`) are unchanged and carry the current state.

Inside `<tg-thinking>` the headline and the live state are joined by `<br>`: in the live run iOS drew a `<br>` as a line break and a newline as a space (S14). A plain draft joins them with a newline.

After any message of the bot during the turn, the preview comes back under a new draft id. In the live run iOS showed nothing under the bot's approval card while the preview came back with the draft id that card had ended (S6), and showed every draft that came with a new one. A new id replaces the old draft rather than adding one ("the draft is replaced without animation", sendRichMessageDraft). A stream frame under a draft id a message ended keeps the new one; a Stop on any of the turn's drafts stops it.

## Slices

Each slice is one pull request, reviewed by the owner.

1. Live state, headline, plan and the heartbeat: S1 to S13, offline. `hermes_telegram/status.py`, changes to `preview.py`, `plugin.py` (the middleware and hooks), `tools.py` (the description of `telegram_status`), `hint.py`, the README's upgrade steps, and `checks/e2e/test_lifecycle.py` (row 6's check). The checks run Hermes' real middleware and hooks: through a gateway child with a fake model (a held tool, a deferred tool through `tool_call`, `todo_list` writes and reads, a heartbeat at a short interval, an approval), and in process for the cases a child cannot stage: calls ending out of order, a subagent, a queued follow-up, a turn moved into a new topic, an automatic resume, a cron run, two profiles each with the plugin, a failing middleware, a smart approval and two overlapping ones, a model error then a fallback, `todos` omitted, null, a list and rejected, and Stop and the final racing a pending frame.
   Built as planned, except: S5's effect is checked offline only, since a gateway at the pin retries the failures it can stage without `api_request_error` (above), and the five hooks' registration is checked instead (`checks/test_registration.py`); a deferred tool through `tool_call` is not held at the gateway, since Hermes unwraps it before the middleware sees it; two profiles each with the plugin, an automatic resume and a cron run are covered by the token rules (no token, another running event), not staged one by one.
2. Live acceptance: rows S1, S3, S4, S6, S8, S9, S13 and S14 in the acceptance kit (`acceptance/`), rows 6 and 8 of design.md amended there, and a failure scenario that writes a plan before its model request fails. Run by the owner on `vtadevbot`. Findings are recorded here.
   Live run 1, 2026-12-02, `vtadevbot`, the owner's iOS client, `claude-sonnet-5-5` (report outside Git, `acceptance-20261202-172816.md`):
   - S4, S9 passed; the owner confirmed both on iOS, the plan drawn as a task list.
   - S14: a newline inside `<tg-thinking>` showed as one line, a `<br>` as two. The owner chose two lines (decision 11).
   - S6 failed. iOS showed no preview under the approval card, though the record has `Жду подтверждения` sent right after the card and again 1 s later, under the draft id the card had ended. Fixed: the preview comes back under a new draft id (Frames; `checks/e2e/test_preview.py`). The plan was missing from that preview too: the model passed `todos` as a JSON string, which Hermes coerces before the tool runs, and the middleware read the string as no write. Fixed: the middleware decides with Hermes' own `coerce_tool_args`.
   - Row 6 failed one check of its own making: a 14 s sleep gives the time one frame, too few to see it grow; the row now sleeps 25 s. The rest passed, and the owner confirmed the recording.
   - S13 failed one check of its own making: three hundred numbers streamed in about 15 s, the turn ended before the owner could tap Stop, and the owner sent `s13` again; the row counted the first turn's answer. The second turn's Stop kept Stopped and the partial answer without the plan. The row now streams a thousand numbers and checks only after the tap.
   - Seen, not a check: while the model writes the answer, the line reads `Думаю...` with its time, frame by frame.
   Live run 2, 2026-12-02, the same setup with those fixes (`acceptance-20261202-181338.md`): rows 6, S6 and S13 passed, and the owner confirmed each on iOS. Under the approval card the record has `Жду подтверждения` with the plan under a new draft id right after the card, and the owner saw it there; row 6's headline stood on its own line above `Выполняю`, whose time grew past 10 s.
   Built as: row 6 amended (S1, S3, S8 and row 8), rows S4 (the gateway restarted with a 15 s heartbeat), S6 (with the plan under the approval prompt), S9 (with S13's final, and a read in a new turn), S13 (Stop while the answer grows under the plan) and S14 (two probe drafts the kit sends itself as the bot), and their dry run on a synthetic record (`checks/test_acceptance_kit.py`). Outstanding: the failure scenario. The kit's failure row breaks the model key before the turn starts, so no plan can be written first; a failure after the plan needs a fault in front of the model provider, which the kit does not have. Also not live: a rejected `todo_list` write and a write that clears a shown plan, both offline in `checks/e2e/test_status_preview.py`; and a cron report beside a plan, checked nowhere (slice 3's cron check runs without one).

## Decisions and open questions

Decided by the owner in chat, 2026-12-02:

1. The base status belongs to the plugin, not to the agent's memory or a skill ("если это сделать частью телеграмм плагина как то?").
2. The plan is shown ("его отображать тоже осмысленно"), combined with the status ("Да, оба варианта я думаю совместить надо").
3. This is a separate feature with its own document, `docs/design-status.md` ("Отдельный слайс, но только в docs/design-status.md отдельный документ").

Decided by the owner on this design, 2026-12-02:

4. The line is in Russian ("Да тут хотелось бы видеть это на русском языке"). The plugin speaks Russian whatever the profile's language, so no profile setting changes; the default becomes `Думаю...`, amending row 6.
5. The elapsed time is shown, and it replaces Hermes' "still working" messages: "важно что бы мы тогда убили бы вот эти временные сообщения в стилке "Recieving stream responce - 3m"".
6. The plan shows three items, the previous, the current and the next, with dropped items struck through: "Перечеркнутые да, и я бы сказал бы что мы вообще показываем только 3 пункта, прошлый текущий и следующий. Захочу весь план увидеть явно запрошу его".

Decided by the owner after the live run, 2026-12-02:

11. The headline and the live state go on two lines, joined by `<br>` ("Две строки через <br>"), after S14 showed iOS drawing a `<br>` as a break and a newline as a space.

Author's choices, open to the owner's review on the pull request:

7. Tool execution middleware as the source of the live state, and a turn token carried by context (Which turn an event belongs to).
8. A plan only after a write in this turn; a read shows none. A merge may bring back items of an earlier turn, shown as they were written.
9. The hint's sentence about the plan is information, not an instruction to keep one.
10. A refresh every 10 s, so the elapsed time moves (decision 5 asks for the time, not this cadence).

## Out of scope

Tool arguments, results or file names in what the plugin derives; Hermes' random status phrases; reasoning text; languages other than Russian; group chats and channels; a new tool or message; changes to Hermes. Under the Codex runtime, native items (commands, file changes, searches) bypass tool execution middleware and show no live state; the line then reads `Думаю...` with its time. The refusals of the `telegram_*` tools in a turn Hermes moved into a new topic (What exists today) are a separate fix.
