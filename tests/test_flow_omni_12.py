"""
"Omni 1.2 Flash" (2026-11-15), the fourth Flow clip profile: any whole-second clip from 3 to 15 s, chosen with
a "Length" slider instead of 4s/6s/8s radios. Also covers the "Leaving 5 Dec" note Flow now shows under a model
it is about to retire, which made the exact-name model lookup find nothing and stopped every generation.
"""

from __future__ import annotations

import pytest

from src.models.google_flow_generation import GoogleFlowGenerationState
from src.models.video_provider import VideoProvider
from src.providers.google_flow.clip_profile import (
    OMNI,
    OMNI_12,
    STANDARD,
    flow_clip_profile_for,
)
from src.providers.google_flow.locators import (
    OMNI_12_DURATIONS_SECONDS,
    VERIFIED_MODEL_FAMILIES,
    model_option_name_pattern,
)
from src.services.video_provider_rules import merge_target_seconds, rules_for
from tests.test_google_flow_real_adapter import (
    _adapter,
    _attempt,
    _authenticated_page,
    _FakeLocator,
    _request,
)

_OMNI_12 = VideoProvider.GOOGLE_FLOW_OMNI_12

# ------------------------------------------------------------------ the profile


def test_the_profile_offers_every_whole_second_from_3_to_15() -> None:
    assert OMNI_12.durations == tuple(range(3, 16))
    assert OMNI_12.durations == OMNI_12_DURATIONS_SECONDS
    assert OMNI_12.model_family == "Omni 1.2 Flash"
    assert OMNI_12.references_need_max_duration is False
    assert flow_clip_profile_for(_OMNI_12) is OMNI_12
    assert flow_clip_profile_for(VideoProvider.GOOGLE_FLOW_OMNI) is OMNI
    assert flow_clip_profile_for(VideoProvider.GOOGLE_FLOW) is STANDARD


def test_a_clip_is_rounded_up_to_the_next_whole_second() -> None:
    assert OMNI_12.clamp(1.5) == 3
    assert OMNI_12.clamp(3.0) == 3
    assert OMNI_12.clamp(7.2) == 8
    assert OMNI_12.clamp(15.0) == 15
    assert OMNI_12.clamp(20.0) == 15


def test_a_scene_longer_than_15_seconds_is_split_into_clips_that_cover_it() -> None:
    parts = OMNI_12.plan(22.0)

    assert len(parts) == 2
    assert sum(parts) >= 22.0
    assert max(parts) <= 15.0
    assert OMNI_12.plan(9.4) == [10.0]


def test_the_new_provider_is_a_flow_omni_provider() -> None:
    assert _OMNI_12.is_flow is True
    assert _OMNI_12.is_omni is True
    assert VideoProvider.GOOGLE_FLOW_OMNI.is_omni is True
    assert VideoProvider.GOOGLE_FLOW.is_omni is False
    assert VideoProvider.MUSE.is_flow is False
    assert VideoProvider.MUSE.is_omni is False


def test_the_rules_describe_the_new_model() -> None:
    rules = rules_for(_OMNI_12)

    assert rules.display_name == "Google Flow (Omni 1.2)"
    assert "Omni 1.2 Flash" in rules.summary
    assert "3 to 15" in rules.summary
    assert rules.max_single_clip_seconds == 15.0
    assert merge_target_seconds(_OMNI_12) == 14.0
    assert rules.single_clip_seconds(5.2) == 6.0


def test_the_new_model_is_offered_in_the_account_model_list() -> None:
    assert "Omni 1.2 Flash" in VERIFIED_MODEL_FAMILIES


# ------------------------------------------------- "Leaving 5 Dec" in a model's name


@pytest.mark.parametrize(
    ("wanted", "shown"),
    [
        ("Omni 1.1 Flash", "Omni 1.1 Flash"),
        ("Omni 1.1 Flash", "Omni 1.1 Flash Leaving 5 Dec"),
        ("Veo 3.1 - Fast", "Veo 3.1 - Fast\nLeaving 5 Dec"),
        ("Veo 3.1 - Lite", "Veo 3.1 - Lite"),
        ("Omni 1.2 Flash", "  Omni 1.2 Flash "),
    ],
)
def test_a_models_row_matches_with_or_without_the_leaving_note(
    wanted: str, shown: str
) -> None:
    assert model_option_name_pattern(wanted).search(shown) is not None


@pytest.mark.parametrize(
    ("wanted", "shown"),
    [
        ("Veo 3.1 - Lite", "Veo 3.1 - Lite [Lower Priority]"),
        ("Omni 1.1 Flash", "Omni 1.2 Flash"),
        ("Omni 1.2 Flash", "Omni 1.1 Flash Leaving 5 Dec"),
        ("Veo 3.1 - Fast", "Veo 3.1 - Quality Leaving 5 Dec"),
    ],
)
def test_a_different_model_never_matches(wanted: str, shown: str) -> None:
    assert model_option_name_pattern(wanted).search(shown) is None


def test_a_model_with_a_leaving_note_is_still_selected_on_submit() -> None:
    page = _authenticated_page()
    page.register_role("button", "Select model family", _FakeLocator())
    row = _FakeLocator()
    page.register_role("menuitem", "Omni 1.1 Flash Leaving 5 Dec", row)
    adapter = _adapter(page)
    request = _request(execution_settings={"model_family": "Omni 1.1 Flash"})

    result = adapter.submit(request, _attempt(request))

    assert result.state == GoogleFlowGenerationState.GENERATING
    assert row.click_calls == 1


# ------------------------------------------------------- the Length slider (real browser)


def _chromium_available() -> bool:
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            playwright.chromium.launch(headless=True).close()

        return True
    except Exception:
        return False


requires_chromium = pytest.mark.skipif(
    not _chromium_available(), reason="No headless Chromium on this machine."
)

# A stand-in for the settings popover's Length row: a native range slider 3..15 and the "N sec" label.
_SLIDER_PAGE = """
<div><span>Length</span> <span id="shown">3 sec</span></div>
<input id="length" type="range" min="3" max="15" step="1" value="3" role="slider"
       aria-label="Length" aria-valuemin="3" aria-valuemax="15" aria-valuenow="3">
<script>
  const input = document.getElementById('length');
  input.addEventListener('input', () => {
    document.getElementById('shown').textContent = input.value + ' sec';
    input.setAttribute('aria-valuenow', input.value);
  });
</script>
"""


def _adapter_without_browser():  # type: ignore[no-untyped-def]
    return _adapter(_authenticated_page())


@requires_chromium
@pytest.mark.parametrize("seconds", [3, 4, 9, 15])
def test_the_length_slider_is_set_to_the_requested_seconds(seconds: int) -> None:
    from playwright.sync_api import sync_playwright

    adapter = _adapter_without_browser()

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.set_content(_SLIDER_PAGE)

        adapter._set_length_slider(page, seconds)  # noqa: SLF001

        assert page.locator("#length").input_value() == str(seconds)
        assert page.locator("#shown").text_content() == f"{seconds} sec"
        browser.close()


# What the real page does (live, 2026-11-15): the slider has no aria-valuenow and the label reads "7 Sec".
_REAL_LIKE_SLIDER_PAGE = """
<div><span>Length</span> <span id="shown">3 Sec</span></div>
<input id="length" type="range" min="3" max="15" step="1" value="3" role="slider">
<script>
  const input = document.getElementById('length');
  input.addEventListener('input', () => {
    document.getElementById('shown').textContent = input.value + ' Sec';
  });
</script>
"""


@requires_chromium
def test_the_slider_is_read_back_from_its_label_when_it_has_no_aria_value() -> None:
    from playwright.sync_api import sync_playwright

    adapter = _adapter_without_browser()

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.set_content(_REAL_LIKE_SLIDER_PAGE)

        adapter._set_length_slider(page, 7)  # noqa: SLF001

        assert page.locator("#shown").text_content() == "7 Sec"
        browser.close()


@requires_chromium
@pytest.mark.parametrize("seconds", [2, 16, 0])
def test_a_length_outside_3_to_15_is_refused(seconds: int) -> None:
    from playwright.sync_api import sync_playwright

    from src.providers.google_flow.real_adapter import _FlowSettingsUnavailableError

    adapter = _adapter_without_browser()

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.set_content(_SLIDER_PAGE)

        with pytest.raises(_FlowSettingsUnavailableError, match="3 to 15"):
            adapter._set_length_slider(page, seconds)  # noqa: SLF001

        browser.close()


@requires_chromium
def test_a_page_with_no_length_slider_fails_instead_of_guessing() -> None:
    from playwright.sync_api import sync_playwright

    from src.providers.google_flow.real_adapter import _FlowSettingsUnavailableError

    adapter = _adapter_without_browser()

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.set_content("<div>Length 3 sec</div>")

        with pytest.raises(_FlowSettingsUnavailableError, match="no Length slider"):
            adapter._set_length_slider(page, 8)  # noqa: SLF001

        browser.close()


@requires_chromium
def test_a_slider_that_ignores_every_attempt_is_reported_not_trusted() -> None:
    from playwright.sync_api import sync_playwright

    from src.providers.google_flow.real_adapter import _FlowSettingsUnavailableError

    adapter = _adapter_without_browser()

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        # A slider that never changes what it shows, whatever is pressed or set.
        page.set_content(
            '<div id="shown">3 sec</div><div role="slider" tabindex="0" aria-valuenow="3"></div>'
        )

        with pytest.raises(_FlowSettingsUnavailableError, match="did not read back"):
            adapter._set_length_slider(page, 8)  # noqa: SLF001

        browser.close()


# What the real page really is (live, 2026-11-17): the slider runs 0 to 12, the label shows that number plus
# 3, the Home key does not reset it, and it starts wherever the last clip left it.
_OFFSET_SLIDER_PAGE = """
<div><span>Length</span> <span id="shown">9 Sec</span></div>
<input id="length" type="range" min="0" max="12" step="1" value="6" aria-label="Length">
<script>
  const input = document.getElementById('length');
  input.addEventListener('keydown', (event) => { if (event.key === 'Home') event.preventDefault(); });
  input.addEventListener('input', () => {
    document.getElementById('shown').textContent = (Number(input.value) + 3) + ' Sec';
  });
</script>
"""


@requires_chromium
@pytest.mark.parametrize("seconds", [3, 6, 9, 12, 15])
def test_a_slider_numbered_from_zero_still_lands_on_the_requested_seconds(
    seconds: int,
) -> None:
    from playwright.sync_api import sync_playwright

    adapter = _adapter_without_browser()

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.set_content(_OFFSET_SLIDER_PAGE)

        adapter._set_length_slider(page, seconds)  # noqa: SLF001

        assert page.locator("#shown").text_content() == f"{seconds} Sec"
        assert page.locator("#length").input_value() == str(seconds - 3)
        browser.close()
