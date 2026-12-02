"""The acceptance gateway: a throwaway Hermes home with this plugin and an acceptance profile, and the real
``hermes gateway run`` serving ``vtadevbot`` from it.

Nothing here touches an existing Hermes home or profile. Everything lives under ``STATE`` (outside the
repository): the Hermes home, the samples, the record of the bot's calls, and the reports. Secrets never
pass through this code as values written to disk: the bot token and the model key come from the
environment ``op run`` builds from 1Password references (``acceptance/op.env``).

The gateway reaches Telegram through the recording proxy (``recorder``): ``extra.base_url`` points
python-telegram-bot at it. With a ``base_url`` set, the harvested adapter assumes a local Bot API server
for inbound downloads (``_max_doc_bytes``, 2 GB instead of 20 MB); no row sends the bot a file that large.

A git install of Hermes ships without its translations (its setup.py); the host's Nix wrapper points
``HERMES_BUNDLED_LOCALES`` at them, and this gateway gets the pinned source tree's, so its own messages
(the failure notice of row 10) read as on the host instead of as catalog keys.
"""

import importlib.util
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

from ruamel.yaml import YAML

REPO = Path(__file__).resolve().parents[1]
STATE = Path(os.environ.get("HERMES_TELEGRAM_ACCEPTANCE_DIR",
                            "~/.local/state/hermes-telegram-acceptance")).expanduser()
HOME = STATE / "hermes"
HERMES_SRC = REPO / ".cache" / "hermes-agent"
# The SDK a provider's client needs; the gateway refuses to install one lazily.
_PROVIDER_SDK = {"anthropic": "anthropic"}
ADAPTER_LINE = "Telegram adapter HermesTelegramAdapter from "
# An answer whose model call fails (row 10): the provider refuses this key.
BROKEN_KEY = "invalid-key-for-the-acceptance-failure-row"
_KEY_VARS = ("ANTHROPIC_API_KEY", "OPENROUTER_API_KEY", "OPENAI_API_KEY", "GOOGLE_API_KEY", "GEMINI_API_KEY",
             "NOUS_API_KEY", "DEEPINFRA_API_KEY")


def bundled_locales() -> Path:
    """Hermes' translations at the pin (``HERMES_PIN``), from its source tree."""
    pin = (REPO / "HERMES_PIN").read_text().strip()
    head = subprocess.run(["git", "-C", str(HERMES_SRC), "rev-parse", "HEAD"], capture_output=True,
                          text=True).stdout.strip()
    if head != pin or not (HERMES_SRC / "locales" / "en.yaml").is_file():
        raise SystemExit(f"Hermes' translations come from its source at the pin {pin[:7]} ({HERMES_SRC}): "
                         "run scripts/hermes-src.sh")
    return HERMES_SRC / "locales"


_MARK = ".hermes-telegram-acceptance"


def _fresh_home() -> None:
    """An empty home for each run, so no session, skill, memory or cron job of an earlier run reaches the agent
    (a session keeps the SOUL.md it started with). The logs stay. Only a home this kit made is emptied."""
    if HOME.exists() and any(HOME.iterdir()) and not (HOME / _MARK).exists():
        raise SystemExit(f"{HOME} is not an acceptance home this kit made; set HERMES_TELEGRAM_ACCEPTANCE_DIR to an "
                         "empty or new directory.")
    for child in HOME.iterdir() if HOME.exists() else ():
        if child.name not in ("logs", _MARK):
            shutil.rmtree(child) if child.is_dir() and not child.is_symlink() else child.unlink()
    HOME.mkdir(parents=True, exist_ok=True)
    (HOME / _MARK).touch()


def prepare(owner_id: int, *, provider: str, model: str, api: str, playbook: str) -> Path:
    """The acceptance profile's home, with this working tree's plugin installed as docs/install.md says, the
    bot's calls going through the proxy at ``api``, and the rows' playbook as the agent's SOUL.md."""
    sdk = _PROVIDER_SDK.get(provider)
    if sdk and importlib.util.find_spec(sdk) is None:
        raise SystemExit(f"The {provider} provider needs the {sdk} package in this environment: "
                         "run `mise exec -- uv sync --all-groups`.")
    _fresh_home()
    plugin = HOME / "plugins" / "platforms" / "telegram"
    shutil.copytree(REPO / "hermes_telegram", plugin, ignore=shutil.ignore_patterns("__pycache__"))
    config = {
        "model": {"provider": provider, "default": model},
        "plugins": {"enabled": ["platforms/telegram"]},
        "platforms": {"telegram": {"enabled": True, "extra": {
            "base_url": f"{api}/bot", "base_file_url": f"{api}/file/bot",
            # Rows B1 to BL: the owner's Business chats go to the inbox (docs/business-inbox.md).
            "business_inbox": {"owners": {str(owner_id): "default"}}}}},
        # Row 10's acceptance profile: the failure message is the only one the chat shows.
        "display": {"suppress_warning_notifications": True},
        # Row 7: the gateway streams the answer into the preview (Hermes' default is off: gateway/config.py
        # StreamingConfig); "auto" is drafts in a private chat.
        "streaming": {"enabled": True, "transport": "auto"},
        # Row 17: a dangerous command waits for the owner's tap.
        "approvals": {"mode": "manual"},
        "updates": {"check": False},
        # The agent follows the playbook only: Hermes' background review would write skills and memories
        # (it wrote a skill of the playbook in the first run) that change how later rows are answered.
        "skills": {"creation_nudge_interval": 0},
        "memory": {"nudge_interval": 0},
    }
    for name in ("config.yaml", BASE_CONFIG):
        with open(HOME / name, "w", encoding="utf-8") as out:
            YAML().dump(config, out)
    (HOME / "SOUL.md").write_text(playbook, encoding="utf-8")
    return HOME


BASE_CONFIG = ".config-base.yaml"  # the home's own config; a row's start with ``config`` changes a copy of it


def _merged(base: dict, changes: dict) -> dict:
    out = dict(base)
    for key, value in changes.items():
        out[key] = _merged(out[key], value) if isinstance(value, dict) and isinstance(out.get(key), dict) else value
    return out


def write_config(changes: Optional[dict] = None) -> None:
    """``config.yaml`` as ``prepare`` wrote it, with a row's ``changes`` on top (none: the home's own)."""
    base_path = HOME / BASE_CONFIG
    if not base_path.exists():
        return  # a home from before this file existed: its config.yaml is the base
    yaml = YAML()
    with open(base_path, encoding="utf-8") as src:
        base = yaml.load(src)
    with open(HOME / "config.yaml", "w", encoding="utf-8") as out:
        yaml.dump(_merged(dict(base), changes or {}), out)


class Gateway:
    """The gateway child serving the bot; ``broken`` starts it with a model key the provider refuses,
    ``notify_interval`` with Hermes' long-running heartbeat every that many seconds instead of 180, ``config``
    with those settings over the home's own (each start without it restores the home's own)."""

    def __init__(self, owner_id: int) -> None:
        self.owner_id = owner_id
        self.proc: Optional[subprocess.Popen] = None
        self.console = STATE / "gateway-console.log"

    def _env(self, broken: bool, notify_interval: Optional[int] = None) -> dict[str, str]:
        env = dict(os.environ)
        env.pop("HERMES_LANGUAGE", None)  # the home's display.language decides (rows C1 to C11, English; C8 Russian)
        missing = [k for k in ("TELEGRAM_BOT_TOKEN",) if not env.get(k)]
        if missing or not any(env.get(k) for k in _KEY_VARS):
            raise SystemExit("Run under `op run --env-file acceptance/op.env`: the bot token and a model key "
                             "come from 1Password (acceptance/README.md).")
        env.update(HERMES_HOME=str(HOME), TELEGRAM_ALLOWED_USERS=str(self.owner_id),
                   TELEGRAM_HOME_CHANNEL=str(self.owner_id),
                   # The proxy is the only address: no fallback IPs, no system proxy in front of it.
                   HERMES_TELEGRAM_DISABLE_FALLBACK_IPS="1", HERMES_BUNDLED_LOCALES=str(bundled_locales()),
                   NO_PROXY=",".join(filter(None, ("127.0.0.1", "localhost", env.get("NO_PROXY")))))
        if broken:
            for key in _KEY_VARS:
                if env.get(key):
                    env[key] = BROKEN_KEY
        if notify_interval is not None:
            env["HERMES_AGENT_NOTIFY_INTERVAL"] = str(notify_interval)  # gateway/run_turn.py:1978
        return env

    def start(self, *, broken: bool = False, notify_interval: Optional[int] = None, config: Optional[dict] = None,
              timeout: float = 90.0) -> None:
        self.stop()
        write_config(config)
        log_path = HOME / "logs" / "gateway.log"
        before = log_path.stat().st_size if log_path.exists() else 0
        with open(self.console, "a", encoding="utf-8") as console:
            self.proc = subprocess.Popen([sys.executable, "-m", "hermes_cli.main", "gateway", "run"], cwd=str(HOME),
                                         env=self._env(broken, notify_interval), stdin=subprocess.DEVNULL,
                                         stdout=console,
                                         stderr=subprocess.STDOUT, start_new_session=True)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise SystemExit(f"The gateway exited ({self.proc.returncode}); see {self.console}")
            text = log_path.read_bytes()[before:].decode("utf-8", "replace") if log_path.exists() else ""
            if "terminated by other getUpdates request" in text or "Conflict" in text:
                self.stop()
                raise SystemExit("Another process polls vtadevbot (Telegram says Conflict): stop the host's "
                                 "vtadevbot gateway for the run.")
            if ADAPTER_LINE + str(HOME / "plugins" / "platforms" / "telegram") in text:
                time.sleep(3.0)  # the first poll
                return
            time.sleep(0.5)
        self.stop()
        raise SystemExit(f"The plugin's adapter did not start within {timeout:.0f} s; see {log_path}")

    def stop(self) -> None:
        if self.proc is None or self.proc.poll() is not None:
            return
        try:
            os.killpg(self.proc.pid, signal.SIGTERM)
            self.proc.wait(timeout=60)
        except subprocess.TimeoutExpired:
            os.killpg(self.proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
