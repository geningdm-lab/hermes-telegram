# Design: live status and plan in the preview

Status: draft for owner review. Date: 2026-12-02. A feature of its own, next to the presentation design in [design.md](design.md), whose turn preview (slice 3) it extends. Not a Prism attempt.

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

- The live state (`Работаю с сайтом`) comes from the plugin: the tool running now, named by what it does, never by its arguments. Between tools it is the default line (`Contemplating...` today). A model request that failed and is retried says so. While Hermes waits for the owner's approval, it says that.
- A state that has lasted 10 s or more shows how long (`12 с`).
- The headline (`Проверяю доставку на твой адрес`) is what the agent set with `telegram_status`, kept until it sets another or the turn ends. Without one, the line is the live state alone.
- The plan is the agent's task list for this turn, when it keeps one: done items checked, the current one in bold, the rest unchecked. A simple question has no plan and shows none.
- When the final answer, a Stop or a failure ends the turn, the preview goes, and its status and plan with it, as today.

Nothing here sends a message, counts towards the turn's cap of extra messages, or appears in groups (which have no preview).

## Acceptance

Offline means the checks in `checks/` against the pinned Hermes and PTB with Telegram replaced by the Bot API stand-in. Live means `vtadevbot`, production Telegram, the owner's iOS client, a private chat. A passing test is not acceptance.

| Row | Behaviour | Proved by |
|---|---|---|
| S1 | While a tool runs and the agent has set no status, the line names the tool by what it does; no argument of the call appears in any frame | Offline, live |
| S2 | A tool the agent reaches through Hermes' tool search (`tool_call`) is named as itself, not as `tool_call` | Offline |
| S3 | When the tool ends, the next frame shows the default line; a state that lasts 10 s or more shows its elapsed time, and the time grows while it lasts | Offline, live |
| S4 | A model request that failed and is retried shows that it is retried, with the attempt and the limit when Hermes gives them | Offline |
| S5 | While an approval prompt waits for the owner, the line says it waits for the owner's decision; after the answer it follows the tool again | Offline, live |
| S6 | A tool of a subagent is shown as the subagent's (`Агент: Ищу в интернете`) | Offline |
| S7 | `telegram_status` sets the headline; the live state stays beside it and keeps changing; the headline lasts until the next call or the end of the turn | Offline, live |
| S8 | The agent's `todo_list` written during the turn is shown under the line and follows every later write; the turn that writes none shows no plan | Offline, live |
| S9 | A subagent's `todo_list` does not replace the plan of the turn | Offline |
| S10 | Status and plan change only the preview of the turn's own chat and topic; no message is sent and the cap is untouched | Offline |
| S11 | The status code never blocks or delays a tool: an error inside it is logged and the tool runs | Offline |
| S12 | Rows 6 to 10 and 17 of design.md hold: the final, Stop, a failure and approvals behave as before | Offline (the slice 3 checks), live |
| S13 | How iOS draws the line, the plan and their updates; whether a line break inside `<tg-thinking>` shows as one | Live |

Row 6 of design.md ("Preview shows `Contemplating...`, then the status the agent set last") is amended by S1, S3 and S7: the line now changes without the agent, and the agent's status is a headline beside it. Whether the default text changes is open question 1.

## What exists today

In this plugin (`hermes_telegram/preview.py`):

- `PreviewMixin` keeps one preview per private chat and topic, from `on_processing_start` to `on_processing_complete`, for a user the adapter admits. A frame is `<tg-thinking>status</tg-thinking>`, then the part of the answer not yet in the chat, sent with `sendRichMessageDraft`, or `sendMessageDraft` where the rich draft is refused or guarded. It is sent again every 20 s (`REFRESH_SECS`, `preview.py:54`).
- The status is `DEFAULT_STATUS = "Contemplating..."` (`preview.py:51`) until `telegram_status` calls `set_preview_status` (`preview.py:396`). Status and frames die with the preview, so the end of a turn, a Stop and a failure already clear them.
- The hint tells the agent to "set it with telegram_status when you start a longer step" (`hermes_telegram/hint.py:20`).

In Hermes at the pin (`hermes-agent@28ef6e4`):

- Plugins subscribe to lifecycle hooks with `ctx.register_hook` (`hermes_cli/plugins_context.py:799`; names in `hermes_cli/plugins.py:113`). Among them: `pre_tool_call` and `post_tool_call` with the tool's name, arguments, `session_id`, `tool_call_id` and, after the call, its result and status (`hermes_cli/plugins.py:1149`, `model_tools.py:712`); `api_request_error` with `retry_count`, `max_retries` and `retryable` (`agent/api_request_hooks.py:163`); `pre_approval_request` and `post_approval_response` (`tools/approval_context.py:54`); `subagent_start` with `parent_session_id` and `child_session_id` (`tools/delegate_tool.py:398`).
- `post_tool_call` and the other observer hooks run each callback on a daemon thread with a copy of the caller's context and a timeout (`hermes_cli/plugins_dispatch.py:42`, `:388`; with `plugins.hook_callback_timeout` at 0 they run on the caller's thread, `:204`), so the gateway's session context (`gateway/session_context.py`: platform, chat, topic, message id) is readable there, as it is in a tool. `pre_tool_call` runs the same way but is a policy hook: a callback that raises or times out blocks the tool (`hermes_cli/plugins_dispatch.py:60`).
- A tool reached through tool search fires `pre_tool_call` twice: once as `tool_call` (`agent/tool_executor.py:670`), then, unwrapped, under its own name (`model_tools.py:954`: "tool_call is unwrapped so every downstream hook ... sees the real tool name").
- Subagents run with a copy of the parent's context (`tools/delegate_tool_dispatch.py:188`), so their hooks see the parent's chat; their `session_id` is the child's, announced by `subagent_start` before the child runs.
- Hermes names built-in tools by what they do, translated: `get_tool_verb` (`agent/display.py:580`) for the tools in `_TOOL_VERB_TOOLS` (`agent/display.py:531`), unless the profile sets `display.friendly_tool_labels` off; in Russian `Ищу в интернете`, `Читаю`, `Выполняю код`, `Делегирую` (`locales/ru.yaml:3432`). The language is `HERMES_LANGUAGE`, else the profile's config, else English (`agent/i18n.py:232`). Tools Lumi uses without such a name include `browser_exec`, this plugin's `telegram_*` and MCP tools.
- `todo_list` is in the core tool set (`toolsets.py:21`): one list per agent, items `{id, content, status, parent?}` with `pending`, `in_progress`, `completed` or `cancelled`, kept across context compression. Its result is the whole list as JSON, `{"todos", "revision", "summary"}` (`tools/todo_tool.py:210`). It runs inline in the agent, which still emits `post_tool_call` with that result (`agent/inline_tool_executors.py:35`). Its description already tells the model to use it for three or more steps and to mark an item completed "only after the work is verified done".
- Hermes has its own live-status channel: an adapter with `supports_status_text` gets `set_status_text(chat_id, phrase)` on each tool start and `None` on each end (`gateway/platforms/base.py:1787`, `gateway/run_turn_progress.py:280`, `gateway/run_turn.py:887`). It is built for Slack: the phrase arrives finished ("is searching the web..."), a tool reached through tool search arrives as `tool_call`, and the target is a chat without its topic. This design does not use it. Hermes' generic status phrases (`gateway/status_phrases.py:140`) are picked at random, so they are not used either.

From core.telegram.org/bots/api, read 2026-12-02: `<tg-thinking>` is allowed only in `sendRichMessageDraft` and is "a block with a "Thinking…" placeholder" (RichBlockThinking). Its `text` is inline rich text, not blocks, so a list cannot go inside it; whether a line break inside it is shown is not documented. A draft is "a temporary 30-second preview". No rate limit for drafts is documented.

## Design

### The live state

A module `hermes_telegram/status.py` registers callbacks for `pre_tool_call`, `post_tool_call`, `api_request_error`, `pre_approval_request`, `post_approval_response` and `subagent_start`. Each one:

1. Reads the gateway's session context. It acts only when the platform is Telegram, the turn is no cron run, and a chat is named.
2. Builds the new state from the hook's fields: never from the tool's arguments or result, except `todo_list`'s result (The plan).
3. Hands the change to the gateway loop with `call_soon_threadsafe` and returns `None` at once. It never awaits Telegram, never waits for a lock, and catches every exception, logging it. On `pre_tool_call` a raise or a hang would block the tool (S11).

On the loop, the change goes to the preview of the context's chat and topic, if there is a live one. When the context names a message id, it must be the preview's, so a subagent left over from an earlier turn cannot write into this one. A chat without a preview (a group, a closed turn, a topic that takes no drafts) ignores it.

The state of a preview:

- Running tools, by `tool_call_id`. `pre_tool_call` adds one, `post_tool_call` removes it. The line names the latest that is still running; with more than one, it adds the count (`Ищу в интернете и ещё 2`). A `tool_call` bridge call adds nothing, since its unwrapped call follows (S2); `tool_search` and `tool_describe` read `Ищу инструмент`. `telegram_status` and `todo_list` add nothing: they change the headline and the plan.
- A tool's name: Hermes' `get_tool_verb` when it has one, else the plugin's table (`browser_exec`: `Работаю с сайтом`; `telegram_send`: `Отправляю файл`; and so on for this plugin's tools), else `Использую <tool name>`. Tool names are not secret; arguments never appear (S1).
- A tool of a subagent: a call whose `session_id` is one `subagent_start` announced for this preview's turn is shown with the prefix `Агент:` (S6).
- `api_request_error` with `retryable`: `Модель не ответила, пробую снова (2 из 3)` until the next tool starts or the stream sends a frame (S4).
- `pre_approval_request`: `Жду твоего решения` until `post_approval_response` (S5).
- With nothing running, the line is the default (S3). That is also the honest "waiting for the model": the agent is between tools.
- The time of the current state: from when it began. From 10 s on, the line ends with it (`12 с`, `1 мин 5 с`). The keep-alive frame comes every 10 s instead of 20, so the time moves while it is shown.

All plugin phrases come in English and Russian and follow Hermes' language, as Hermes' own verbs do (open question 1).

### The headline

`telegram_status(text)` keeps its schema and its guards. It now sets the preview's headline. The line is `<headline> · <live state>`, or the live state alone. Its description and the hint say what it is for: what the work is for, in the user's terms ("Проверяю доставку на твой адрес"); the plugin already shows what is running. The headline is capped at 120 characters as today; the whole line at 200.

### The plan

`post_tool_call` of `todo_list` (or its alias `todo`) from the turn's own agent, not a subagent (S9), carries the whole list. The plugin keeps the items of the latest result, by `revision`, and draws them as a rich task list right after the `<tg-thinking>` block:

- Top-level items only; at most 8. With more, the completed ones fold into one checked line (`Сделано: 5`).
- `completed` checked, `in_progress` unchecked and bold, `pending` unchecked, `cancelled` struck through (open question 3).
- In the plain draft (Telegram Desktop's guarded shapes, or a refused rich draft) the same list as text lines, `[x]` and `[ ]`.

A plan appears only after the agent wrote or read its list during this turn, so a list left from an earlier turn does not show by itself. The plugin keeps no copy past the turn.

Lumi's plan rules are mostly in `todo_list`'s own description already. The hint adds one sentence: in Telegram the user sees this list in the preview, so keep one for work of three or more steps, update it as steps finish, and keep none for a simple question.

### Frames

A change of state, headline or plan sends a frame, at most one per second per preview; changes inside that second go out together, the latest winning. A frame Telegram refuses or rate-limits is handled as today: the next frame shows the state, a flood wait holds them all. Stream frames (`send_draft`) are unchanged and carry the current state.

The line stays one line inside `<tg-thinking>`, because a line break there is not documented. If live acceptance (S13) shows that one is drawn, the headline and the live state may go on two lines.

## Slices

Each slice is one pull request to `main`, reviewed by the owner.

1. Live state, headline and plan: S1 to S12, offline. `hermes_telegram/status.py`, changes to `preview.py`, `tools.py` (the description of `telegram_status`), `hint.py` and `plugin.py` (registering the hooks). The checks fire Hermes' real hooks through its plugin loading, with a fake model that calls tools, `tool_call`, `todo_list` and a subagent, and read the frames from the Bot API stand-in.
2. Live acceptance: rows S1, S3, S5, S7, S8, S12 and S13 in the acceptance kit (`acceptance/`), run by the owner on `vtadevbot`. Findings are recorded here.

## Decisions and open questions

Decided by the owner in chat, 2026-12-02:

1. The base status belongs to the plugin, not to the agent's memory or a skill ("если это сделать частью телеграмм плагина как то?").
2. The plan is shown ("его отображать тоже осмысленно"), combined with the status ("Да, оба варианта я думаю совместить надо").
3. This is a separate feature with its own document, `docs/design-status.md` ("Отдельный слайс, но только в docs/design-status.md отдельный документ").

Open, for the owner:

1. Language. Hermes' verbs and the plugin's phrases follow Hermes' language for the profile. If Lumi's profile runs in English, the line is English (`Searching the web`) while she writes Russian. Either the profile sets Russian (`HERMES_LANGUAGE=ru` or the config, a homelab change), or the plugin always speaks Russian. The default text follows the same choice: `Contemplating...` in English, `Думаю...` in Russian, which changes row 6's wording.
2. The elapsed time from 10 s on (`Думаю · 40 с`). It shows that the turn is alive without inventing progress, and costs a frame every 10 s instead of 20.
3. Cancelled plan items: struck through, so the owner sees that the plan changed, or hidden, so the list stays short.

Open, technical:

4. Under `multiplex_profiles`, whether the hooks fire for a turn of a profile that does not enable this plugin (`family`). If they do not, that preview keeps its default line; if they do, it gets the same status. Slice 1 checks which, and either keeps profile boundaries as they are.

## Out of scope

Tool arguments, results or file names in the preview; Hermes' random status phrases; reasoning text; group chats and channels; a new tool or message; changes to Hermes. The refusals of the `telegram_*` tools as "background" turns (`hermes_telegram/turn.py:77`, `:203`) are a separate problem whose cause needs the host's logs: the status here does not depend on the message id those checks read.
