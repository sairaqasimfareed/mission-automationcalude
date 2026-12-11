"""Login window warning (2026-12-11): a leftover sign-in Chrome is found, and generation will not start with one."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from collections.abc import Iterator  # noqa: E402
from pathlib import Path  # noqa: E402

import pytest  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from src.browser.login_window_check import (  # noqa: E402
    LoginWindow,
    find_login_windows,
    login_window_message,
)
from tests.test_clip_workspace_view_scene_generation import (  # noqa: E402
    _build_view,
    _FakeSceneVideoGenerationService,
    _find_buttons,
    _job,
)

ROOT = Path("data/muse_profiles")
ROOTS = (("Muse", ROOT),)


def _chrome(directory: str, *flags: str) -> str:
    return f'"C:\\Chrome\\chrome.exe" {" ".join(flags)} --user-data-dir={directory} https://muse.ai'


def test_a_plain_chrome_on_a_profile_folder_is_a_login_window() -> None:
    folder = str((ROOT / "132").resolve())
    lines = [(10, _chrome(folder, "--no-first-run"))]

    assert find_login_windows(roots=ROOTS, command_lines=lines) == [
        LoginWindow("Muse", "132", 10)
    ]


def test_windows_the_app_drives_itself_and_child_processes_are_not_login_windows() -> (
    None
):
    folder = str((ROOT / "132").resolve())
    lines = [
        (1, _chrome(folder, "--remote-debugging-pipe")),
        (2, _chrome(folder, "--type=renderer")),
        (3, _chrome(str(Path("C:/Users/x/AppData/Local/Google/Chrome/User Data")))),
        (4, '"C:\\Chrome\\chrome.exe"'),
    ]

    assert find_login_windows(roots=ROOTS, command_lines=lines) == []
    assert [
        w.process_id
        for w in find_login_windows(roots=ROOTS, command_lines=lines, app_driven=True)
    ] == [1]


def test_a_quoted_folder_with_spaces_is_read() -> None:
    folder = str((ROOT / "a b").resolve())
    line = f'"C:\\Chrome\\chrome.exe" "--user-data-dir={folder}"'.replace(
        '"--user-data-dir=', '--user-data-dir="'
    )

    assert [
        w.profile_id for w in find_login_windows(roots=ROOTS, command_lines=[(5, line)])
    ] == ["a b"]


def test_the_message_names_the_account() -> None:
    assert "Muse account 132" in login_window_message([LoginWindow("Muse", "132", 1)])


@pytest.fixture(scope="module")
def qapp() -> Iterator[QApplication]:
    yield QApplication.instance() or QApplication([])  # type: ignore[misc]


def test_generate_all_does_not_start_while_a_login_window_is_open(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    shown: list[str] = []
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        lambda *a, **k: shown.append(str(a[2])) or QMessageBox.StandardButton.Ok,
    )
    job = _job(1, 2)
    service = _FakeSceneVideoGenerationService()
    view = _build_view(job, service=service)
    view._login_window_check = lambda: [LoginWindow("Muse", "132", 9)]  # noqa: SLF001

    next(b for b in _find_buttons(view) if b.text() == "Generate all scenes").click()

    assert service.generate_all_calls == 0
    assert not view._generation_threads  # noqa: SLF001
    assert shown and "Muse account 132" in shown[0]
