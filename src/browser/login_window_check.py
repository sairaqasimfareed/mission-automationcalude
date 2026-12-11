"""Finds a leftover sign-in Chrome that would collide with generation (2026-12-11).

"Open Login" starts the operator's real Chrome on a provider profile folder. If that window is left open and the
app then drives the SAME folder for generation, the two fight over it: the app loses its own window ("Target
page, context or browser has been closed") and the attempt gets stuck. A sign-in window is a top-level Chrome
whose --user-data-dir is one of the provider profile folders and which has no --remote-debugging-pipe (the
windows the app drives itself are started with the pipe).
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

_USER_DATA_DIR = re.compile(r'--user-data-dir=(?:"([^"]+)"|(\S+))')

DEFAULT_ROOTS: tuple[tuple[str, Path], ...] = (
    ("Muse", Path("data/muse_profiles")),
    ("Google Flow", Path("data/google_flow_profiles")),
)


@dataclass(frozen=True)
class LoginWindow:
    provider: str
    profile_id: str
    process_id: int


def _chrome_command_lines() -> list[tuple[int, str]]:
    """(process id, command line) of every running chrome.exe. Empty when it cannot be read."""

    if sys.platform != "win32":
        return []

    script = (
        "Get-CimInstance Win32_Process -Filter \"name='chrome.exe'\" | "
        "Select-Object ProcessId,CommandLine | ConvertTo-Json -Compress"
    )

    try:
        result = subprocess.run(  # noqa: S603
            [
                "powershell",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                script,
            ],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        data = json.loads(result.stdout) if result.stdout.strip() else []
    except (OSError, subprocess.SubprocessError, ValueError):
        return []

    rows = [data] if isinstance(data, dict) else data

    return [
        (int(row["ProcessId"]), str(row["CommandLine"]))
        for row in rows
        if isinstance(row, dict) and row.get("CommandLine")
    ]


def find_login_windows(
    *,
    roots: Sequence[tuple[str, Path]] = DEFAULT_ROOTS,
    command_lines: Sequence[tuple[int, str]] | None = None,
    app_driven: bool = False,
) -> list[LoginWindow]:
    """Sign-in Chrome windows currently open on a provider profile folder (never raises).
    With app_driven=True: the windows the app itself drives on those folders instead."""

    lines = _chrome_command_lines() if command_lines is None else list(command_lines)
    resolved = [(name, root.resolve()) for name, root in roots]
    found: list[LoginWindow] = []

    for process_id, command in lines:
        if "--type=" in command or (
            ("--remote-debugging-pipe" in command) != app_driven
        ):
            continue

        match = _USER_DATA_DIR.search(command)

        if match is None:
            continue

        try:
            directory = Path(match.group(1) or match.group(2)).resolve()
        except OSError:
            continue

        for provider, root in resolved:
            if directory.parent == root:
                found.append(LoginWindow(provider, directory.name, process_id))

    return found


def login_window_message(windows: Sequence[LoginWindow]) -> str:
    names = ", ".join(sorted({f"{w.provider} account {w.profile_id}" for w in windows}))

    return (
        f"A sign-in Chrome window is still open ({names}). Generating while it is open makes the app lose its "
        "own browser window and the clip gets stuck.\n\nClose that Chrome window completely (check the system "
        "tray too), then try again."
    )


def app_window_message(windows: Sequence[LoginWindow]) -> str:
    names = ", ".join(sorted({f"{w.provider} account {w.profile_id}" for w in windows}))

    return (
        f"The app has its own browser window open on this account ({names}) - a generation may be running. "
        "Opening the sign-in window now can make the app lose that window and leave the clip stuck.\n\n"
        "Open the sign-in window anyway?"
    )
