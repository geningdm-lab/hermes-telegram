# hermes-telegram

A Telegram platform plugin for [Hermes Agent](https://github.com/NousResearch/hermes-agent) that replaces the bundled Telegram adapter and gives the agent the Bot API's presentation surface: rich messages with tables, streamed previews with a Stop button, inline widgets for diagrams, charts and prototypes, buttons, polls, stickers, reactions and reliable file delivery.

## Status

Slice 0 of [docs/design.md](docs/design.md): the plugin loads in place of the bundled adapter and behaves as it does. It is built from the bundled adapter's code, harvested into one module per concern; the new agent surface comes in slices 1 to 6, one pull request each.

This repository is the Claude Code counterpart of the Prism attempt in `geningdm-lab/lumi-telegram`. Both work to the same acceptance rows.

A second feature, the Business inbox, has its own design in [docs/business-inbox.md](docs/business-inbox.md): a short-lived base of the owner's private chats, kept through Telegram Business and read with `hermes telegram inbox`. Slices 1 and 2, intake, storage and the read command, are built; slice 3's live acceptance rows are in `acceptance/`, waiting for a live run.

A third, the preview's live status and plan, has its design in [docs/design-status.md](docs/design-status.md): the status line follows what the agent is doing without the agent calling a tool, and shows the agent's task list. Slice 1 is built (`hermes_telegram/status.py`) and its live acceptance, slice 2, passed on `vtadevbot` after the fixes it led to; a failure with a plan on screen is not yet run live.

A fourth feature, subagent cards, is designed in [docs/subagent-card.md](docs/subagent-card.md): one card per subagent Lumi starts, kept up to date from Hermes' delegation hooks and pinned while that subagent works. Both slices are built, the cards with their pins and the Stop button; rows C1 to C11 of their live run are in `acceptance/`, waiting for a run.

## Layout

- `hermes_telegram/`: the plugin directory Hermes loads (`plugin.yaml`, `register`).
  - `adapter.py`: `HermesTelegramAdapter`, composed from the harvested mixins. New behaviour goes into classes listed before them.
  - `plugin.py`: the platform registration.
  - `harvested/`: generated from the bundled adapter by `scripts/harvest.py`. Never edited by hand.
- `checks/`: tests. `checks/e2e/` runs Hermes' own Telegram contract suite against this plugin.
- `docs/`: design and install notes.

## Development

Tools come from mise (`mise.toml`): Python, uv, ruff.

```sh
mise install
mise exec -- uv sync
scripts/hermes-src.sh
.venv/bin/pytest
```

`uv sync` installs the pinned Hermes with its Telegram extra as a development dependency. `scripts/hermes-src.sh` fetches the Hermes source at the same commit into `.cache/hermes-agent`: the harvest reads it, and `checks/e2e/` imports Hermes' test rig from it. The end-to-end checks start real gateway processes and take a few minutes; `.venv/bin/pytest -m "not e2e"` skips them.

## Upgrading Hermes

1. Write the new commit to `HERMES_PIN`, the one input every tool reads. Put the same commit in the `hermes-agent` URL of `pyproject.toml`, mirror that commit's `[tool.uv]` overrides there, and run `mise exec -- uv sync`. `checks/test_harvest.py` fails while the two disagree.
2. Run `scripts/hermes-src.sh`, then `.venv/bin/python scripts/harvest.py --src .cache/hermes-agent`. The harvest reads the pinned commit's objects, not the checkout's working files. A method that the upstream class added, removed or renamed stops the harvest until it is assigned in `METHOD_GROUPS`; so does a sibling module (`SIBLINGS`) or a base class (`BASES`, which `hermes_telegram/adapter.py` repeats with the harvested copies).
3. Review the diff of `hermes_telegram/harvested/` and run the checks. A green run is not enough: diff every upstream method this plugin overrides or calls between the two commits, since a changed contract (an argument, a result field, a moved retry) can leave an override working against the old one. `docs/design.md`, Hermes upgrades, records what each upgrade changed.
4. Check the contracts the preview's live status reads (docs/design-status.md, What exists today), which no harvest covers: `tool_execution` middleware (it must still skip a failing middleware and pass `next_call`'s result through), the `pre_api_request`, `post_api_request`, `api_request_error` and `on_human_input_*` hooks, context copies from `on_processing_start` into the agent's thread, hook threads and subagents, the `display.verb.*` keys, `todo_list`'s result, and the name of the heartbeat's sender, `gateway.run_turn._run_agent_notify_long_running`. `checks/e2e/test_status_gateway.py` fails when the token or the heartbeat stops arriving.

## Boundaries

- Code harvested from the bundled Telegram adapter (MIT, Nous Research) keeps its notice and names its upstream path and commit.
- Deployment belongs to `homelab`, which installs a reviewed version of this plugin ([docs/install.md](docs/install.md)). Nothing here deploys, changes a live profile, or sends to production Telegram.
- Bot tokens, auth stores, transcripts and runtime state stay out of Git. Tests use synthetic data.
