"""Read-only local Windows inventory for the standalone dashboard.

No privilege elevation, remote targets, network configuration, process
command lines, addresses, paths, or remediation. Categories can fail independently.
"""
from __future__ import annotations

import json
import ntpath
import os
import platform
import subprocess
from collections.abc import Callable
from typing import Any

TIMEOUT_SECONDS = 8
MAX_OUTPUT = 2_000_000
# Fixed commands only; select limited fields before serialization.
_COMMANDS = {
    "processes": ("Get-Process -ErrorAction Stop | Select-Object -First 2001 ProcessName,Id", 2000),
    "services": (
        "Get-CimInstance -ClassName Win32_Service -Property Name,State,StartMode -ErrorAction Stop "
        "| Select-Object -First 2001 Name,State,StartMode", 2000
    ),
    "drivers": (
        "Get-CimInstance -ClassName Win32_SystemDriver -Property Name,State,StartMode -ErrorAction Stop "
        "| Select-Object -First 2001 Name,State,StartMode", 2000
    ),
    "adapters": ("Get-NetAdapter -ErrorAction Stop | Select-Object -First 257 Name,Status,LinkSpeed", 256),
}


def _powershell_path() -> str:
    return ntpath.join(
        os.environ.get("SystemRoot", r"C:\Windows"),
        "System32", "WindowsPowerShell", "v1.0", "powershell.exe",
    )


def _command(pipeline: str) -> list[str]:
    script = (
        "$ErrorActionPreference='Stop'; "
        "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false); "
        "$rows=@(" + pipeline + "); ConvertTo-Json -InputObject $rows -Compress -Depth 2"
    )
    return [_powershell_path(), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script]


def _text(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip() or len(value) > 256:
        return None
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        return None
    return value.strip()


def _normalize(category: str, item: Any) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    if category == "processes":
        name = _text(item.get("ProcessName"))
        pid = item.get("Id")
        if not name or type(pid) is not int or not 0 <= pid <= 0xFFFFFFFF:
            return None
        return {"name": name, "pid": pid}
    name = _text(item.get("Name"))
    if not name:
        return None
    if category == "adapters":
        return {"name": name, "status": _text(item.get("Status")),
                "link_speed": _text(item.get("LinkSpeed"))}
    return {"name": name, "state": _text(item.get("State")),
            "start_mode": _text(item.get("StartMode"))}


def _read_category(category: str, runner: Callable[..., Any]) -> tuple[list[dict[str, Any]], list[str], str | None]:
    pipeline, limit = _COMMANDS[category]
    try:
        completed = runner(
            _command(pipeline), capture_output=True, check=False,
            timeout=TIMEOUT_SECONDS, encoding="utf-8-sig", errors="strict",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:
        return [], [], "timeout"
    except (OSError, UnicodeError, ValueError):
        return [], [], "unavailable"
    if completed.returncode != 0:
        # STDERR may contain private paths; never return it.
        return [], [], "access-or-command-failed"
    raw = completed.stdout
    if not isinstance(raw, str) or len(raw) > MAX_OUTPUT:
        return [], [], "invalid-output"
    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, RecursionError, ValueError):
        return [], [], "invalid-output"
    if isinstance(parsed, dict):
        parsed = [parsed]
    if parsed is None:
        parsed = []
    if not isinstance(parsed, list):
        return [], [], "invalid-output"
    notes: list[str] = []
    if len(parsed) > limit:
        notes.append(f"{category}:truncated")
    normalized: list[dict[str, Any]] = []
    dropped = 0
    for item in parsed[:limit]:
        row = _normalize(category, item)
        if row is None:
            dropped += 1
        else:
            normalized.append(row)
    if dropped:
        notes.append(f"{category}:invalid-rows:{dropped}")
    # Missing optional fields remain unknown, not invented states.
    if any(value is None for row in normalized for value in row.values()):
        notes.append(f"{category}:partial-fields")
    if not normalized:
        notes.append(f"{category}:no-rows")
    notes.append(f"{category}:read:{len(normalized)}")
    return normalized, notes, None


def snapshot(*, system: str | None = None, runner: Callable[..., Any] | None = None) -> dict[str, Any]:
    """Point-in-time local inventory, with category-level status.

    Notes and errors are short machine-readable strings, never raw command
    output. Empty lists for failed categories mean unknown, not absence.
    """
    operating_system = system if system is not None else platform.system()
    result: dict[str, Any] = {
        "platform": operating_system,
        "processes": [], "services": [], "drivers": [], "adapters": [],
        "notes": [], "errors": [],
    }
    if operating_system != "Windows":
        result["notes"].append("windows-inventory:unsupported-platform")
        return result
    invoke = subprocess.run if runner is None else runner
    for category in _COMMANDS:
        rows, notes, error = _read_category(category, invoke)
        result[category] = rows
        result["notes"].extend(notes)
        if error is not None:
            result["errors"].append(f"{category}:{error}")
    return result
