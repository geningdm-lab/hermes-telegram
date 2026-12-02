# Design: subagent card

Status: draft for owner review; every open question answered. Date: 2026-12-02. A feature of its own, next to the presentation design in [design.md](design.md) and the [Business inbox](business-inbox.md).

## Why

When Lumi hands work to subagents with `delegate_task`, the owner sees nothing in Telegram between Lumi's short "started in the background" answer and the turn in which the results come back. Asked in chat on 2026-12-02 whether Telegram offers something convenient for showing subagents, Lumi proposed one editable card per task with buttons, updated from runtime events without an extra model call, and argued that it must not depend on a skill:

> Скилл снова оставит отображение зависимым от того, вспомнила ли я выполнить нужные действия. [...] даже если я вызвала delegate_task напрямую, карточка должна появиться сама.

The owner accepted that direction after it was checked against Hermes ("Звучит норм") and added a requirement:

> И еще давай добавим автоматом пины карточки на время активности сабагента

## What the owner sees

- When Lumi starts subagents in a turn of a private chat, one card message appears in that chat and topic. It has one row per subagent: what it was asked to do, its state, and for a running one what it is doing now (the current tool, the number of model calls, how long ago it last did something). This holds for the owner's own turns and for the turns Hermes starts in that chat itself, such as the one that brings earlier subagents' results.
- A subagent is on exactly one card. When Lumi continues a finished subagent later, or Hermes resumes one after a restart or a rate limit, its row on its first card runs again; no other card shows it.
- The card is edited in place as subagents start, work and end; it never adds messages. It keeps changing after Lumi's answer while background subagents run.
- While at least one of its subagents runs, the card is pinned in the chat, without a notification. When the last one ends, the bot unpins it; when one of them runs again, the bot pins it again. The line Telegram adds to the chat for the pin is deleted by the bot. Pins the bot did not make are left alone.
- A row's details (the full task, the role, the current tool, the running time) are in a block the owner opens and closes in the client. Opening it sends nothing to the bot.
- A Stop button under the card stops all of its running subagents; with several running, each also has a Stop of its own (slice 2).
- When a subagent ends, its row shows how: done, failed, stopped, stalled, or never started. "Done" means the subagent returned a result. What Lumi makes of it comes, as today, as her own message in the turn Hermes starts with the results.
- To ask about or act on one subagent, the owner replies to the card. Lumi gets the card as it reads at that moment, with each subagent's id, and works out which one is meant.
- The card speaks the profile's language, as Hermes' own messages do.
- No card in groups, channels, scheduled runs or other surfaces.

A mock-up of the shape, in English:

```
Subagents: 2 running, 1 done
[+] working  Find sources on X                (web_search, 7 calls, 3 s ago)
[+] working  Read the attached documents      (read_file, 4 calls, 12 s ago)
[+] done     Check the figures
[Stop all] [Stop: Find sources] [Stop: Read the documents]
```

## Acceptance

Live, as for the presentation rows: `vtadevbot`, production Telegram, the owner's iOS client, the private chat. A passing test is not acceptance.

| Row | Behaviour | Slice |
|---|---|---|
| S1 | Lumi starts 2 to 3 subagents in the background: one card appears in the turn's chat and topic, one row per subagent, and the rows change state with no new message | 1 |
| S2 | The card keeps changing after Lumi's answer until every row is final, and each final state matches how that subagent ended (done, failed, stopped, stalled) | 1 |
| S3 | The card is pinned from its first subagent's start to its last one's end, with no notification; the pin's line in the chat is gone (or, where Telegram refuses its deletion, stays); a message the owner pinned before is still pinned afterwards | 1 |
| S4 | With `delegation.gateway_mode: inline` the card works during the turn and the preview (design.md, row 6) is still shown | 1 |
| S5 | A gateway restart while subagents run leaves the card in a final state and not pinned | 1 |
| S6 | A row's details open and close in the client; nothing reaches the bot | 1 |
| S7 | Stop all: the card shows the running rows as stopping at once; each ends as stopped; Lumi gets the interrupted results as Hermes delivers them | 2 |
| S8 | Stop on one row stops that subagent only | 2 |
| S9 | A second tap on Stop, a tap on a card whose subagents all ended, or a tap by a user the bot does not admit changes nothing and gets a short notice | 2 |
| S10 | A reply to the card reaches Lumi with the card's text as it read at that moment, each row's subagent id included | 1 |
| S11 | With the profile's language set to Russian the card is in Russian, with English in English | 1 |
| S12 | In the turn Hermes starts with the results, Lumi starts a new subagent: a second card shows it, pinned. Lumi continues one of the first card's subagents: that row on the first card runs again, the first card is pinned again, and no other card shows it | 1 |

The live run also records what the docs leave open (What Telegram offers): whether Telegram lets the bot delete the pin's line, where a pin shows in a private chat's topic, and whether an edit of the card closes a details block the owner opened.

## What exists today

Verified in `hermes-agent@28ef6e4`:

- `delegate_task` builds every child on the parent agent's thread (`tools/delegate_tool.py:723`), then either runs them inside the turn ("inline") or hands them to the background pool and returns a handle at once (`tools/delegate_tool_dispatch.py:544-552`). Under the default `delegation.gateway_mode: auto`, a messaging platform whose interim assistant messages are on runs them in the background (`tools/delegate_tool_config.py:120-134`). This plugin registers display tier `high`, which has them on (`gateway/display_config.py:42-45`), and homelab sets no `delegation` option, so Lumi's delegations in Telegram run in the background today. A full background pool runs the batch inline instead (`tools/delegate_tool_dispatch.py:519-526`).
- `subagent_start` fires once per child as it is built, synchronously on the parent's thread (`tools/delegate_tool.py:394-402`; Hermes bounds only the hooks it lists, `hermes_cli/plugins_dispatch.py:26-49`). Its arguments: `parent_session_id`, `parent_turn_id`, `parent_subagent_id`, `child_session_id`, `child_subagent_id`, `child_role`, `child_goal`. It runs inside the `delegate_task` call, so Hermes' session context names the turn's platform, chat, topic, profile and message, as it does for this plugin's tools (`hermes_telegram/turn.py`, `Turn.current`).
- `subagent_stop` fires once per child when its unit is finalized, which is after every child of the unit has ended, on the thread that ran the unit (`tools/delegate_tool_results.py:361-391,431`; `hermes_cli/plugins_dispatch.py:62`). Its arguments: `parent_session_id`, `parent_turn_id`, `child_session_id`, `child_role`, `child_summary`, `child_status`, `tool_call_history`, `duration_ms`. It has no `child_subagent_id`; `child_session_id` joins it to `subagent_start`.
- `subagent_stop` does not fire when the stall monitor force-finalizes a background unit (`tools/async_delegation.py:1248`), when a unit's worker raises (`:876`), when a unit is cancelled before it starts (`:891`), or for children released unstarted because a detached-only batch could not detach (`tools/delegate_tool_dispatch.py:536-541`). In the last case `subagent_start` has fired already.
- Live state is in two registries of the gateway process. `tools.delegate_tool_registry.list_active_subagents()` lists running children by `subagent_id` with `delegation_id`, `goal`, `status`, `started_at`, `tool_count` and `last_tool` (`tools/delegate_tool_registry.py:215`; the record at `tools/delegate_tool_child_run.py:439-451`, `last_tool` at `tools/delegate_tool_progress.py:439`). A child is listed from the moment it starts running, not from when it is built. `tools.async_delegation.list_async_delegations()` lists background units with their `status`, `seconds_since_progress` and the activity of each child (`tools/async_delegation.py:1281`); `get_durable_delegation` reads a unit's stored record (`:639`). `/agents` prints both, on request only (`gateway/slash_commands_status.py:503-553`).
- Stopping: `interrupt_subagent(subagent_id)` stops one child at its next step (`tools/delegate_tool_registry.py:133`); a background unit whose children stopped completes as interrupted, and its result comes back as a new turn. `/stop` stops the session's background units only when no turn of the session is running (`gateway/slash_commands.py:482-487`); during a turn it stops the turn, and background units ignore the parent's interrupt (`tools/delegate_tool_dispatch.py:143`).
- A background unit's result comes back as an internal event in the same session (`gateway/wake.py:160`), whose metadata names no delegation.
- Children's progress events reach a platform only during the parent's turn (`gateway/run_turn_progress.py:222`), and this plugin turns tool progress off (`display_overrides`, `hermes_telegram/plugin.py`). After the turn nothing about a background subagent reaches the chat until its result.
- `delegate_task(action='continue')` runs a finished child again "on its own conversation": it "keeps its subagent_id AND its session id" and is a new dispatch with a new `delegation_id` (`tools/delegate_tool_continue.py:1-11`). It rebuilds the child through `_build_children` with that `subagent_id` (`:190-197`, `tools/delegate_tool.py:506-532`), which builds it with `_build_child_agent` and so fires `subagent_start` again (`tools/delegate_tool.py:209-404`).
- A gateway shutdown interrupts background units as resumable (`gateway/run_shutdown.py:1686-1689`). Under `delegation.auto_resume` the gateway continues such children, and ones stopped by a rate limit, through the same `continue` path, from a tick that runs in the profile's scope and in no turn (`tools/delegate_tool_auto_resume.py:1-24,389`).
- Plugins register hooks with `ctx.register_hook` (`hermes_cli/plugins_context.py:799`).
- Hermes' static texts take the profile's language: `HERMES_LANGUAGE` from the profile's `.env`, else `display.language`, else English, resolved per profile home under multiplexing (`agent/i18n.py:1-12,232-262`). A plugin adds its own texts in any language with `ctx.register_locale` (`hermes_cli/plugins_context.py:760`). homelab sets no `display.language` today.
- A reply to one of the bot's messages carries that message's text to the agent as a reply pointer before the owner's words (`gateway/run_inbound.py:1684-1691`). For a rich message Telegram does not echo the text, so the adapter reads it from the index of sent texts that `_record_sent_text` writes (`plugins/platforms/telegram/adapter.py:1335,6372-6386`); slice 6 already rewrites that entry when it edits a message.
- `delegate_task` takes `action` `list`, `steer` and `stop` with a `subagent_id`, for the subagents of the calling session (`tools/delegate_tool.py:912-935`, `tools/delegate_tool_registry.py:240-312`).

## What Telegram offers

From core.telegram.org/bots/api, Bot API 10.5 (2026-11-22), and core.telegram.org/bots/faq:

- `editMessageText` edits text and rich messages (`rich_message`) and sets their inline keyboard (`reply_markup`). Slice 6 already edits rich messages this way (`MessagesMixin.edit_text`).
- A rich message takes an inline keyboard and has an expandable block, `<details>` (RichBlockDetails, `is_open`), which the client opens. Limits: 32768 characters, 500 blocks.
- `pinChatMessage`: "In private chats and channel direct messages chats, all non-service messages can be pinned." No right is listed for private chats. "Notifications are always disabled in channels and private chats." There is no topic parameter.
- `unpinChatMessage` without `message_id` unpins "the most recent pinned message (by sending date)", which can be the owner's own. The card is always unpinned by its message id.
- The FAQ asks a bot to send at most about one message per second per chat; editing has no documented limit. A refusal carries `retry_after`.
- Not documented: whether a pin in a private chat leaves a service message, whether a bot may delete it, how a pin shows in a private chat's topic, and whether an edit keeps a details block open.
- Seen live: in the slice 6 run (row X4, 2026-11-26) the bot's pin in the owner's private chat came back to the bot as a `message` update with `pinned_message`, a service message with an id of its own (`acceptance/evidence.py:227`, commit `940594c`). So each pin adds a line to the chat, and the bot learns that line's id.

## Model

A card is one bot message that shows the top-level subagents a parent turn started. The adapter is its only writer; the hooks and the refresh only report to it. A subagent belongs to exactly one card, the one of the turn that first started it: the store maps each `subagent_id` to one card, and nothing moves a row to another card.

- Card: the bot that sent it, the profile, the chat, the topic, the parent's session and turn (`parent_session_id`, `parent_turn_id`), the message id once sent, whether the bot has pinned it and not yet unpinned it, and its rows in start order. Before its message exists a card is found by the parent's session and turn; afterwards also by chat and message id.
- Row: `subagent_id` (from `subagent_start`, the row's identity), `child_session_id`, the task (`child_goal`), the role, `delegation_id` of its current run, the state, start and end times, the last tool and the number of model calls.

A row lives through one or more runs: the first, then one per continue or resume. Row states, each final one terminal for its run:

| State | Entered when |
|---|---|
| `queued` | `subagent_start` fired; the child is not running yet |
| `working` | the child is in the live registry |
| `stopping` | Stop was pressed for it and it is still in the registry (slice 2) |
| `ended` | the child left the live registry; how it ended is not known yet |
| `done`, `failed`, `stopped`, `stalled` | final: `child_status` of `subagent_stop` (`completed`; `failed`, `error`, `timeout`; `interrupted`), or else the unit's terminal status (`stalled`; a crashed unit is `failed`) |
| `not_started` | final: the child never ran, its unit ended without it, or nothing about it is left after a restart |

A report for a row already final is ignored, so a hook that fires twice, a refresh that races a hook or a late `subagent_stop` after a forced finalization changes nothing. The one exception is `subagent_start` for a final row: that is a continue or a resume, and the row starts a new run as `queued`, with the new run's `delegation_id`. A `subagent_start` for a row that is not final is a repeat and is ignored. A card is active while any of its rows is not final.

Cases this model decides:

- Two turns of the same chat delegate at once: two cards, each pinned while it is active.
- A batch of three where one child ends early: that row goes to `ended`, then to its final state when the unit is finalized.
- A child that delegates further: its children have a `parent_subagent_id` and get no rows; the row's activity is the child's own.
- The pool is full and the batch runs inline: the same card, in the turn.
- In the turn Hermes starts with the first card's results, Lumi starts a new subagent and continues an old one: the new one gets that turn's card, the old one runs again on the first card, which is pinned again.
- Hermes resumes a subagent after a restart or a rate limit, outside any turn: it runs again on its card. A resumed subagent with no card (its card was dropped from the store) gets none, since there is no turn to place one in.
- The owner deletes the card: the next edit is refused as not found, the card is dropped and no pin is left to undo. A later continue of one of its subagents gets no card.
- The owner unpins an active card: it stays unpinned until it ends; the final unpin of an unpinned message counts as done. If one of its subagents runs again later, the card is pinned again.

## How it works

### Card and pin (slice 1)

- The plugin registers `subagent_start` and `subagent_stop`. A hook hands its report to the gateway's loop and returns at once: `subagent_start` blocks the delegation until it returns, and no Telegram call is awaited on that thread.
- `subagent_start` for a `subagent_id` the store already maps goes to that card, whatever turn or tick it fires in. A new subagent gets a row only when it is top-level (`parent_subagent_id` empty) and the hook's session context, read as the tools read it, names a turn of a Telegram private-chat session of this bot: the owner's own message, or an event Hermes starts in that session (the results of earlier subagents, a goal loop's wakeup). Scheduled runs (`HERMES_CRON_SESSION`), other platforms and groups get no card. The card goes to the chat and topic the session context names, which for an event Hermes starts is the session's own chat.
- `subagent_stop` finds its row by `child_session_id`; a child no card holds is ignored.
- The first new row of a turn sends that turn's card, as a rich message. A card is not an agent tool's message: it does not count towards the turn's cap. During a turn it removes the preview's draft like any other message, and the preview shows again after it (design.md, Turn lifecycle).
- Pinning follows activity: each time a card becomes active (when it is sent, and when a continue or resume runs one of its rows again) the bot pins it by its message id with `disable_notification`; each time it stops being active, it unpins it by its message id.
- Telegram answers each pin with a `message` update whose `pinned_message` is the pinned message (Seen live, above). When that update comes from the bot itself and names a card the bot pinned in the last minute, in the card's chat, the adapter deletes that service message by its id and hands the update to nobody. A service message for any other pin, the owner's included, is left alone. If Telegram refuses the deletion, the line stays and the adapter does not try again for that card.
- While a card is active, the adapter reads `list_active_subagents()` and `list_async_delegations()` every 10 seconds and right after each hook, updates the rows and edits the card when its text changed. A flood refusal holds the card's edits for `retry_after`. These reads are how a row learns that its child runs, what it does, and how a unit ended that `subagent_stop` does not report.
- A `queued` row whose child is not in the registry after 60 seconds, and whose unit is not running, is `not_started`.
- When the last row is final, the card is edited once more, its buttons are removed, and it is unpinned by its message id.
- Cards are kept in `telegram_subagent_cards.json` under the Hermes home, at most 200, the oldest inactive one dropped first, with its subagents' mapping. On start the adapter settles every card still active: a row whose unit has a stored terminal record takes that status, a row that never ran is `not_started`, any other unfinished row is `stopped`, and the card is edited and unpinned. A subagent that Hermes resumes afterwards runs again on that card.
- The card's text: a heading with the counts, then one `<details>` block per row. The block's summary is the state and the task clipped to one line; its body is the full task, the role, the current tool, the model calls, the running time and the subagent's id. The fixed words come from a language pack the plugin registers for English and Russian (`register_locale`) and are resolved with Hermes' `t()` in the card's profile, so the profile's language picks them; any other language falls back to English, as Hermes' own texts do.
- The card's current text is written to the index of sent texts when it is sent and on every edit, as slice 6 does for edits. A reply to the card is an ordinary message from the owner: it starts a turn as any message does, and Lumi reads the card as it was at that moment. A subagent's id there is what `delegate_task` takes to list, steer or stop it. A task is shown as text, prepared as any rich answer is (rich.py), so the model's words cannot add buttons or markup. More than 20 rows show the first 20 and the count of the rest.
- If Telegram refuses the rich card, the card goes as an ordinary message without details blocks, as other rich sends do.

### Stop (slice 2)

- The card gets Stop all, and a Stop per running row when more than one runs. The buttons use the callback tokens of slice 4, bound to the card's message, topic and profile; a tap is admitted as any tap is (`_actor_admitted`), in private chats only.
- Stop all calls `interrupt_subagent` for every `working` row and sets it to `stopping`; a row's Stop does the same for that row. The card is edited at once. Stop is not an event for the agent: no `[button]` message is sent. Lumi learns of it from the interrupted results, as Hermes delivers them.
- A tap on a row that is no longer running, on a card that is no longer active, or a repeated tap gets "already stopped" or "this card is finished" and changes nothing.

### Coupling

The plugin starts to depend on four more Hermes names that are not a plugin API: `list_active_subagents`, `interrupt_subagent`, `list_async_delegations`, `get_durable_delegation`, and on the arguments of both hooks. They join the list of contracts diffed on every Hermes upgrade (README, Upgrading Hermes). If upstream adds `child_subagent_id` to `subagent_stop` and fires it for stalled and crashed units, the refresh can do less; it is not needed now.

## Slices

1. Card and pin: hooks, store, refresh, the rich card with details blocks, pin and unpin with the pin's line deleted, continued and resumed subagents on their card, settling after a restart, the reply index and the card's language. Rows S1 to S6 and S10 to S12.
2. Stop: Stop all and per-row Stop, their taps and notices. Rows S7 to S9.

## Decisions and open questions

Decided by the owner, 2026-12-02:

1. The card comes from Hermes' delegation lifecycle inside this plugin, not from a skill: it appears however Lumi delegates ("Звучит норм").
2. The card is pinned automatically while its subagents are active ("давай добавим автоматом пины карточки на время активности сабагента").

Decided by the owner on PR #19, 2026-12-02:

3. The card's language is the profile's ("по языку профиля"). For Lumi to see Russian, her profile needs `display.language: ru` (or `HERMES_LANGUAGE`), which also turns Hermes' own messages to Russian; homelab sets neither today. The plugin's other notices stay in English: this answer covers the card.
4. No "accepted" state. The owner replies to the card to ask about a subagent, and Lumi works out which one ("я в целом могу просто reply к карточке сделать"). The card therefore carries each subagent's id and keeps its current text in the reply index (row S10).
5. Cards also for the turns Hermes starts in the chat itself, such as the one with earlier subagents' results, with one subagent on one card strictly ("да, c наверное оговоркой, что 1 сабагент - 1 карточка строго"). Read here as: no subagent is ever shown on two cards. A continued or resumed subagent runs again on its first card, which is pinned again (row S12).
6. The bot deletes the line Telegram adds to the chat for each pin; where Telegram refuses, the line stays ("По удалению - да, согласен").

Chosen in this design; the owner may change them on review:

7. One card per parent turn that first starts its subagents, not one per subagent, per `delegate_task` call or per topic. Nested subagents get no rows.
8. Details are collapsible blocks the client opens, not a Details button, so opening them costs no round trip and no edit.
9. The card shows states, never a subagent's summary: a returned result is Lumi's to check and report.
10. Pinning follows activity: pinned whenever the card becomes active, unpinned whenever it stops being active, always by message id. The bot never touches other pins.

No question is open.

## Out of scope

Groups and channels, a Mini App, a bot or topic per subagent, steering a subagent from the card, subagents' summaries in the card, a model call to describe progress, cards for scheduled runs, and changes to Hermes.
