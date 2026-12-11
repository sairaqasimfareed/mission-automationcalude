"""Muse's attachment video card (2026-12-11): a finished clip with no <video> element is still found."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

pw = pytest.importorskip("playwright.sync_api")

from src.providers.muse.real_adapter import MuseRealUIAdapter  # noqa: E402

TAIL = "main subject centered and fully inside the frame."


def _card(message_id: str, *, ready: bool) -> str:
    inner = (
        '<img aria-hidden="true" src="data:image/gif;base64,R0lGODlhAQABAAAAACw=">'
        if ready
        else '<div data-testid="chat-video-placeholder" aria-hidden="true"></div>'
    )

    return (
        f'<div data-message-item="true" data-message-id="{message_id}" data-message-role="assistant">'
        '<div data-testid="hatch-chat-attachment-presentation-video">'
        f'<div role="button" aria-label="Open animated video {message_id}.mp4">{inner}'
        "<span>Video duration: 0:08</span></div></div>"
        '<button aria-label="More options"></button></div>'
    )


def _prompt(text: str) -> str:
    return f'<div data-message-item="true" data-message-role="user"><p>{text} {TAIL}</p></div>'


def _attempt() -> Any:
    return SimpleNamespace(
        id="a1",
        profile_id="p1",
        request=SimpleNamespace(prompt=f"Scene two prompt. {TAIL}"),
    )


def _adapter() -> MuseRealUIAdapter:
    adapter = object.__new__(MuseRealUIAdapter)
    adapter._known_video_srcs_at_submit = {}
    adapter._resolved_video_src = {}

    return adapter


@pytest.fixture()
def page() -> Any:
    with pw.sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(channel="chrome")
        except Exception:  # noqa: BLE001
            try:
                browser = playwright.chromium.launch()
            except Exception as error:  # noqa: BLE001
                pytest.skip(f"no browser available: {error}")

        yield browser.new_page()
        browser.close()


def test_a_new_finished_card_after_the_prompt_is_found_and_old_ones_are_not(
    page: Any,
) -> None:
    page.set_content(
        "<body>"
        + _prompt("Scene one.")
        + _card("old-1", ready=True)
        + _prompt("Scene two.")
        + _card("new-2", ready=True)
        + "</body>"
    )
    adapter = _adapter()
    attempt = _attempt()
    # at submit time only the old card existed
    adapter._known_video_srcs_at_submit["p1"] = {"card:old-1"}

    found = adapter._latest_assistant_video(page, attempt)

    assert found is not None
    assert "new-2" in found.get_attribute("aria-label")
    assert adapter._resolved_video_src["a1"] == "card:new-2"
    # later polls re-find the same card by its message id
    again = adapter._latest_assistant_video(page, attempt)
    assert again is not None and "new-2" in again.get_attribute("aria-label")


def test_a_card_still_loading_is_not_reported_finished(page: Any) -> None:
    page.set_content(
        "<body>" + _prompt("Scene two.") + _card("new-2", ready=False) + "</body>"
    )
    adapter = _adapter()
    adapter._known_video_srcs_at_submit["p1"] = set()

    assert adapter._latest_assistant_video(page, _attempt()) is None


def test_known_cards_are_part_of_the_submit_snapshot(page: Any) -> None:
    page.set_content(
        "<body>" + _prompt("Scene one.") + _card("old-1", ready=True) + "</body>"
    )

    assert MuseRealUIAdapter._current_video_srcs(page) == {"card:old-1"}
