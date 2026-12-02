# Design: subagent cards

Status: design for owner review (PR #19), every question answered; slices 1 and 2 built; the live run's kit (slice 3) built, its run pending. Date: 2026-12-02. A feature of its own, next to the presentation design in [design.md](design.md) and the [Business inbox](business-inbox.md).

## Why

When Lumi hands work to subagents with `delegate_task`, the owner sees nothing in Telegram between Lumi's short "started in the background" answer and the turn in which the results come back. Asked in chat on 2026-12-02 whether Telegram offers something convenient for showing subagents, Lumi proposed an editable card with buttons, updated from runtime events without an extra model call, and argued that it must not depend on a skill:

> Скилл снова оставит отображение зависимым от того, вспомнила ли я выполнить нужные действия. [...] даже если я вызвала delegate_task напрямую, карточка должна появиться сама.

The owner accepted that direction after it was checked against Hermes ("Звучит норм") and added a requirement:

> И еще давай добавим автоматом пины карточки на время активности сабагента

On review of this design the owner chose one card per subagent over one card per turn ("Переделывай на карточку на агента"); Decisions, 7, has the reasons.

## What the owner sees

- Each subagent Lumi starts in a private chat gets one card message of its own in that chat and topic. The card's first line is what the subagent was asked to do; below it are its state and, while it runs, what it has done so far (the number of tool calls and the last tool it started).
- A card started by the owner's message is a reply to that message, so the cards of one request sit under it together.
- Cards appear for the owner's own turns and for the turns Hermes starts in that chat itself, such as the one that brings earlier subagents' results.
- A subagent has exactly one card. When Lumi continues a finished subagent later, or Hermes resumes one after a restart or a rate limit, its card runs again; no new card appears.
- A card is edited in place as its subagent starts, works and ends; it never adds messages. It keeps changing after Lumi's answer while the subagent runs in the background.
- A card is pinned while its subagent runs, without a notification, and unpinned when it ends; pinned again if the subagent runs again. Telegram's list of pinned messages is then the list of running subagents. The line Telegram adds to the chat for each pin is deleted by the bot. Pins the bot did not make are left alone.
- The card's details (the full task, the role, the subagent's id, the running time, how many runs) are in a block the owner opens and closes in the client. Opening it sends nothing to the bot.
- A Stop button on the card stops its subagent (slice 2).
- When the subagent ends, the card shows how: done, failed, stopped, stalled, or never started. "Done" means the subagent returned a result. What Lumi makes of it comes, as today, as her own message in the turn Hermes starts with the results.
- To ask about or act on a subagent, the owner replies to its card. Lumi gets the card as it reads at that moment, with the subagent's id.
- Cards speak the profile's language, as Hermes' own messages do.
- No cards in groups, channels, scheduled runs or other surfaces.

A mock-up of one card, in English:

```
Find sources on X
working: 7 tool calls, last: web_search
[+] Details
[Stop]
```

## Acceptance

Live, as for the presentation rows: `vtadevbot`, production Telegram, the owner's iOS client, the private chat. A passing test is not acceptance.

| Row | Behaviour | Slice |
|---|---|---|
| C1 | Lumi starts 2 to 3 subagents in the background after the owner's message: one card per subagent in the turn's chat and topic, each a reply to that message with its task as the first line, each changing state with no new message | 1 |
| C2 | Each card keeps changing after Lumi's answer until its subagent ends, and its final state matches how that subagent ended (done, failed, stopped, stalled) | 1 |
| C3 | Each card is pinned from its subagent's start to its end, with no notification; the pin's line in the chat is gone (or, where Telegram refuses its deletion, stays); a message the owner pinned before is still pinned afterwards | 1 |
| C4 | With `delegation.gateway_mode: inline` the cards work during the turn and the preview (design.md, row 6) is still shown | 1 |
| C5 | A gateway restart while subagents run leaves every card in a final state and not pinned | 1 |
| C6 | A card's details open and close in the client; nothing reaches the bot | 1 |
| C7 | A reply to a card reaches Lumi with that card's text as it read at that moment, the subagent's id included | 1 |
| C8 | With the profile's language set to Russian the cards are in Russian, with English in English | 1 |
| C9 | In the turn Hermes starts with the results, Lumi starts a new subagent: a new card shows it, pinned. Lumi continues one of the earlier subagents: its existing card runs again and is pinned again, and no other card shows it | 1 |
| C10 | Stop on a card: the card shows stopping at once and ends as stopped; the other subagents keep running; Lumi gets the interrupted result as Hermes delivers it | 2 |
| C11 | A second tap on Stop, a tap on a card whose subagent ended, or a tap by a user the bot does not admit changes nothing and gets a short notice | 2 |

The live run also records what the docs leave open (What Telegram offers): whether Telegram lets the bot delete the pin's line, which line of a rich card the pinned bar shows, how several pinned cards show in the bar, where a pin shows in a private chat's topic, and whether an edit of a card closes a details block the owner opened.

## What exists today

Verified in `hermes-agent@28ef6e4`:

- `delegate_task` builds every child on the parent agent's thread (`tools/delegate_tool.py:723`), then either runs them inside the turn ("inline") or hands them to the background pool and returns a handle at once (`tools/delegate_tool_dispatch.py:544-552`). Under the default `delegation.gateway_mode: auto`, a messaging platform whose interim assistant messages are on runs them in the background (`tools/delegate_tool_config.py:120-134`). This plugin registers display tier `high`, which has them on (`gateway/display_config.py:42-45`), and homelab sets no `delegation` option, so Lumi's delegations in Telegram run in the background today. A full background pool runs the batch inline instead (`tools/delegate_tool_dispatch.py:519-526`).
- One call may run up to `delegation.max_concurrent_children` children at once, 10 by default, with no upper bound (`hermes_cli/config_defaults.py:1323`, `tools/delegate_tool_config.py:98-106`).
- `subagent_start` fires once per child as it is built, synchronously on the parent's thread (`tools/delegate_tool.py:394-402`; Hermes bounds only the hooks it lists, `hermes_cli/plugins_dispatch.py:26-49`). Its arguments: `parent_session_id`, `parent_turn_id`, `parent_subagent_id`, `child_session_id`, `child_subagent_id`, `child_role`, `child_goal`. It runs inside the `delegate_task` call, so Hermes' session context names the turn's platform, chat, topic, profile and message, as it does for this plugin's tools (`hermes_telegram/turn.py`, `Turn.current`).
- `subagent_stop` fires once per child when its unit is finalized, which is after every child of the unit has ended, on the thread that ran the unit (`tools/delegate_tool_results.py:361-391,431`; `hermes_cli/plugins_dispatch.py:62`). Its arguments: `parent_session_id`, `parent_turn_id`, `child_session_id`, `child_role`, `child_summary`, `child_status`, `tool_call_history`, `duration_ms`. It has no `child_subagent_id`; `child_session_id` joins it to `subagent_start`.
- `subagent_stop` does not fire when the stall monitor force-finalizes a background unit (`tools/async_delegation.py:1248`), when a unit's worker raises (`:876`), when a unit is cancelled before it starts (`:891`), or for children released unstarted because a detached-only batch could not detach (`tools/delegate_tool_dispatch.py:536-541`). In the last case `subagent_start` has fired already.
- Live state is in two registries of the gateway process. `tools.delegate_tool_registry.list_active_subagents()` lists running children by `subagent_id` with `delegation_id`, `goal`, `status`, `started_at`, `tool_count` and `last_tool` (`tools/delegate_tool_registry.py:215`; the record at `tools/delegate_tool_child_run.py:439-451`, `last_tool` at `tools/delegate_tool_progress.py:439`). A child is listed from the moment it starts running, not from when it is built. `tools.async_delegation.list_async_delegations()` lists background units with their `status`, `seconds_since_progress` and the activity of each child (`tools/async_delegation.py:1281`). `/agents` prints both, on request only (`gateway/slash_commands_status.py:503-553`).
- Stopping: `interrupt_subagent(subagent_id)` stops one child at its next step (`tools/delegate_tool_registry.py:133`); a background unit whose children stopped completes as interrupted, and its result comes back as a new turn. `/stop` stops the session's background units only when no turn of the session is running (`gateway/slash_commands.py:482-487`); during a turn it stops the turn, and background units ignore the parent's interrupt (`tools/delegate_tool_dispatch.py:143`).
- A background unit's result comes back as an internal event in the same session (`gateway/wake.py:160`), whose metadata names no delegation.
- Children's progress events reach a platform only during the parent's turn (`gateway/run_turn_progress.py:222`), and this plugin turns tool progress off (`display_overrides`, `hermes_telegram/plugin.py`). After the turn nothing about a background subagent reaches the chat until its result.
- `delegate_task(action='continue')` runs a finished child again "on its own conversation": it "keeps its subagent_id AND its session id" and is a new dispatch with a new `delegation_id` (`tools/delegate_tool_continue.py:1-11`). It rebuilds the child through `_build_children` with that `subagent_id` (`:190-197`, `tools/delegate_tool.py:506-532`), which builds it with `_build_child_agent` and so fires `subagent_start` again (`tools/delegate_tool.py:209-404`).
- A gateway shutdown interrupts background units as resumable (`gateway/run_shutdown.py:1686-1689`). Under `delegation.auto_resume` the gateway continues such children, and ones stopped by a rate limit, through the same `continue` path, from a tick that runs in the profile's scope and in no turn (`tools/delegate_tool_auto_resume.py:1-24,389`).
- Plugins register hooks with `ctx.register_hook` (`hermes_cli/plugins_context.py:799`).
- Hermes' static texts take the profile's language: `HERMES_LANGUAGE` from the profile's `.env`, else `display.language`, else English, resolved per profile home under multiplexing (`agent/i18n.py:1-12,232-262`). A plugin adds its own texts in any language with `ctx.register_locale` (`hermes_cli/plugins_context.py:760`). homelab sets no `display.language` today.
- A reply to one of the bot's messages carries that message's text to the agent as a reply pointer before the owner's words (`gateway/run_inbound.py:1684-1691`). For a rich message Telegram does not echo the text, so the adapter reads it from the index of sent texts that `_record_sent_text` writes (`plugins/platforms/telegram/adapter.py:1335,6372-6386`); slice 6 already rewrites that entry when it edits a message.
- `delegate_task` takes `action` `list`, `steer`, `stop` and `continue` with a `subagent_id`, for the subagents of the calling session (`tools/delegate_tool.py:912-935`, `tools/delegate_tool_registry.py:240-312`).

## What Telegram offers

From core.telegram.org/bots/api, Bot API 10.5 (2026-11-22), and core.telegram.org/bots/faq:

- `editMessageText` edits text and rich messages (`rich_message`) and sets their inline keyboard (`reply_markup`). Slice 6 already edits rich messages this way (`MessagesMixin.edit_text`).
- A rich message takes an inline keyboard and has an expandable block, `<details>` (RichBlockDetails, `is_open`), which the client opens. Limits: 32768 characters, 500 blocks.
- `pinChatMessage`: "In private chats and channel direct messages chats, all non-service messages can be pinned." No right is listed for private chats. "Notifications are always disabled in channels and private chats." There is no topic parameter.
- `unpinChatMessage` without `message_id` unpins "the most recent pinned message (by sending date)", which can be the owner's own. A card is always unpinned by its message id.
- A chat's `pinned_message` (ChatFullInfo) is "the most recent pinned message (by sending date)", not the one pinned last. If the clients' pinned bar follows the same order (client behaviour, not documented), it shows the newest pinned card, and an older card pinned again, or the owner's own newer pin, is behind it in the list.
- The FAQ asks a bot to send at most about one message per second per chat; editing has no documented limit. A refusal carries `retry_after`.
- Not documented: whether a pin in a private chat leaves a service message, whether a bot may delete it, how a pin shows in a private chat's topic, which text a pinned rich message shows in the bar, and whether an edit keeps a details block open.
- Seen live: in the slice 6 run (row X4, 2026-11-26) the bot's pin in the owner's private chat came back to the bot as a `message` update with `pinned_message`, a service message with an id of its own (`acceptance/evidence.py:227`, commit `940594c`). So each pin adds a line to the chat, and the bot learns that line's id.

## Model

A card is one bot message that shows one top-level subagent. The adapter is its only writer; the hooks and the refresh only report to it. A subagent has at most one card at a time: the store maps each `subagent_id` to its card. A subagent id is a random 32-bit suffix (`tools/delegate_tool_sessions.py:21`), so a start reaches an existing card only when its lineage agrees too: the same parent session, or the same child session.

- Card: `subagent_id` (its identity), the bot that sent it, the profile, the chat, the topic, the message it replies to (if any), its own message id once sent, whether Telegram may show it pinned and whether this run's pin was answered, `child_session_id`, the task (`child_goal`), the role, the parent's session and turn of its first start, `delegation_id` of its current run, whether that run started in a turn, the state, start and end times, the last tool, the number of tool calls, the language, the text Telegram shows now, the number of runs, and how many Telegram calls failed in a row.

A card lives through one or more runs of its subagent: the first, then one per continue or resume. States, each final one terminal for its run:

| State | Entered when |
|---|---|
| `queued` | `subagent_start` fired; the subagent is not running yet |
| `working` | the subagent is in the live registry |
| `stopping` | Stop was pressed and the subagent is still in the registry (slice 2) |
| `ended` | the subagent left the live registry; how it ended is not known yet |
| `done`, `failed`, `stopped`, `stalled` | final: `child_status` of `subagent_stop` (`completed`; `failed`, `error`, `timeout`; `interrupted`), or else, 5 seconds after its unit turned terminal, the unit's status (`stalled`; `error` or `failed`; `interrupted`): a unit's stops are queued to the loop before its status changes, so a stop's own outcome wins. A subagent that had ended before its unit stalled or crashed takes its own result as the unit recorded it (`tools/async_delegation.py:977`), else `unknown`, never the unit's status |
| `not_started` | final: the subagent never ran, or it was queued when a restart came |
| `unknown` | final: it ended and nothing said how within 2 minutes, or `subagent_stop` gave a status this build does not know; never shown as done |

A report for a card already final is ignored, so a hook that fires twice, a refresh that races a hook or a late `subagent_stop` after a forced finalization changes nothing. The exception is `subagent_start` for a card whose subagent has ended (`ended` or final): that is a continue or a resume, and the card starts a new run as `queued`. A `subagent_start` while the subagent is queued or running is a repeat and is ignored. A card is active while it is not final, and pinned while it is active.

Known limit: a subagent continued while its first unit still waits for its siblings gets its first unit's stop later. If the new run has already ended by then, that stop gives the card the first run's outcome; the new run's own stop is ignored. The card still ends and is unpinned. The stop names no run (`subagent_stop` carries no delegation), so nothing tells the two apart.

Cases this model decides:

- Lumi starts three subagents after the owner's message: three cards in start order, each a reply to that message, three pins.
- A batch of three where one subagent ends early: its card goes to `ended`, then to its final state when the unit is finalized, and is unpinned then.
- A subagent that delegates further: its own subagents have a `parent_subagent_id` and get no cards; the card's activity is its subagent's own.
- The pool is full and the batch runs inline: the same cards, during the turn.
- In the turn Hermes starts with results, Lumi starts a new subagent and continues an old one: the new one gets a card, with no reply anchor (no message of the owner started that turn); the old one runs again on its existing card, which is pinned again.
- Hermes resumes a subagent after a restart or a rate limit, outside any turn: it runs again on its card. A resumed subagent with no card gets none: `auto_resume` binds the original chat but no turn (`gateway/run_auto_resume.py:103-111`), and a card is placed only in a turn.
- The owner deletes a card: the next edit is refused as not found. If its subagent runs again in a turn, a new card is sent there; otherwise the card is forgotten, with no pin left to undo.
- The owner unpins an active card: it stays unpinned until it ends; the final unpin of an unpinned message counts as done. If the subagent runs again later, the card is pinned again.
- Two turns of the same chat delegate at once: each subagent has its own card either way.
- The bot's token changes: the old bot's cards are left alone, since their message ids mean other messages to the new bot.

## How it works

### Cards and pins (slice 1)

- The plugin registers `subagent_start` and `subagent_stop`. A hook hands its report to the gateway's loop and returns at once: `subagent_start` blocks the delegation until it returns, and no Telegram call is awaited on that thread.
- A new subagent gets a card only when it is top-level (`parent_subagent_id` empty) and the hook runs inside a bound gateway turn (`_SESSION_TURN_EVENT`) of a Telegram private chat, read from the session context as the tools read it: the owner's own message, or an event Hermes starts there (the results of earlier subagents, a goal loop's wakeup). Scheduled runs (`HERMES_CRON_SESSION`), other platforms, groups and ticks that bind no turn get none. The card goes through the adapter that received the turn (Hermes keeps it on the event's source so replies stay on that bot, `gateway/platforms/base.py:4627`), else the active profile's, to the chat and topic the session context names.
- A start for an existing card, and every stop, go to each adapter of the process that keeps cards; each acts only on cards its own bot sent. `subagent_stop` finds its card by `child_session_id`.
- A new card is sent as a rich message, as a reply to the owner's message when the owner's message started the turn, through the single-message send path of slice 4, so its reply anchor and topic behave as a tool message's do. A card is not an agent tool's message: it does not count towards the turn's cap. During a turn it removes the preview's draft like any other message, and the preview shows again after it (design.md, Turn lifecycle). If Telegram refuses it as a rich message, it goes once as literal text, with no formatting at all, so a link in the task stays text.
- Pinning follows activity: when a card is active and this run's pin was not answered, the bot pins it by its message id with `disable_notification`; when it is final and may be pinned, it unpins it by its message id. The pin is recorded before it is asked for, so a restart can undo a pin whose answer was lost. An unpin is taken as done on success or a definite refusal; a flood wait, a timeout or a lost connection leaves the card pinned for the next attempt.
- Telegram answers each pin with a `message` update whose `pinned_message` is the pinned message (Seen live, above). When that update comes from the bot itself and names a card the bot pinned in the last minute, in the card's chat, the adapter deletes that service message by its id and hands the update to nobody. A service message for any other pin, the owner's included, is left alone. If Telegram refuses the deletion, the line stays and the adapter does not try again for that card.
- While any card is active or Telegram does not yet show it as it is (unsent, its final text not shown, still pinned), the adapter reads `list_active_subagents()` and `list_async_delegations()` every 10 seconds, updates the cards and brings Telegram in line; a hook's report is shown at once. These reads are how a card learns that its subagent runs, what it did last, and how a unit ended that `subagent_stop` does not report. Under `delegation.independent_completions` a call's units are `<id>-1`, `<id>-2` while its children report `<id>` (`tools/delegate_tool_dispatch.py:505`); the unit that runs the card's task is the card's.
- A chat's cards reach Telegram one call at a time. A flood refusal arms the chat's flood window (the harvested `_record_send_flood_cooldown`), which the next card call and ordinary sends wait out. After 30 failed calls in a row on one card (about five minutes), the adapter leaves the card as Telegram shows it and stops trying.
- A `queued` card whose subagent is not in the registry after 60 seconds, while nothing else of its parent session runs, is `not_started`. An `ended` card that no stop and no unit settles within 2 minutes, while nothing else of its parent session runs, is `unknown`.
- A card Telegram certainly did not take is sent again by the next refresh; one it refused is forgotten, since nothing of it is in the chat to keep up to date.
- Cards are kept in `telegram_subagent_cards.json` under the Hermes home. Beyond 500, finished cards that Telegram shows as they are go first; an active, still pinned or unreconciled card is never dropped, since it may own a pin. A card the store cannot save is not shown. When the adapter connects, it settles every card a previous process left active (one whose subagent was queued is `not_started`, any other is `stopped`) and brings every card in line with Telegram, unpinning those that may still be pinned. A subagent that Hermes resumes afterwards runs again on its card.
- The card's text: the first line is the task, clipped to one line, so the pinned bar names the work. The second line is the state and, while it runs, the number of tool calls and the last tool it started. Then one `<details>` block holds the subagent's id, the running time, the role, the number of runs, and the full task. The fixed words come from a language pack the plugin registers for English and Russian (`register_locale`) and are resolved with Hermes' `t()` in the card's language, the profile's when the card was made; any other language falls back to English, as Hermes' own texts do. In a rich card every Markdown punctuation mark of the task is escaped except `[` and `(`, whose escaped forms open LaTeX maths on the rich path; an escaped `]` already breaks a link or an image. So the model's words cannot add buttons, links or markup. A card that is not rich (a task holding LaTeX of its own trips Telegram Desktop's guard for maths in details) is sent as literal text.
- The card's current text is written to the index of sent texts when it is sent and on every edit, as slice 6 does for edits. Hermes keeps 2000 characters of it (`gateway/rich_sent_store.py:22`), so the whole card stays within 1900, the id before the full task. A reply to a card is an ordinary message from the owner: it starts a turn as any message does, and Lumi reads the card as it was at that moment. The subagent's id there is what `delegate_task` takes to list, steer, stop or continue it.

### Stop (slice 2)

- A card whose subagent is `working` has one Stop button; in any other state it has none, and every edit sets the keyboard. The button's callback data is `ts:<token>`, a random token kept on the card and made anew for each run, so a late tap from an earlier run stops nothing. Slice 4's choices are `tb:`, so the two never meet; a tap that is not a card's goes on to slice 4's handler.
- A tap is accepted in a private chat only, from a user the adapter admits as it would admit their text (`_actor_admitted`, as slice 4's taps are), not in a root chat that `extra.ignore_root_dm` makes a command lobby, only on the card's own message in its own chat and topic (Telegram does not promise that a query's message holds a button with that data), and only while the chat is still routed to the profile the card was made for.
- The subagent Hermes runs under the card's id must still be the card's own and not finishing: its owner session is the card's parent session (an id may be reused by another conversation's child), and its steering is still open (Hermes closes it before it builds the result, `tools/delegate_tool_registry.py:113-122`). Both are read under Hermes' registry lock.
- The card is set to `stopping` and edited at once, without the button, and the tap is answered before Hermes is asked: `interrupt_subagent` (`tools/delegate_tool_registry.py:133`) then runs on a worker thread, since a hard interrupt can wait for a compression commit. Stop is not an event for the agent: no `[button]` message is sent. Lumi learns of it from the interrupted result, as Hermes delivers it, and the card ends as `stopped`; if the subagent finished first, the card shows how it really ended.
- A tap while the card is `stopping` gets "Already stopping"; on a card whose subagent is not working or no longer stoppable, "This subagent has finished"; on another message, or after the chat was routed elsewhere, "This button has expired"; from a user the bot does not admit, "You cannot use these buttons." None of them changes anything. The answers are in the card's language. There is no Stop for all subagents at once: `/stop` already stops the session's background work when no turn runs.

### Coupling

The plugin starts to depend on more Hermes names that are not a plugin API: `list_active_subagents`, `list_async_delegations`, `get_durable_delegation`, the session context's `_SESSION_TURN_EVENT`, the event source's `_transport_adapter_ref` and, in slice 2, `interrupt_subagent` and the registry's `_active_subagents` under its lock; and on the arguments of both hooks and the fields of the registries' records (`checks/test_cards.py` reads them from the pinned source). They join the list of contracts diffed on every Hermes upgrade (README, Upgrading Hermes). If upstream adds `child_subagent_id` to `subagent_stop` and fires it for stalled and crashed units, the refresh can do less; it is not needed now.

## Slices

1. Cards and pins: hooks, store, refresh, the rich card with its details block, reply to the owner's message, pin and unpin with the pin's line deleted, continued and resumed subagents on their card, settling after a restart, the reply index and the card's language. Rows C1 to C9.
2. Stop: the Stop button, its taps and notices. Rows C10 and C11.
3. The live run: rows C1 to C11 in the acceptance kit (`acceptance/rows.py`, `acceptance/README.md`), run on `vtadevbot` with the owner's iOS client. The kit's gateway can now start with a row's settings over its own (`Gateway.start(config=...)`), for C4 and C8.

## Decisions and open questions

Decided by the owner, 2026-12-02:

1. Cards come from Hermes' delegation lifecycle inside this plugin, not from a skill: they appear however Lumi delegates ("Звучит норм").
2. A card is pinned automatically while its subagent is active ("давай добавим автоматом пины карточки на время активности сабагента").

Decided by the owner on PR #19, 2026-12-02:

3. Cards speak the profile's language ("по языку профиля"). For Lumi to see Russian, her profile needs `display.language: ru` (or `HERMES_LANGUAGE`), which also turns Hermes' own messages to Russian; homelab sets neither today. The plugin's other notices stay in English: this answer covers the cards.
4. No "accepted" state. The owner replies to a card to ask about its subagent ("я в целом могу просто reply к карточке сделать"). The card carries the subagent's id and keeps its current text in the reply index (row C7).
5. Cards also for the turns Hermes starts in the chat itself, such as the one with earlier subagents' results ("да").
6. The bot deletes the line Telegram adds to the chat for each pin; where Telegram refuses, the line stays ("По удалению - да, согласен").
7. One card per subagent ("Переделывай на карточку на агента"), after weighing it against one card per turn. For it: a card is one unit of work, one task and one `subagent_id`, which a turn's card was not, least of all once a continued subagent brought rows from several turns onto one card; a reply to a card is about one subagent with no guessing; the pinned bar names the task, not a count; a continue or resume simply runs on the same card. Against it, accepted: a call with many subagents puts that many cards and pins into the chat (decision 8), the bar shows one pinned card at a time, and there is no summary of all subagents in one place.
8. No limit on cards: every subagent gets its card, however many one call starts ("Без лимита"). Hermes runs up to 10 children of one call by default, with no upper bound, so one call can bring 10 cards and 10 pins; a cap would leave some subagents unseen, which is the problem this feature exists to solve.

Chosen in this design; the owner may change them on review:

9. A card started by the owner's message replies to it, so the cards of one request sit together; Telegram's list of pinned messages is the overview of running subagents. No separate summary card.
10. Details are a collapsible block the client opens, not a Details button, so opening it costs no round trip and no edit.
11. A card shows states, never the subagent's summary: a returned result is Lumi's to check and report.
12. Pinning follows activity: pinned whenever the card becomes active, unpinned whenever it stops being active, always by message id. The bot never touches other pins.

No question is open.

## Out of scope

Groups and channels, a Mini App, a bot or topic per subagent, a summary card across subagents, steering a subagent from its card, subagents' summaries in the card, a model call to describe progress, cards for scheduled runs, and changes to Hermes.
