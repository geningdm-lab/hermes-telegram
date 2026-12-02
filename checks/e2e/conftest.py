"""End-to-end checks need the Hermes source at the pin and import it while pytest collects them.

A run that deselects them (``-m "not e2e"``) does not collect this directory, so it runs against the
installed Hermes alone and does not depend on that checkout's state.

The checkout also gives in-process checks Hermes' locale catalogs: the installed package has none, and Hermes
reads them from its source tree or, in sealed packaging such as the host's Nix build, from
HERMES_BUNDLED_LOCALES (agent/i18n.py ``_locales_dir``). The status line reads Hermes' Russian tool verbs from
them (hermes_telegram/status.py ``label``).
"""

import os
from pathlib import Path

_LOCALES = Path(__file__).resolve().parents[2] / ".cache" / "hermes-agent" / "locales"
if _LOCALES.is_dir():
    os.environ["HERMES_BUNDLED_LOCALES"] = str(_LOCALES)


def pytest_ignore_collect(collection_path: Path, config: object) -> bool | None:
    markexpr = " ".join(str(getattr(config, "option").markexpr or "").replace("(", " ").split())  # type: ignore[attr-defined]
    if collection_path.suffix == ".py" and "not e2e" in markexpr:
        return True
    return None
