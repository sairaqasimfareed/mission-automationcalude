from __future__ import annotations

import re

from pydantic import BaseModel

# GF-4/section 15, "Settings mapping": "Keep the mapping between
# canonical execution settings and visible Flow controls inside the
# Google Flow adapter/settings module. Do not leak UI labels
# throughout the application."
#
# IMPORTANT, read before ever pointing this at the real product: every
# selector below targets tests/fixtures/fake_flow_ui.html, a local
# fixture built for this initiative's own fake-Flow test harness
# (GF-16) - NOT Google Flow's real, current DOM. These defaults exist
# so GoogleFlowUIAdapter's actual logic (preflight, settings
# verification, prompt insertion, analyze/confirm handling, UI_CHANGED
# detection) is genuinely exercised against a real running browser
# instead of shipping completely untested. Before any real-account use
# (GF-17), construct a GoogleFlowLocators instance pointed at Google
# Flow's real, verified selectors - prefer semantic roles/accessible
# names/stable visible text over raw CSS selectors when doing so, per
# this phase's own guidance.
#
# What IS now verified, by actually visiting the public marketing
# page (no login involved - nothing here required or used a
# credential): the real base URL is https://flow.google.com (see
# VERIFIED_FLOW_BASE_URL below); it correctly redirects an
# unauthenticated visitor to Google's own standard OAuth sign-in at
# accounts.google.com, matching this whole initiative's "normal
# browser authentication experience" design exactly. What remains
# unverified: the authenticated app's actual DOM once signed in - that
# needs a human to complete the real Google sign-in themselves (GF-13's
# own Open Login button), which is exactly where the next real step in
# GF-17's certification picks up.
VERIFIED_FLOW_BASE_URL = "https://flow.google.com"

# What is now ALSO verified, 2026-09-07: a human signed in for real
# (via the manual sign-in bootstrap, src/browser/manual_signin_bootstrap.py)
# and, with an explicit one-time go-ahead, one real prompt was
# genuinely submitted and generated against the real product - the
# full write-up (real accessible names/roles, the real settings
# popover's vocabulary, the real generating/completed/edit-view
# structure) is docs/GOOGLE_FLOW_REAL_UI_FINDINGS.md. The constants
# and GoogleFlowRealAccessibleNames below capture those verified facts
# as real code, not just prose - matching VERIFIED_FLOW_BASE_URL's own
# precedent - but do NOT yet change GoogleFlowUIAdapter's actual
# behavior: the real settings UI is a popover of radio-button groups,
# not the <select> dropdown GoogleFlowLocators/the fake fixture below
# assume, so wiring these in needs new adapter interaction logic (open
# the popover, click the matching radio), not just new locator
# strings - tracked as the next step, not yet built.

VERIFIED_MODEL_FAMILIES: tuple[str, ...] = (
    "Omni 1.2 Flash",
    "Omni 1.1 Flash",
    "Veo 3.1 - Lite",
    "Veo 3.1 - Fast",
    "Veo 3.1 - Quality",
    # Confirmed real, separate option (not a suffix on "Veo 3.1 -
    # Lite" - both appear as their own distinct rows in a real
    # settings popover) - a lower-priority-queue variant of the same
    # base model, real label including the brackets.
    "Veo 3.1 - Lite [Lower Priority]",
)

# Confirmed by the account owner: their account's unlimited
# (non-credit-metered) generation tier runs on this model, with the
# "Agent" toggle left off - "Omni 1.1 Flash" (the real product's own
# default, and what this session's one real test generation used) is
# metered instead (12 real Google One AI credits for a 360p/8s/x2
# submission).
RECOMMENDED_UNLIMITED_MODEL_FAMILY = "Veo 3.1 - Lite"

VERIFIED_RESOLUTIONS: tuple[str, ...] = ("360p", "720p")
# Real-world finding, 2026-09-14: confirmed directly by the account
# owner against a real settings popover (screenshot) for "Veo 3.1 -
# Lite [Lower Priority]" (RECOMMENDED_UNLIMITED_MODEL_FAMILY's close
# sibling, and the only model this codebase's real generation has
# actually been tested against) - the duration row shows exactly
# 4s/6s/8s, no 10s. The previous (4, 6, 8, 10) here was wrong for this
# model - a real submission requesting 10s failed with
# FLOW_SETTINGS_UNAVAILABLE every time. Not verified whether a
# different model family (e.g. "Veo 3.1 - Lite" without the
# [Lower Priority] suffix) offers a different set - this constant
# reflects only what has actually been observed.
VERIFIED_DURATIONS_SECONDS: tuple[int, ...] = (4, 6, 8)


# Confirmed live by the account owner, 2026-10-18, on a real settings popover for "Omni 1.1 Flash": the
# duration row is 4s/6s/8s/10s, and image ingredients (reference images) stay attachable at 4s and 6s -
# unlike the older model above, which refuses them below 8s. 4s costs 7 credits, 6s costs 10.
OMNI_FLASH_MODEL_FAMILY = "Omni 1.1 Flash"
OMNI_FLASH_DURATIONS_SECONDS: tuple[int, ...] = (4, 6, 8, 10)


# Seen live by the account owner, 2026-11-15: "Omni 1.2 Flash" has no duration radios. Its length is a
# slider named "Length" (shown as "3 sec") that runs from 3 to 15 seconds, one second per step. Everything
# else in its settings popover is the same as the other models.
OMNI_12_MODEL_FAMILY = "Omni 1.2 Flash"
OMNI_12_MIN_SECONDS = 3
OMNI_12_MAX_SECONDS = 15
OMNI_12_DURATIONS_SECONDS: tuple[int, ...] = tuple(
    range(OMNI_12_MIN_SECONDS, OMNI_12_MAX_SECONDS + 1)
)

# Models whose length is chosen with the "Length" slider instead of 4s/6s/8s radios.
SLIDER_LENGTH_MODEL_FAMILIES: frozenset[str] = frozenset({OMNI_12_MODEL_FAMILY})


def model_option_name_pattern(model_family: str) -> re.Pattern[str]:
    """The accessible name of a model's row in Flow's model list.

    Flow adds a red note under a model that is about to be retired ("Leaving 5 Dec", 2026-11-15), and
    that note becomes part of the row's accessible name - so "Omni 1.1 Flash" is really read as
    "Omni 1.1 Flash Leaving 5 Dec", and an exact name match found no such model and stopped every
    generation. Only that one note is allowed after the name: "Veo 3.1 - Lite" must still not match
    "Veo 3.1 - Lite [Lower Priority]", which is a different model."""

    return re.compile(
        rf"^\s*{re.escape(model_family)}(?:\s+Leaving\b.*)?\s*$", re.DOTALL
    )


def clamp_to_durations(requested_seconds: float, durations: tuple[int, ...]) -> int:
    """Round UP to the nearest length in `durations` that still covers the request (see
    clamp_to_verified_duration for why up, never down); the longest if none does."""

    at_or_above = [value for value in durations if value >= requested_seconds]

    return min(at_or_above) if at_or_above else max(durations)


def clamp_to_verified_duration(requested_seconds: float) -> int:
    """
    Google Flow only accepts VERIFIED_DURATIONS_SECONDS - requesting
    anything else (e.g. 7s) fails with FLOW_SETTINGS_UNAVAILABLE.
    Round UP to the closest verified value that is still >= the
    request, rather than passing a raw estimate straight through.

    Deliberately the ONE place this clamp is computed - real-world
    finding, 2026-09-14: scene_video_generation_service.py used to
    compute this independently at real submission time while
    CinematicPromptCompilationService's compiled prompt text (baked in
    far earlier, at Production Plan Phase 4) stated the shot plan's
    raw, unclamped duration - so a compiled prompt could say "Duration:
    7 seconds" while the real submission that followed actually
    requested 8s, a real self-contradiction inside the same prompt a
    human/Veo would read. Both call sites now use this single function
    so the number stated in a compiled prompt always matches what gets
    requested.

    Real-world finding, 2026-09-18: rounding to the NEAREST verified
    value (the original policy) can round DOWN - e.g. a scene planned
    at 4.8s clamped to 4s - silently handing the video less screen
    time than the scene was actually planned/narrated for, on top of
    (and indistinguishable from) any real narration-overshoot. Since a
    real narration only ever needs MORE room, never less, rounding up
    is the only direction that can't itself cause an overshoot -
    excess space beyond the narration is harmless, a video clip
    shorter than what was planned is not.
    """

    return clamp_to_durations(requested_seconds, VERIFIED_DURATIONS_SECONDS)


# How many video variations one submission generates for the same
# prompt - confirmed by the account owner NOT to be a credit
# multiplier by itself; the real settings popover shows one combined
# credit cost for the whole submission (see
# docs/GOOGLE_FLOW_REAL_UI_FINDINGS.md section 4).
VERIFIED_VARIATION_COUNTS: tuple[int, ...] = (1, 2, 3, 4)
VERIFIED_ASPECT_RATIOS: tuple[str, ...] = ("16:9", "9:16")


class GoogleFlowRealAccessibleNames(BaseModel):
    """
    Real, verified accessible names/roles for the authenticated
    product's actual controls - captured via Playwright's own ARIA
    snapshot (locator.aria_snapshot()) against a real signed-in
    session, never the fake fixture.

    Deliberately a SEPARATE model from GoogleFlowLocators below (whose
    fields remain fixture-only, and are still what
    GoogleFlowUIAdapter's tested logic actually drives) rather than
    overwriting it - wiring these into real adapter behavior is a
    disclosed, tracked next step (see
    docs/GOOGLE_FLOW_REAL_UI_FINDINGS.md section 8), not done here.
    Each string here is an accessible NAME - pair with Playwright's
    own role= selector syntax or get_by_role(), not raw CSS, except
    prompt_input_css (the prompt box has no ARIA role at all).
    """

    new_project_button: str = "New project"
    open_project_link: str = "Open project"

    # The prompt box is a ProseMirror rich-text editor
    # (<flow-rich-text-editor class="prompt-input">), not a plain
    # <textarea> - it has no ARIA role, so CSS remains the right tool
    # for this one control specifically.
    prompt_input_css: str = ".prompt-input .ProseMirror"
    clear_prompt_button: str = "Clear prompt"
    add_ingredients_button: str = "Add ingredients to the prompt box"
    # Real-world finding, 2026-09-20: confirmed via a real, live
    # walkthrough of the "Add ingredients" flow this session (the
    # exact ingredient-attachment flow the class docstring's own
    # "seen but never opened" gap referred to) - clicking
    # add_ingredients_button opens a real asset picker panel (tabs:
    # All/Images/Videos/Voices/Characters/Avatars/Uploads, search,
    # sort); upload_media_button triggers a real native OS file
    # picker (a real <input type="file">, confirmed automatable via
    # Playwright's expect_file_chooser()); selecting an uploaded
    # asset shows a preview with add_to_prompt_button, which attaches
    # it - confirmed by a small thumbnail/chip appearing above the
    # prompt text box. Button text is directly readable from the real
    # screenshots this session captured, unlike prior findings in
    # this file that came from a DevTools ARIA-snapshot inspection -
    # still real, live-product evidence, just a different capture
    # method. reference_attached_indicator_css was originally a
    # best-effort guess (no DOM/DevTools inspection, only a visual
    # screenshot) - now superseded, 2026-09-21, by this phase's own
    # real verification check: a live DOM dump taken right after
    # clicking add_to_prompt_button showed the guess (".prompt-input
    # img") was wrong - the attached thumbnail is NOT inside the
    # prompt editor at all. The real structure is
    # <div class="prompt-top-row has-ingredient-bar"> containing two
    # SIBLINGS: <flow-ingredient-bar class="prompt-ingredient-bar">
    # (holding <flow-image-ingredient-chip><button aria-label=
    # "Ingredient"><div class="chip-image-wrapper"><img
    # class="chip-image" alt="Ingredient image">) and, separately,
    # <flow-rich-text-editor class="prompt-input"> (the text box
    # itself, unrelated to the chip). The same verification session
    # also found a real, separate constraint: Flow refuses image
    # ingredients outright at 4s/6s ("You cannot use image ingredients
    # with the currently selected duration") - only 8s (the max
    # verified bucket) currently accepts one, confirmed directly by
    # the account owner watching the live browser.
    upload_media_button: str = "Upload media"
    # Real-world finding, 2026-09-21 (Phase 4's own real two-scene
    # continuity check - four separate live failures before the real
    # root cause was identified, the last one diagnosed directly by
    # the account owner watching it happen): Flow's own picker panel
    # defaults its selected/"active" row to the most recently
    # GENERATED VIDEO, completely independent of whatever file was
    # just uploaded - a generic accessible-name search for "Add to
    # prompt", and even an explicit click on whichever row Flow marks
    # "active", both inherit that wrong default whenever a video was
    # created more recently than the upload (routinely true right
    # after an earlier scene's own real generation - exactly this
    # phase's own two-scene scenario). The only reliable target,
    # confirmed via a live DOM dump of the real picker overlay
    # (<flow-add-menu-popover-content>), is the row matching the
    # uploaded file's OWN FILENAME (this codebase always generates a
    # unique, hash-suffixed one, so name collisions with unrelated
    # earlier uploads are not a real risk) - see
    # _attach_reference_assets' own matching_rows/ready_row logic.
    # Once that row is clicked, a *detail pane*
    # (<flow-add-menu-detail-pane>) shows a live preview of it, and
    # ITS OWN "Add to prompt" button - class "detail-add-to-prompt-btn"
    # - is what actually attaches that specific asset; scoping to this
    # class instead of a page-wide accessible-name search removes any
    # ambiguity about which control is meant.
    add_to_prompt_button_css: str = ".detail-add-to-prompt-btn"
    # Real-world finding, 2026-09-21 (same real verification session,
    # confirmed directly by the account owner manually walking through
    # a real, successful attachment while narrating the real UI
    # timing): a freshly selected asset shows a real loading spinner
    # in the detail pane's preview box while Flow finishes rendering
    # it, and "Add to prompt" only genuinely attaches the right asset
    # once that finishes. detail_preview_image_css is that real
    # "rendering finished" signal to wait on before ever clicking
    # add_to_prompt_button_css - the <img> only appears once the
    # detail pane has a genuine, loaded preview.
    detail_preview_image_css: str = ".detail-preview-image"
    reference_attached_indicator_css: str = ".prompt-ingredient-bar img.chip-image"
    agent_toggle_button: str = "Agent"
    settings_trigger_button: str = "Settings trigger"
    select_model_family_button: str = "Select model family"
    start_generation_button: str = "Start generation"

    generated_video_thumbnail: str = "Generated video thumbnail"
    all_media_nav_item: str = "All media"
    # Real-world finding, 2026-09-14 (supersedes the 2026-09-11 finding
    # this used to describe - a hover-revealed "More options" button
    # then a Download menuitem then a further Animated GIF/Original
    # size/Upscaled/4K submenu - which no longer matches the real
    # product): confirmed directly via a real DevTools inspection, the
    # real download control is a single, always-visible button with
    # this exact aria-label, living inside a real <flow-batch-info>
    # element (one per completed batch/tile, alongside sibling
    # "Reuse prompt"/"Trash batch" buttons) - no hover, no submenu,
    # fires a real download on one click.
    download_batch_button: str = "Download"
    # The label before Flow renamed it (2026-10-21): still accepted, so an older Flow page keeps working.
    download_batch_button_legacy: str = "Download batch"

    # Real-world finding, 2026-09-28: confirmed via a real DevTools
    # inspection that a still-generating batch's own <flow-batch-info>
    # only carries "Download batch"/"Reuse prompt" - no "Trash batch"
    # button yet, unlike a genuinely completed one, which has all
    # three. Real Flow prepends a new tile to the grid the moment
    # generation STARTS, not once it finishes (confirmed directly: a
    # real tile showing a live "14%" progress overlay sat above an
    # already-completed one). This button's presence is the real,
    # positive evidence the CURRENT attempt's own tile (still always
    # identified by position - topmost overall) has actually finished
    # - see real_adapter.py's _current_batch_if_complete() for the
    # real-world correction on how this is used (position first,
    # completeness checked on that same tile - never search-then-
    # filter for any completed batch, which can return an older,
    # unrelated one instead).
    trash_batch_button: str = "Move batch to bin"
    # The label before Flow renamed it (2026-10-21; confirmed from a live page: its buttons are "Reuse
    # prompt", "Download" and "Move batch to bin"): still accepted.
    trash_batch_button_legacy: str = "Trash batch"

    # Agent settings (docs/GOOGLE_FLOW_REAL_UI_FINDINGS.md section 4a):
    # confirmed to be the SAME "Settings trigger" popover, showing this
    # content instead of the normal per-generation controls once Agent
    # mode is on - not a separate entry point.
    confirm_before_generating_always_radio: str = "Always"
    confirm_before_generating_never_radio: str = "Never"
    save_settings_button: str = "Save"


class GoogleFlowLocators(BaseModel):
    """Every selector the Google Flow adapter needs, in one place."""

    auth_required_banner: str = "#auth-required-banner"

    prompt_input: str = "#prompt-input"
    model_family_select: str = "#model-family-select"
    reference_drop_zone: str = "#reference-drop-zone"
    reference_attached_label: str = "#reference-attached-label"
    generate_button: str = "#generate-button"

    analysis_panel: str = "#analysis-panel"
    confirm_button: str = "#confirm-button"

    generation_panel: str = "#generation-panel"

    result_panel: str = "#result-panel"
    result_status: str = "#result-status"
    download_link: str = "#download-link"
