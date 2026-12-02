# Design: live status and plan in the preview

Status: draft for owner review, the owner's questions answered. Date: 2026-12-02. A feature of its own, next to the presentation design in [design.md](design.md), whose turn preview (slice 3) it extends. Not a Prism attempt.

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
<tg-thinking>Проверяю доставку на твой адрес · Работаю с сайтом · 12 с</tg-thinking>
- [x] Найти письмо
- [ ] **Проверить адрес**
- [ ] Показать точку

<the part of the answer not yet in the chat>
```

- The line is in Russian, whatever language the Hermes profile runs in.
- The live state (`Работаю с сайтом`) comes from the plugin: the tool running now, named by what it does, never by its arguments. Between tools it is the default, `Думаю...`. A failed model request says so, and a retry of it says that. While Hermes waits for the owner to answer an approval, the line says that.
- A state that has lasted 10 s or more shows how long (`12 с`, `3 мин 5 с`). This replaces Hermes' "still working" messages (`⏳ Работаю — 3 мин — receiving stream response`): while the preview is there, they are not sent.
- The headline (`Проверяю доставку на твой адрес`) is what the agent set with `telegram_status`, kept until it sets another or the turn ends. Without one, the line is the live state alone.
- The plan is three items of the agent's task list, when it wrote one in this turn: the previous, the current (bold) and the next. Done items are checked, dropped ones struck through. A simple question has no plan and shows none. The whole plan is something the owner asks Lumi for.
- When the final answer, a Stop or a failure ends the turn, the preview goes, and its status and plan with it, as today.

Nothing here sends a message, counts towards the turn's cap of extra messages, or appears in groups (which have no preview).

## Acceptance

Offline means the checks in `checks/` against the pinned Hermes and PTB with Telegram replaced by the Bot API stand-in. Live means `vtadevbot`, production Telegram, the owner's iOS client, a private chat. A passing test is not acceptance.

| Row | Behaviour | Proved by |
|---|---|---|
| S1 | While a tool runs and the agent has set no status, the line names the tool by what it does, in Russian, whatever the profile's language. Nothing the plugin derives on its own (the live state) contains an argument or a result of a call | Offline, live |
| S2 | A tool the agent reaches through Hermes' tool search (`tool_call`) is named as itself: one start, one matching end, nothing left running | Offline |
| S3 | When a tool ends, the next frame shows the tool still running, or `Думаю...` when none is. A state that lasts 10 s or more shows its elapsed time, and the time grows while it lasts | Offline, live |
| S4 | While Hermes' long-running heartbeat (`⏳ Работаю — N мин ...`) would go to a chat and topic with a live preview, it is not sent; in a chat without a preview (a group, a chat that streams by editing) it is sent as today | Offline, live |
| S5 | A failed model request shows `Модель ответила ошибкой`; a request Hermes then sends again shows `Повторяю запрос к модели`; a turn whose retries ran out ends as a failure, as today | Offline |
| S6 | While an approval prompt waits for the owner, the line says it waits for the owner's decision, until the last open approval is answered; an approval decided without the owner (smart approval) changes nothing | Offline, live |
| S7 | A tool of a subagent is shown as the subagent's (`Агент: Ищу в интернете`) | Offline |
| S8 | `telegram_status` sets the headline; the live state stays beside it and keeps changing; the headline lasts until the next call or the end of the turn | Offline, live |
| S9 | A `todo_list` write during the turn shows three items under the line, previous, current and next, and every later write updates them; a dropped item is struck through; a read, a rejected write or a turn that writes nothing shows no plan or leaves the shown one as it was; a write that clears the list removes it | Offline, live |
| S10 | A subagent's `todo_list` does not replace the plan of the turn | Offline |
| S11 | Status and plan change only the preview of the admitted human turn they belong to: not another chat, topic or profile, not a later turn of the same chat, and nothing from a cron run, an automatic resume or a profile that does not enable this plugin. No message is sent and the cap is untouched | Offline |
| S12 | The status callbacks do no I/O, take no lock, never raise and return at once; with the preview gone, stalled or refused, every tool call's outcome is what it is without them (the remaining risk is under The live state) | Offline |
| S13 | Rows 7 to 10 and 17 of design.md hold with a plan shown and a status change pending: the final, Stop and its kept partial answer, a failure, approvals | Offline, live |
| S14 | How iOS draws the line, the plan and their updates; and, on a separate two-line probe draft sent only by the acceptance kit, whether a line break inside `<tg-thinking>` shows as one | Live |

Row 6 of design.md ("Preview shows `Contemplating...`, then the status the agent set last") is amended by S1, S3 and S8: the default is `Думаю...`, the line changes without the agent, and the agent's status is a headline beside it (owner decision 4). Its check, `checks/e2e/test_lifecycle.py` `test_the_preview_reads_contemplating_then_the_status_the_agent_set_last`, which asserts the bare statuses in order, is replaced by one for S1, S3 and S8.

## What exists today

In this plugin (`hermes_telegram/preview.py`):

- `PreviewMixin` keeps one preview per private chat and topic, from `on_processing_start` to `on_processing_complete`, for a user the adapter admits. A frame is `<tg-thinking>status</tg-thinking>`, then the part of the answer not yet in the chat, sent with `sendRichMessageDraft`, or `sendMessageDraft` (4096 characters) where the rich draft is refused or guarded. It is sent again every 20 s (`REFRESH_SECS`, `preview.py:54`). A Stop sends the part of the answer not yet in the chat, from `Preview.text` (`preview.py:432`).
- The status is `DEFAULT_STATUS = "Contemplating..."` (`preview.py:51`) until `telegram_status` calls `set_preview_status` (`preview.py:396`). Status and frames die with the preview, so the end of a turn, a Stop and a failure already clear them.
- The hint tells the agent to "set it with telegram_status when you start a longer step" (`hermes_telegram/hint.py:20`).

In Hermes at the pin (`hermes-agent@28ef6e4`):

- Plugins subscribe to lifecycle hooks with `ctx.register_hook` (`hermes_cli/plugins_context.py:799`; names in `hermes_cli/plugins.py:113`). The ones used here:
  - `pre_tool_call` and `post_tool_call`: the tool's name, its arguments, `session_id`, `turn_id`, `tool_call_id`, and after the call its result and status (`hermes_cli/plugins.py:1149`, `model_tools.py:712`). A call a guardrail blocks still gets its terminal `post_tool_call` (`agent/tool_executor.py:658`).
  - `pre_api_request` with `api_call_count` and `retry_count` (`agent/turn_api_request.py:85`); `api_request_error` with `retry_count`, `max_retries` and `retryable` (`agent/api_request_hooks.py:163`). `retryable` is true even on the last invalid response, before Hermes gives up (`agent/turn_response_check.py:267`), so it does not promise a retry.
  - `on_human_input_request` and `on_human_input_resolved` with `kind` and a `request_id`; the gateway wraps every approval wait for a person in them, the resolved one in a `finally` (`tools/human_input_hooks.py:61`, `tools/approval_gateway_wait.py:265`). `pre_approval_request` is not that: smart approval fires it before asking a model, without a matching post for every verdict (`tools/approval_smart.py:234`).
- Observer hooks (`post_tool_call`, `pre_api_request`, `api_request_error`) run each callback on a daemon thread with a copy of the caller's context and a timeout (`hermes_cli/plugins_dispatch.py:42`, `:388`; with `plugins.hook_callback_timeout` at 0, on the caller's thread, `:204`). `on_human_input_*` are not in that set and run on the caller's thread, so a slow callback there would delay the approval prompt. Either way the gateway's session context (`gateway/session_context.py`: platform, chat, topic, profile, message id, and for a queued follow-up the turn event, `:117`) is readable, as it is in a tool.
- `pre_tool_call` runs the same way, but it is a policy hook: if Hermes cannot start the callback's thread, if the callback raises, times out (30 s by default), or was suppressed for 60 s after an earlier timeout, the tool is blocked (`hermes_cli/plugins_dispatch.py:60`, `:306`, `:412`). Hermes' own outbound webhooks register notify-only callbacks on the same hook (`agent/outbound_webhooks.py:1`).
- A valid `tool_call` through tool search is unwrapped while the agent parses it, so `pre_tool_call` and `post_tool_call` fire once, under the real tool's name (`agent/tool_executor.py:414`). A malformed bridge call or a connector batch keeps the wrapper name.
- Subagents run with a copy of the parent's context (`tools/delegate_tool_dispatch.py:188`), so their hooks see the parent's chat and turn, inside `delegated_child_context` (`agent/delegation_context.py:29`), which `is_delegated_child_context()` reads. A child's `session_id` may rotate with compaction, so it is not a reliable mark.
- Hermes names built-in tools by what they do, translated: `display.verb.<tool>` for the tools in `_TOOL_VERB_TOOLS` (`agent/display.py:531`); in Russian `Ищу в интернете`, `Читаю`, `Выполняю код`, `Делегирую` (`locales/ru.yaml:3432`). `get_tool_verb` (`agent/display.py:580`) reads them in the profile's language (`HERMES_LANGUAGE`, else the config, else English, `agent/i18n.py:232`) and only while a process-wide switch, `friendly_tool_labels`, is on, which each gateway turn sets from its own profile (`gateway/run_turn.py:835`). `t(key, lang=...)` reads a key in a given language (`agent/i18n.py:248`). Tools Lumi uses without such a verb include `browser_exec`, this plugin's `telegram_*` and MCP tools.
- `todo_list` is in the core tool set (`toolsets.py:21`): one list per agent, items `{id, content, status, parent?}` with `pending`, `in_progress`, `completed` or `cancelled`, kept across context compression. A read and a write return the same JSON, `{"todos", "revision", "summary"}`; a write that changes nothing keeps the revision (`tools/todo_tool.py:38`, `:210`). An item's `content` is the model's text, up to 4000 characters. It runs inline in the agent, which still emits `post_tool_call` with that result (`agent/inline_tool_executors.py:35`). Its description already tells the model to use it for three or more steps and to mark an item completed "only after the work is verified done".
- Hermes has its own live-status channel: an adapter with `supports_status_text` gets `set_status_text(chat_id, phrase)` on each `tool.started`, with the unwrapped name, and `None` on each end (`gateway/platforms/base.py:1787`, `gateway/run_turn_progress.py:280`, `gateway/run_turn.py:887`). It is non-vetoing. The phrase arrives finished, in the profile's language and shaped to follow a bot's name ("is searching the web…"); with `display.live_status: full`, the default, it includes the arguments' preview, with `verb` it does not, with `off` the channel is off. The target is a chat without its topic, and no call id or agent comes with it. Hermes' generic status phrases (`gateway/status_phrases.py:140`) are picked at random.
- Hermes' long-running heartbeat (`gateway/run_turn.py:1967`, `_run_agent_notify_long_running`): every 180 s of a turn (`agent.gateway_notify_interval`, `HERMES_AGENT_NOTIFY_INTERVAL`) the gateway sends `gateway.progress.working_heartbeat` to the chat, in Russian `⏳ Работаю — {minutes} мин{detail}` (`locales/ru.yaml:858`), the detail being the iteration count and the agent's current tool or last activity, such as `receiving stream response` (`agent/chat_completion_helpers.py:2792`). Later beats edit that message. It goes through the adapter's `send` with the `_interim_send` marker (`gateway/run.py:473`), which approvals, clarify texts and other mid-turn notices carry too, so the marker alone does not tell it apart. `display.long_running_notifications: off` turns it off for a platform, groups included; `generic` swaps the text for a random phrase.
- Under the Codex runtime, the model's native command, file and search items reach the gateway's progress callbacks, not the plugin's tool hooks (`agent/codex_runtime.py:414`).

From core.telegram.org/bots/api, read 2026-12-02: `<tg-thinking>` is allowed only in `sendRichMessageDraft` and is "a block with a "Thinking…" placeholder" (RichBlockThinking). Its `text` is inline rich text, not blocks, so a list cannot go inside it; whether a line break inside it is shown is not documented. A draft is "a temporary 30-second preview". No rate limit for drafts is documented.

## Design

### The live state

A module `hermes_telegram/status.py` registers callbacks for `pre_tool_call`, `post_tool_call`, `pre_api_request`, `api_request_error`, `on_human_input_request` and `on_human_input_resolved`. Each one:

1. Reads the gateway's session context: platform, cron flag, chat, topic, profile, the turn's message id (the bound turn event's, for a queued follow-up, else the session's) and `is_delegated_child_context()`. It goes no further unless the platform is Telegram, the turn is no cron run, and a chat and a message id are named.
2. Takes from the hook's fields only the tool's name, the call's identity (`session_id`, `turn_id`, `tool_call_id`), the human input's `kind` and `request_id`, and `retry_count`. Never an argument or a result, except `todo_list`'s (The plan); never an approval's prompt text.
3. Hands that to the gateway loop with `call_soon_threadsafe` and returns `None`. No I/O, no lock, no wait, no lookup of labels or config; every exception is caught and logged. The work on the caller's thread is a few reads and one handoff (S12).

On the loop, the event goes to the live preview of that chat and topic, and only if its message id and profile are the preview's: the preview keeps the message id and the profile of the admitted human turn that opened it. Anything else is dropped (S11): an automatic resume or other background run has no message id, a later turn has another, a subagent left over from an earlier turn carries that turn's. A profile that does not enable this plugin has no callbacks in its plugin manager (hook delivery goes through the active home's, `hermes_cli/plugins.py:835`), so its preview keeps its default line; slice 1 checks that with the shared bot, which is how the deployment routes `family`, and with a separate one.

The state of a preview:

- Running calls, keyed by `(session_id, turn_id, tool_call_id)`. `pre_tool_call` adds one, `post_tool_call` removes it. A call without an id is counted, and the first end without an id removes the oldest one; when the count cannot be trusted (more ends than starts), the line falls back to the default. The line names the latest call still running; with more, it adds how many (`Ищу в интернете и ещё 2`). `telegram_status` and `todo_list` add nothing: they change the headline and the plan. A call a guardrail blocks after `pre_tool_call` shows until its terminal `post_tool_call`, at most one frame.
- A tool's label, built on the loop: Hermes' own verb in Russian when it has one (`t("display.verb.<tool>", lang="ru")` for the tools in `_TOOL_VERB_TOOLS`, read directly, so neither the profile's language nor the process-wide `friendly_tool_labels` changes it); else the plugin's table, in labels true whatever the arguments (`browser_exec`: `Работаю с сайтом`; `telegram_send`: `Отправляю в чат`; `tool_search`, `tool_describe`: `Ищу инструмент`); else `Использую инструмент`. Tool names the plugin does not know are not shown.
- A call made inside a delegated child context is shown with the prefix `Агент:` (S7).
- `api_request_error`: `Модель ответила ошибкой`. A `pre_api_request` with `retry_count` above 0 after it: `Повторяю запрос к модели`. Both last until a tool starts, a stream frame arrives, or the next request succeeds (S5).
- `on_human_input_request` of kind `approval`: `Жду твоего решения`, until every open approval request of the turn has its `on_human_input_resolved`. Only the request ids are kept (S6).
- With nothing running, the line is `Думаю...` (S3). That is also the honest "waiting for the model": the agent is between tools.
- The time of the current state: from when it began. From 10 s on, the line ends with it (`12 с`, `1 мин 5 с`). The keep-alive frame comes every 10 s instead of 20, so the time moves while it is shown.

Every phrase is Russian (owner decision 4): the plugin's own, `DEFAULT_STATUS` included, and Hermes' verbs read with `lang="ru"`. Other languages are out of scope.

Where the state comes from is a trade-off. `pre_tool_call` names the call with its id, its agent and its turn, which this design needs to tell parallel calls, subagents and turns apart. It is also a policy hook: a status callback that does no work cannot block a tool by itself, but Hermes blocks the tool when it cannot start the callback's thread at all, or when a callback of this plugin hung once and is being suppressed. Those are the same conditions under which every other `pre_tool_call` observer, Hermes' outbound webhooks included, blocks tools. The non-vetoing alternative, Hermes' `set_status_text` channel, carries a finished phrase in the profile's language with the arguments in it by default, and no topic, call or agent, so it can serve none of S1, S7, S11 or a count of parallel calls. This design takes `pre_tool_call`, says so in the plugin's README, and tests that a stalled or absent preview leaves every tool's outcome as it was (S12).

### Hermes' heartbeat

While a turn's preview is live, the elapsed time in it replaces Hermes' long-running heartbeat (owner decision 5). The adapter's `send` recognises a heartbeat by its text: it starts with the part of `gateway.progress.working_heartbeat` before `{minutes}`, in the profile's language (Hermes renders it with `t` in that language), and it carries `_interim_send`. Such a send to a chat and topic with a live preview is not sent: `send` returns success without a message id, so the gateway has nothing to edit and tries again at the next beat, which is dropped the same way. Once the preview is gone or unusable (a group, a chat that streams by editing, Telegram refusing drafts), heartbeats go out as today (S4). The profile's `display.long_running_notifications` still turns them off everywhere; in `generic` mode the text is random, cannot be recognised, and goes out.

The text match depends on Hermes' template, so slice 1 pins it with a check that renders the template at the pin, and the Hermes upgrade steps (README, Upgrading Hermes) gain the heartbeat among the contracts to diff.

### The headline

`telegram_status(text)` keeps its schema and its guards. It now sets the preview's headline. The line is `<headline> · <live state>`, or the live state alone. Its description and the hint say what it is for: what the work is for, in the user's terms ("Проверяю доставку на твой адрес"); the plugin already shows what is running. The headline is capped at 120 characters as today; the whole line at 200.

### The plan

A successful `post_tool_call` of `todo_list` (or its alias `todo`) whose arguments contain `todos`, outside a delegated child context (S10), carries the whole list after the write. The plugin keeps those items, by `revision`, and draws three of them as a rich task list right after the `<tg-thinking>` block (owner decision 6). A read, a rejected write or a result that is no valid list leaves the shown plan as it was; a write that leaves the list empty removes it. Only whether `todos` was given is read from the arguments.

- The items in Hermes' order (list position is priority; subtasks follow their parent). The window is the `in_progress` item with the item before it and the item after it. Without an `in_progress` item, it centres on the first `pending` one; with neither, it shows the last three. A list of three or fewer is shown whole.
- `completed` checked, `in_progress` unchecked and bold, `pending` unchecked, `cancelled` struck through.
- Each item at most 80 characters, cut at a word with `…`; its Markdown is escaped, so it shows as written.
- In the plain draft (Telegram Desktop's guarded shapes, or a refused rich draft) the same three as text lines, `[x]` and `[ ]`, and the answer keeps at least 3500 of the 4096 characters.
- The plan lives beside `Preview.text`, never in it, so Stop's kept partial answer and the sealed parts are unchanged.
- The preview shows nothing more of the plan. For the whole of it the owner asks Lumi, who reads it with `todo_list`.

Plan items and the headline are text the agent writes for the user, like its answer; the rule that the preview shows no arguments, results or mail content is the plugin's rule for what it derives itself (S1). The hint and `telegram_status`' description ask the agent to write both as short steps in the user's terms, without commands, paths or quotes from mail or files.

`todo_list`'s own description already carries Lumi's plan rules (three or more steps, completed only when verified). The hint adds one sentence, information rather than instruction: in Telegram the user sees the current items of the `todo_list` in the preview.

### Frames

A change of state, headline or plan is shown by the next frame, at most one per second per preview. A frame shows the state as it is when it is built, so a tool that starts and ends between two frames may never be shown, and a plan written twice within a second shows its second version. A frame goes through the preview's existing fence (`showable` and its lock, `preview.py:214`, `:302`), so none lands after the final, after a Stop, or into a preview Telegram refused; a flood wait holds them all as today. Stream frames (`send_draft`) are unchanged and carry the current state.

The line stays one line inside `<tg-thinking>`, because a line break there is not documented. The acceptance kit sends a separate two-line probe draft (S14); if iOS draws the break, the owner may choose two lines for headline and live state.

## Slices

Each slice is one pull request to `main`, reviewed by the owner.

1. Live state, headline, plan and the heartbeat: S1 to S13, offline. `hermes_telegram/status.py`, changes to `preview.py`, `tools.py` (the description of `telegram_status`), `hint.py`, `plugin.py` (registering the hooks) and `checks/e2e/test_lifecycle.py` (row 6's check). The checks fire Hermes' real hooks through its plugin loading, with a fake model that calls tools, a deferred tool through `tool_call`, `todo_list` (write, read, no-op write, clear, rejected write) and a subagent, and read the frames from the Bot API stand-in. They include a queued follow-up and an automatic resume in the same topic, a cron run, a parent and a child call with the same `tool_call_id`, a held tool and a fast burst, an approval decided by smart approval and two overlapping ones, a heartbeat with and without a preview, and Stop and the final racing a pending frame.
2. Live acceptance: rows S1, S3, S4, S6, S8, S9, S13 and S14 in the acceptance kit (`acceptance/`), run by the owner on `vtadevbot`. Findings are recorded here.

## Decisions and open questions

Decided by the owner in chat, 2026-12-02:

1. The base status belongs to the plugin, not to the agent's memory or a skill ("если это сделать частью телеграмм плагина как то?").
2. The plan is shown ("его отображать тоже осмысленно"), combined with the status ("Да, оба варианта я думаю совместить надо").
3. This is a separate feature with its own document, `docs/design-status.md` ("Отдельный слайс, но только в docs/design-status.md отдельный документ").

Decided by the owner on this design, 2026-12-02:

4. The line is in Russian ("Да тут хотелось бы видеть это на русском языке"). The plugin speaks Russian whatever the profile's language, so no profile setting changes; the default becomes `Думаю...`, amending row 6.
5. The elapsed time is shown, and it replaces Hermes' "still working" messages: "важно что бы мы тогда убили бы вот эти временные сообщения в стилке "Recieving stream responce - 3m"".
6. The plan shows three items, the previous, the current and the next, with dropped items struck through: "Перечеркнутые да, и я бы сказал бы что мы вообще показываем только 3 пункта, прошлый текущий и следующий. Захочу весь план увидеть явно запрошу его".

Author's choices, open to the owner's review on the pull request:

7. `pre_tool_call` as the source of the live state, with its risk (The live state).
8. A plan only after a write in this turn; a read shows none.
9. The hint's sentence about the plan is information, not an instruction to keep one.

## Out of scope

Tool arguments, results or file names in what the plugin derives; Hermes' random status phrases; reasoning text; languages other than Russian; group chats and channels; a new tool or message; changes to Hermes. Under the Codex runtime, native items (commands, file changes, searches) show no live state, since they bypass the plugin's tool hooks; the line then reads `Думаю...` with its time. The refusals of the `telegram_*` tools as "background" turns (`hermes_telegram/turn.py:77`, `:203`) are a separate problem whose cause needs the host's logs.
