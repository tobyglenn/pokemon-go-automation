"""What failed on each phone during tonight's Ender run, so an iPhone is locked only after a clean evening.

An iPhone cannot be unlocked remotely, so locking one whose work failed means
it cannot be rerun until someone picks it up (the SE, 4 Dec 2026). Android
phones are always locked; they wake from adb.

Each host keeps its own record under the private state directory: the prep
worker writes on the phone's host, and the coordinator writes trade failures on
its own and passes them to the closing review. Entries are dated, so a new day
starts clean.
"""
from __future__ import annotations

from datetime import date
import json
from pathlib import Path

from . import config_paths

PREP = "prep"
TRADE = "trade"
MELTAN = "meltan"


def _path() -> Path:
    return config_paths.state_dir() / "evening-status.json"


def _load() -> dict:
    try:
        data = json.loads(_path().read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict) or data.get("date") != date.today().isoformat():
        return {}
    phones = data.get("phones")
    return phones if isinstance(phones, dict) else {}


def _store(phones: dict) -> None:
    path = _path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"date": date.today().isoformat(), "phones": phones}, indent=1))
        tmp.replace(path)
    except OSError:
        pass  # A lost note only means an iPhone may be locked as before.


def note_failure(name: str, kind: str, detail: str) -> None:
    phones = _load()
    phones.setdefault(name, {})[kind] = detail
    _store(phones)


def clear(name: str, kind: str) -> None:
    phones = _load()
    if kind in phones.get(name, {}):
        del phones[name][kind]
        if not phones[name]:
            del phones[name]
        _store(phones)


def clear_kind(kind: str) -> None:
    """Forget one kind of failure on every phone, at the start of a fresh attempt."""
    phones = _load()
    changed = False
    for name in list(phones):
        if kind in phones[name]:
            del phones[name][kind]
            changed = True
            if not phones[name]:
                del phones[name]
    if changed:
        _store(phones)


def failures(*names: str) -> dict[str, str]:
    """Tonight's failures recorded on this host for any of these names."""
    phones = _load()
    found: dict[str, str] = {}
    for name in names:
        found.update(phones.get(name, {}))
    return found
