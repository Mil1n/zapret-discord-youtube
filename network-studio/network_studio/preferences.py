"""Local-only companion UI preferences; never reads or writes network/system configuration."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import stat
import tempfile
from typing import Any

VERSION = 1
MAX_BYTES = 4096
_KEYS = frozenset({"version", "language", "theme", "update_check"})


@dataclass(frozen=True, slots=True)
class Preferences:
    language: str = "ru"
    theme: str = "dark"
    update_check: str = "manual"


DEFAULTS = Preferences()


def settings_path() -> Path:
    """Return the companion's own settings file. Does not create directories."""
    base = os.environ.get("LOCALAPPDATA")
    return (Path(base) if base else Path.home() / "AppData" / "Local") / "MIL1N" / "NetworkStudio" / "settings.json"


def _validate_payload(payload: Any) -> Preferences:
    if type(payload) is not dict or set(payload) != _KEYS:
        raise ValueError("Invalid preferences keys")
    if type(payload["version"]) is not int or payload["version"] != VERSION:
        raise ValueError("Unsupported preferences version")
    language, theme, update_check = (payload[key] for key in ("language", "theme", "update_check"))
    if type(language) is not str or language not in ("ru", "en"):
        raise ValueError("Unsupported language")
    if type(theme) is not str or theme not in ("dark", "light"):
        raise ValueError("Unsupported theme")
    # The companion does not do unattended update checks or telemetry.
    if type(update_check) is not str or update_check != "manual":
        raise ValueError("Update checks must remain manual")
    return Preferences(language, theme, update_check)


def _unique_keys(items: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in items:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def _reject_constant(_value: str) -> None:
    raise ValueError("Non-finite JSON value")


def _read(path: Path) -> Preferences:
    """Read only a bounded regular JSON file. Never follow a final symlink."""
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("Expected a regular JSON file")
    if info.st_size > MAX_BYTES:
        raise ValueError("Preferences file is too large")
    with path.open("rb") as handle:
        raw = handle.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("Preferences file is too large")
    try:
        payload = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_keys, parse_constant=_reject_constant)
    except (UnicodeError, RecursionError, json.JSONDecodeError) as error:
        raise ValueError("Invalid preferences JSON") from error
    return _validate_payload(payload)


def _encode(prefs: Preferences) -> bytes:
    if not isinstance(prefs, Preferences):
        raise TypeError("Expected Preferences")
    payload = {
        "version": VERSION,
        "language": prefs.language,
        "theme": prefs.theme,
        "update_check": prefs.update_check,
    }
    _validate_payload(payload)
    return (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def load_preferences(path: Path | str | None = None) -> tuple[Preferences, str | None]:
    """Read local preferences; a missing file is normal, invalid data is left untouched."""
    target = settings_path() if path is None else Path(path)
    try:
        return _read(target), None
    except FileNotFoundError:
        return DEFAULTS, None
    except (OSError, ValueError):
        # Do not expose file contents or overwrite the corrupt preference file.
        return DEFAULTS, "Preferences could not be read; defaults used. The existing file was not changed."


def _atomic_write(target: Path, raw: bytes) -> None:
    """Write in the destination directory and replace only after a complete flush."""
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(mode="wb", dir=target.parent, prefix=".settings-", suffix=".tmp", delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def save_preferences(prefs: Preferences, path: Path | str | None = None) -> None:
    """Atomically save validated companion settings; no other file is touched."""
    raw = _encode(prefs)  # Validate before creating directories or changing files.
    target = settings_path() if path is None else Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(target, raw)


def preview_import(path: Path | str) -> Preferences:
    """Read and validate a user-selected JSON export, without applying it."""
    return _read(Path(path))


def apply_import(prefs: Preferences, *, confirmed: bool = False, path: Path | str | None = None) -> None:
    """Apply the exact validated preview only after the UI obtains explicit confirmation."""
    if confirmed is not True:
        raise PermissionError("Confirm import before changing current preferences")
    save_preferences(prefs, path)


def export_preferences(prefs: Preferences, destination: Path | str, *, overwrite: bool = False) -> None:
    """Export only the three companion fields into a user-selected JSON file.

    Existing files aren't overwritten unless the UI explicitly passes overwrite=True.
    An exclusive create prevents a race between checking a destination and writing it.
    """
    raw = _encode(prefs)
    target = Path(destination)
    if overwrite is True:
        # Do not follow a symlink or replace a directory, even with confirmation.
        try:
            if not stat.S_ISREG(target.lstat().st_mode):
                raise ValueError("Expected a regular destination file")
        except FileNotFoundError:
            pass
        _atomic_write(target, raw)
        return
    created = False
    try:
        with target.open("xb") as handle:
            created = True
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        if created:
            target.unlink(missing_ok=True)
        raise
