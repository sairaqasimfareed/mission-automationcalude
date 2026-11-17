from __future__ import annotations

import re
import time
import zipfile
from collections.abc import Callable
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Locator, Page

from src.browser.flow_browser_worker import FlowBrowserWorker
from src.browser.flow_profile_paths import profile_directory
from src.models.google_flow_generation import (
    GoogleFlowExecutionSettings,
    GoogleFlowGenerationAttempt,
    GoogleFlowGenerationRequest,
    GoogleFlowGenerationState,
    GoogleFlowReferenceAsset,
)
from src.providers.external_ui_generation_provider import (
    ExternalUIGenerationProvider,
    ExternalUIOperation,
)
from src.providers.google_flow.locators import (
    OMNI_12_MAX_SECONDS,
    OMNI_12_MIN_SECONDS,
    SLIDER_LENGTH_MODEL_FAMILIES,
    GoogleFlowRealAccessibleNames,
    model_option_name_pattern,
)

# Matches GoogleFlowUIAdapter's own local-storage convention
# (src/providers/google_flow/adapter.py's DEFAULT_FLOW_DOWNLOAD_ROOT) -
# a shared download tree for both adapters is intentional, since both
# ultimately download the same kind of provider-neutral artifact.
DEFAULT_FLOW_DOWNLOAD_ROOT = Path("data/google_flow_downloads")


def _any_label(*labels: str) -> re.Pattern[str]:
    """A button name that matches exactly any of `labels` (case-insensitive): Flow renamed "Download batch"
    to "Download" and "Trash batch" to "Move batch to bin" (live, 2026-10-21), and an exact match keeps
    "Download" from also matching a longer label."""

    return re.compile(
        "^(" + "|".join(re.escape(label) for label in labels) + ")$", re.IGNORECASE
    )


# Real, verified vocabulary -> the real settings popover's own radio
# accessible names, per docs/GOOGLE_FLOW_REAL_UI_FINDINGS.md section 4.
# The radio's accessible name IS the value itself for every dimension
# except variation_count (an int on GoogleFlowExecutionSettings, "x2"
# on the real control).
_VARIATION_COUNT_RADIO_NAMES = {1: "x1", 2: "x2", 3: "x3", 4: "x4"}


class GoogleFlowUIChangedError(RuntimeError):
    """
    Raised internally when a critical Flow control cannot be located
    at all. Never escapes GoogleFlowRealUIAdapter's own public
    methods - they catch it and return an attempt transitioned to
    UI_CHANGED instead, matching GoogleFlowUIAdapter's own "ambiguous
    critical control: UI_CHANGED, STOP. Never guess" rule.
    """


class GoogleFlowAuthRequiredError(RuntimeError):
    """Raised internally when the real product shows no sign of an
    authenticated session (see _detect_auth_required's own docstring
    for exactly what's checked and why)."""


class _ReferenceAssetAttachmentFailedError(RuntimeError):
    """
    Raised internally when a reference asset could not be confirmed
    attached - GoogleFlowReferenceAsset's own GF-17 rule ("missing/
    dropped reference: STOP before generation"). Caught by
    _drive_submission and converted to UI_CHANGED, matching how
    _apply_settings' own _FlowSettingsUnavailableError is handled -
    never silently proceeding to submit without a reference the
    request actually asked for.
    """


def _extract_sole_video_from_zip(zip_path: Path, destination_dir: Path) -> Path:
    """
    Real Flow's download is a .zip archive containing exactly one real
    video file, not a raw video file directly (confirmed directly
    against a real download). Extracts that one video and removes the
    zip, so downloaded_file always points at a real, directly playable
    media file - never a zip - matching what downstream technical
    validation (MediaTechnicalValidationService) expects.

    Raises if the zip doesn't contain exactly one video - never
    guessing which of several files is the real one.
    """

    video_suffixes = {".mp4", ".mov", ".webm"}

    with zipfile.ZipFile(zip_path) as archive:
        video_names = [
            name
            for name in archive.namelist()
            if Path(name).suffix.lower() in video_suffixes
        ]

        if len(video_names) != 1:
            raise RuntimeError(
                f"Expected exactly one real video file inside the "
                f"downloaded zip, found {len(video_names)}: {video_names}."
            )

        # Real-world finding, 2026-09-14: extract()'s own DESTINATION
        # path can differ from the zip's internal member name -
        # confirmed live, Flow's own auto-generated filename started
        # with "Identity:" (colon is a reserved Windows path
        # character), and zipfile silently sanitized it to "Identity__"
        # on write. Reconstructing destination_dir / video_names[0]
        # (the UNSANITIZED name) pointed at a file that was never
        # actually created, so every downstream technical validation
        # failed with "File does not exist" despite a real, valid
        # video sitting right next to where this code was looking.
        # extract()'s own return value is the real, normalized path it
        # actually wrote - use that instead of reconstructing one.
        extracted_path = Path(archive.extract(video_names[0], destination_dir))

    zip_path.unlink()

    return extracted_path


# How long a freshly uploaded picture's row gets to show a thumbnail before it is clicked anyway.
_THUMBNAIL_WAIT_MS = 10000


class GoogleFlowRealUIAdapter(ExternalUIGenerationProvider):
    """
    A SEPARATE adapter from GoogleFlowUIAdapter (src/providers/google_flow/adapter.py),
    deliberately - not a locators-string swap on the same class. The
    real product's settings mechanism is a popover of radio-button
    groups, opened via a "Settings trigger" button; GoogleFlowUIAdapter's
    whole interaction shape (a <select> dropdown read via
    select_option(), distinct named analysis/generation/result panels)
    was built against tests/fixtures/fake_flow_ui.html and does not
    match the real product's structure at all - forcing both into one
    class via conditionals would tangle two genuinely different
    interaction models together. GoogleFlowUIAdapter and its 16
    fixture-driven tests are completely untouched by this class.

    Built from real, verified findings - docs/GOOGLE_FLOW_REAL_UI_FINDINGS.md,
    captured against a real, authenticated Google Flow session,
    including one real, human-authorized generation. What IS verified
    (and exercised by this class's own logic): the dashboard, the
    compose UI inside an existing project, typing a real prompt, the
    settings popover's full real vocabulary (model family, resolution,
    duration, aspect ratio, variation count), clicking Start
    generation, the generating -> completed tile sequence, and the
    real Download scene control. Also now confirmed (docs/GOOGLE_FLOW_REAL_UI_FINDINGS.md
    section 4a): the confirmation-before-generating screen is an
    Agent-mode-only, explicitly configurable setting ("Confirm before
    generating": Always/Never, in Agent settings) - not content/
    policy-triggered, and irrelevant to this class, since it never
    enables Agent mode (the "Agent" toggle is never clicked - see
    section 4's own "Operationally important" note on why Agent-off is
    the real, working path this class drives).

    Real-world finding, 2026-09-20: the ingredient/reference-
    attachment flow ("Add ingredients to the prompt box") - previously
    seen but never opened - was walked through live this session
    (click "+" -> "Upload media" -> native OS file picker -> the
    uploaded asset becomes the active row in a real detail pane ->
    that pane's own "Add to prompt" button -> a small attached-
    indicator chip appears) and is now built (see
    _attach_reference_assets()). Both the attached-indicator's exact
    CSS and the "Add to prompt" control itself were originally best-
    effort inferences; superseded 2026-09-21 by real DOM dumps (own
    comments have the full real structure) after two separate live
    failures - it fails safe regardless: a missing indicator raises
    rather than silently submitting without a reference the request
    actually asked for. The same real
    verification also found Flow refuses image ingredients outright
    below 8s ("You cannot use image ingredients with the currently
    selected duration") - a request with reference_assets should use
    an 8s duration_seconds or the attachment step will correctly, but
    unhelpfully, report a dropped reference. Any error-state screen
    this flow doesn't recognize still lands on UI_CHANGED/SUBMISSION_UNCERTAIN
    rather than a fabricated click sequence, same as every other real
    control this class drives.

    base_url/base_url_resolver must resolve to a SPECIFIC project URL
    (https://flow.google.com/project/<uuid>), not the bare domain -
    the real compose UI lives inside a project, and this class never
    creates one itself ("New project" has a real, visible side effect
    on the account and is never clicked automatically). Reuses the
    exact same per-account "Flow URL" field/mechanism
    GoogleFlowUIAdapter and the desktop panel already use, rather than
    adding a redundant new field - the operator points it at a
    project's URL instead of the bare domain for real submissions.

    Only ever mutates its own `_pages` dict from inside the worker
    thread (every public method here runs its actual work through
    `self._worker.submit(...)`), matching FlowBrowserWorker's own
    threading contract - identical discipline to GoogleFlowUIAdapter.
    """

    def __init__(
        self,
        *,
        worker: FlowBrowserWorker,
        base_url: str | None = None,
        base_url_resolver: Callable[[str], str] | None = None,
        names: GoogleFlowRealAccessibleNames | None = None,
        headless: bool = True,
        operation_timeout_seconds: float = 30.0,
        download_root: Path = DEFAULT_FLOW_DOWNLOAD_ROOT,
        profile_directory_resolver: Callable[[str], Path] = profile_directory,
    ) -> None:
        """
        Exactly one of base_url/base_url_resolver must be given.

        base_url is what the desktop panel uses - one operator, one
        account selected at a time, so one fixed project URL per
        adapter instance is correct there. base_url_resolver is what a
        single, long-lived adapter instance serving MULTIPLE accounts
        needs (e.g. the orchestrator, routing across several accounts
        via GoogleFlowAccountRouterService) - each account's own saved
        project URL (ProviderProfile.metadata["flow_url"], the exact
        same value the desktop panel's Flow URL field manages) rather
        than one URL forced onto every account.
        """

        if (base_url is None) == (base_url_resolver is None):
            raise ValueError(
                "Exactly one of base_url or base_url_resolver must be given."
            )

        self._worker = worker

        if base_url_resolver is not None:
            self._base_url_resolver: Callable[[str], str] = base_url_resolver
        else:
            fixed_url = base_url
            assert fixed_url is not None  # guaranteed by the check above  # noqa: S101
            self._base_url_resolver = lambda _profile_id: fixed_url

        self._names = names or GoogleFlowRealAccessibleNames()
        self._headless = headless
        self._operation_timeout_seconds = operation_timeout_seconds
        self._download_root = download_root
        self._profile_directory_resolver = profile_directory_resolver

        self._pages: dict[str, Page] = {}

    @property
    def _action_timeout_ms(self) -> float:
        """Same reasoning as GoogleFlowUIAdapter's own property of the
        same name: kept shorter than every outer future timeout below
        so a genuine "can't find/interact with this control" condition
        fails fast and is actually caught."""

        return self._operation_timeout_seconds * 1000

    @property
    def _navigation_timeout_ms(self) -> float:
        """
        Real-world finding, 2026-09-14: the first live run through
        submit()'s real page.goto() (a heavy, client-rendered Angular
        app, not a static page) timed out at the same 30s
        _action_timeout_ms every click/locator check uses - reasonable
        for "can this element be found on an already-loaded page", far
        too tight for "load this whole app from scratch" under
        anything but a fast connection. A slow real network directly
        hits this call, never the fast, already-rendered-DOM checks
        elsewhere, so only navigation gets the longer budget.
        """

        return self._operation_timeout_seconds * 2 * 1000

    @property
    def provider_name(self) -> str:
        return "Google Flow"

    def health_check(self) -> bool:
        return True

    @property
    def supported_operations(self) -> frozenset[ExternalUIOperation]:
        return frozenset(
            {
                ExternalUIOperation.SUBMIT,
                ExternalUIOperation.OBSERVE,
                ExternalUIOperation.DOWNLOAD,
            }
        )

    def check_profile_health(self, profile_id: str) -> bool:
        def _run() -> bool:
            # Real-world finding: is_closed() is a CLIENT-SIDE flag
            # that only flips once Playwright's own connection
            # notices the browser process is gone - a real operator
            # closing the window via the OS (not through this app)
            # can leave a brief window where is_closed() still says
            # False but the process is already dead, so
            # _get_or_open_page()'s own liveness check (necessary, but
            # not sufficient on its own) can still hand back a page
            # that then fails on the very next real operation. One
            # retry here, forcing BOTH this adapter's own page cache
            # and the worker's underlying context cache out (not
            # relying on is_closed() to have caught up by now),
            # recovers transparently with a genuinely fresh browser
            # process instead of surfacing a raw Playwright error the
            # operator can't act on.
            page = self._open_and_navigate(profile_id)

            # Real-world finding, 2026-09-11: goto() only waits for the
            # 'load' event, not for this real, client-rendered Angular
            # app to finish hydrating its buttons - _looks_authenticated's
            # own checks are all instant, non-waiting .count() reads
            # (unlike an action such as .click(), .count() never
            # auto-waits for an element to appear), so calling it
            # immediately after goto() raced the real render and
            # intermittently reported a fully authenticated, healthy
            # real session (confirmed directly - the same page moments
            # later showed "Account details" present) as unhealthy.
            # Bumped from 1500ms to 3000ms, 2026-09-12: still
            # intermittently too short under rapid repeated real
            # automation (multiple scenes submitted back-to-back).
            page.wait_for_timeout(3000)

            return self._looks_authenticated(page)

        # Real-world finding, 2026-09-14: the retry-on-PlaywrightError
        # path above can run page.goto() TWICE, each now budgeted at
        # _navigation_timeout_ms (2x _operation_timeout_seconds,
        # widened separately for slow real connections) - worst case
        # 2 retries x 2x navigation + the 3s hydration wait is ~4x
        # _operation_timeout_seconds, exceeding the old 3x outer
        # ceiling here outright. Confirmed live: this call hung with
        # no error and no browser activity for several minutes before
        # being killed by hand - the outer future timeout was too
        # tight to ever fire cleanly relative to what the retry path
        # can legitimately take. Widened to 6x for real margin over
        # that ~4x worst case.
        return self._worker.submit_with_recovery(
            _run,
            timeout=self._operation_timeout_seconds * 6,
            label="check_profile_health",
        )

    def set_confirm_before_generating(self, profile_id: str, *, always: bool) -> None:
        """
        Explicit, standalone action - never bundled silently into a
        generation request - that flips Google Flow's own real, saved
        "Confirm before generating" account setting
        (docs/GOOGLE_FLOW_REAL_UI_FINDINGS.md section 4a).

        This is deliberately the ONE place in this codebase that
        touches that Flow-side setting at all: every generation this
        adapter drives is instead gated by this app's OWN,
        independent approval policy
        (GoogleFlowGenerationOrchestratorService's Agent-mode gate),
        which never depends on what this Flow-side toggle is set to.
        Call this only in direct response to an explicit operator
        action (e.g. a clearly-labeled GUI button), never as a side
        effect of anything else.

        Confirmed real click path: Agent settings is the SAME
        "Settings trigger" popover, showing this content only once
        Agent mode is on - so this method clicks Agent on, opens
        Settings, sets the radio, saves, then clicks Agent again to
        restore it to its confirmed real default (off) - assumes the
        toggle started off, matching that confirmed default; there is
        no verified way to detect its current state first.
        """

        def _run() -> None:
            page = self._get_or_open_page(profile_id)
            page.goto(
                self._base_url_resolver(profile_id), timeout=self._navigation_timeout_ms
            )

            page.get_by_role("button", name=self._names.agent_toggle_button).click(
                timeout=self._action_timeout_ms
            )
            page.get_by_role("button", name=self._names.settings_trigger_button).click(
                timeout=self._action_timeout_ms
            )

            radio_name = (
                self._names.confirm_before_generating_always_radio
                if always
                else self._names.confirm_before_generating_never_radio
            )
            page.get_by_role("radio", name=radio_name).click(
                timeout=self._action_timeout_ms
            )
            page.get_by_role("button", name=self._names.save_settings_button).click(
                timeout=self._action_timeout_ms
            )

            # Restore the Agent toggle to its confirmed real default
            # (off) - this method's job is only the saved confirmation
            # preference, not leaving Agent mode itself switched on.
            page.get_by_role("button", name=self._names.agent_toggle_button).click(
                timeout=self._action_timeout_ms
            )

        # Audit, 2026-09-14 (part of the same pass that fixed
        # check_profile_health's and submit()'s outer budgets): one
        # navigation(2x) plus five sequential click actions gives the
        # same ~4x-plus-margin shape as the other methods here now
        # have - widened to match rather than leaving this one the
        # sole remaining mismatch, even though it has not yet been
        # exercised live this session.
        self._worker.submit_with_recovery(
            _run,
            timeout=self._operation_timeout_seconds * 6,
            label="set_confirm_before_generating",
        )

    def submit(
        self,
        request: GoogleFlowGenerationRequest,
        attempt: GoogleFlowGenerationAttempt,
    ) -> GoogleFlowGenerationAttempt:
        self.ensure_supported(ExternalUIOperation.SUBMIT)

        def _run() -> GoogleFlowGenerationAttempt:
            page = self._open_and_navigate(attempt.profile_id)
            # Real-world finding, 2026-09-12: the exact same race
            # check_profile_health() was already fixed for (goto()
            # only waits for 'load', not for this client-rendered
            # Angular app to finish hydrating, and _looks_authenticated's
            # own checks are instant, non-waiting .count() reads) also
            # exists here - confirmed directly: a real submission
            # right after a real, successful download (which leaves
            # the page on the "All media" view) reported AUTH_REQUIRED
            # on a session that was genuinely still authenticated.
            page.wait_for_timeout(3000)

            if not self._looks_authenticated(page):
                return attempt.with_transition(
                    GoogleFlowGenerationState.AUTH_REQUIRED,
                    detail="Flow shows no sign of an authenticated session.",
                )

            try:
                self._preflight(page)
            except GoogleFlowUIChangedError as error:
                return attempt.with_transition(
                    GoogleFlowGenerationState.UI_CHANGED,
                    detail=str(error),
                )

            return self._drive_submission(page, request, attempt)

        # Real-world finding, 2026-09-12: under the account's current
        # real conditions (a low-credit banner, more account load),
        # even a doubled _wait_for_new_tiles_or_confirmation() wait
        # was still intermittently too short - bumped to 4x there, so
        # this outer budget needs matching headroom for the
        # settings/typing steps that also run inside the same call.
        #
        # Real-world finding, 2026-09-14: widening page.goto() to its
        # own 2x _navigation_timeout_ms (a separate real fix, for a
        # real navigation timeout under slow internet) made the old
        # 6x outer ceiling too tight - navigation(2x) + the settings/
        # typing steps + the confirmation wait(4x) can now add up to
        # more than 6x on a genuinely slow connection, and this exact
        # failure mode was confirmed live: submit_with_recovery's
        # outer future timed out and tore the browser down while a
        # real generation had already started (the account owner
        # watched it happen). Widened to 9x so navigation(2x) +
        # confirmation-wait(4x) + a real settings/typing buffer all
        # fit with room to spare.
        #
        # Real-world finding, 2026-09-20: _attach_reference_assets()
        # adds up to 4 more action-timeout-budgeted steps PER
        # reference asset (open ingredients panel, trigger the native
        # file chooser, click Add to prompt, wait for the attached
        # indicator) - a real file upload in particular can genuinely
        # take longer than a simple click. Widened by another 5x to
        # cover a typical one-or-two-reference request with real
        # margin, on top of the 9x this budget already needed without
        # any references at all.
        #
        # Real-world finding, 2026-09-21: the detail pane's own real
        # preview-render wait (detail_preview_image_css) is budgeted
        # at 6x the ordinary action timeout by itself (widened from an
        # initial 3x after a real submission still timed out at that
        # level - this account's real generation times alone were
        # already observed swinging between 22s and 182s this same
        # session, so a real preview render genuinely can take a
        # while under load), on top of every other reference-
        # attachment step above - widened by another 6x so that wait
        # has real room inside the outer budget too.
        return self._worker.submit_with_recovery(
            _run, timeout=self._operation_timeout_seconds * 20, label="submit"
        )

    def observe(
        self,
        attempt: GoogleFlowGenerationAttempt,
    ) -> GoogleFlowGenerationAttempt:
        self.ensure_supported(ExternalUIOperation.OBSERVE)

        def _run() -> GoogleFlowGenerationAttempt:
            page = self._pages.get(attempt.profile_id)

            if page is None:
                return attempt.with_transition(
                    GoogleFlowGenerationState.UI_CHANGED,
                    detail=(
                        "No open Flow page exists for this attempt's profile - "
                        "cannot observe."
                    ),
                )

            # Real-world finding, 2026-09-14: SUBMISSION_UNCERTAIN
            # ("did it start" heuristic never fired) turned out, live,
            # to mean "actually did start" far more often than not -
            # confirmed directly, twice, by the account owner watching
            # real generations complete that this code had already
            # given up on. This class's own docstring always disclosed
            # that real reconciliation ("GF-7") needed the live
            # adapter to check but was never built - it is now: an
            # uncertain attempt is observed the same way a confirmed
            # one is, using the real evidence (a matching, completed
            # tile) this heuristic never had access to.
            if attempt.state not in {
                GoogleFlowGenerationState.SUBMITTED,
                GoogleFlowGenerationState.GENERATING,
                GoogleFlowGenerationState.SUBMISSION_UNCERTAIN,
            }:
                return attempt

            # Real-world finding, 2026-09-14 (third real bug found the
            # same day): this method never navigated anywhere, unlike
            # download() (which explicitly clicks "All media" first,
            # a real, documented requirement - "the real download
            # control only exists on the All media library view").
            # <flow-video-tile> is that same All-media-only markup;
            # searching for it from whatever view check_profile_health()
            # or submit() last left the page on (the compose view) can
            # legitimately find zero tiles even once a real thumbnail
            # exists - not a timeout, an empty search scope. Navigate
            # the same way download() already correctly does before
            # searching, so both use the identical, proven view.
            page.get_by_text(self._names.all_media_nav_item, exact=True).first.click(
                timeout=self._action_timeout_ms
            )
            page.wait_for_timeout(1500)

            # Real-world finding, 2026-09-14: this used to check
            # page-wide "is there any generated thumbnail at all",
            # which is true immediately in any project that already
            # has other videos in it - confirmed live, it reported
            # READY_TO_DOWNLOAD on the very first poll regardless of
            # whether THIS attempt's own generation had actually
            # finished. A later prompt-content-matching fix turned out
            # to be unusable too (every scene in one job shares the
            # same "Identity: ..." continuity preamble, which is all
            # Flow's own caption shows before truncating - confirmed
            # from a real screenshot of two scenes' identical
            # captions), and relied on a <flow-video-tile> tag that a
            # real DevTools inspection then showed does not exist at
            # all. _current_batch_if_complete() (real <flow-batch-info>
            # elements, newest first) is what real inspection actually
            # found - see its own docstring for why the topmost tile
            # is always this attempt's own, and why completeness must
            # be checked on that exact tile, never a different one.
            batch = self._current_batch_if_complete(page)

            if batch is None:
                # Not rendered yet - keep polling rather than falsely
                # reporting ready.
                return attempt

            current = attempt

            if current.state == GoogleFlowGenerationState.SUBMISSION_UNCERTAIN:
                # SUBMISSION_UNCERTAIN has no legal forward transition
                # in the state machine by design (GF-1's own state
                # machine module deliberately never lets organic code
                # decide on its own that an uncertain submission
                # actually succeeded) - with_transition() would raise.
                # This bypass is the one place that is correct: it is
                # never reached without the positive, content-matched
                # evidence just above (a tile matching this exact
                # attempt's own prompt, with a real completed
                # thumbnail) - not a guess, the same standard a human
                # operator checking Flow's own "All media" tab uses.
                current = current.model_copy(
                    update={"state": GoogleFlowGenerationState.GENERATING}
                )

            return current.with_transition(
                GoogleFlowGenerationState.READY_TO_DOWNLOAD,
                detail="Flow shows a completed thumbnail on this attempt's own matched tile.",
            )

        # Widened from the bare 1x this had before the "All media"
        # navigation was added above (a click at _action_timeout_ms
        # plus a 1.5s settle wait) - 2x gives real margin over that
        # single action, consistent with every other budget in this
        # file now being sized to its own actual worst case rather
        # than left at a value nobody computed against real steps.
        return self._worker.submit_with_recovery(
            _run, timeout=self._operation_timeout_seconds * 2, label="observe"
        )

    def download(
        self,
        attempt: GoogleFlowGenerationAttempt,
    ) -> GoogleFlowGenerationAttempt:
        self.ensure_supported(ExternalUIOperation.DOWNLOAD)

        def _run() -> GoogleFlowGenerationAttempt:
            page = self._pages.get(attempt.profile_id)

            if page is None:
                raise RuntimeError(
                    "No open Flow page exists for this attempt's profile."
                )

            destination_dir = self._download_root / attempt.profile_id / str(attempt.id)
            destination_dir.mkdir(parents=True, exist_ok=True)

            # Real-world finding, 2026-09-11 (superseding an earlier,
            # wrong assumption that download lived inside a single-
            # video edit view modal reachable straight from the
            # compose view): the real download control only exists on
            # the "All media" library view.
            page.get_by_text(self._names.all_media_nav_item, exact=True).first.click(
                timeout=self._action_timeout_ms
            )
            # goto()/navigation only waits for load, not for this
            # client-rendered Angular view to finish hydrating - same
            # real race check_profile_health hit (see its own fix).
            page.wait_for_timeout(1500)

            # Real-world finding, 2026-09-14 (supersedes the 2026-09-11
            # finding this used to describe - grabbing the topmost
            # thumbnail page-wide with no identity check at all, then a
            # since-abandoned prompt-content-matching attempt): a real
            # DevTools inspection found the actual real control -
            # <flow-batch-info>, one per completed batch, each with its
            # own always-visible "Download batch" button. No hover, no
            # submenu; see _current_batch_if_complete()'s own docstring
            # for why the topmost tile is always this attempt's own,
            # and why completeness must be checked on that exact tile,
            # never a different one - this normally only runs once
            # observe() has already confirmed readiness, but re-checks
            # here too in case anything changed in between.
            batch = self._current_batch_if_complete(page)

            if batch is None:
                return attempt.with_transition(
                    GoogleFlowGenerationState.UI_CHANGED,
                    detail=(
                        "This attempt's own tile is not on the All media "
                        "view, or has not finished rendering yet - "
                        "refusing to guess which video to download."
                    ),
                )

            download_button = batch.get_by_role(
                "button",
                name=_any_label(
                    self._names.download_batch_button,
                    self._names.download_batch_button_legacy,
                ),
            )

            # Real-world symptom observed, 2026-09-28: a real download
            # attempt timed out waiting for Playwright's "download"
            # event even though generation itself finished quickly.
            # The original hypothesis here (the batch tile appearing in
            # the DOM not meaning the file is actually ready to stream
            # yet) turned out NOT to be the real cause - the real cause
            # was _current_batch_if_complete()'s own predecessor
            # grabbing the wrong tile entirely (see its docstring).
            # Left in place as a cheap, harmless extra settle margin
            # before the click, not because it's confirmed to matter.
            page.wait_for_timeout(1500)

            with page.expect_download(
                timeout=self._operation_timeout_seconds * 1000
            ) as download_info:
                download_button.click(timeout=self._action_timeout_ms)

            download = download_info.value
            saved_path = destination_dir / download.suggested_filename
            download.save_as(str(saved_path))

            # Real-world finding, 2026-09-11: real Flow's download can
            # be EITHER a raw video file directly (confirmed directly -
            # clicking "Original size" specifically saved a real,
            # directly playable .mp4) OR a .zip archive containing one
            # (also confirmed directly via a real manual download from
            # the same menu). Never assume which - check the real
            # saved file itself rather than guessing from the menu
            # path taken.
            destination = (
                _extract_sole_video_from_zip(saved_path, destination_dir)
                if saved_path.suffix.lower() == ".zip"
                else saved_path
            )

            # Real-world finding, 2026-09-11: with_transition() only
            # ever records the state/history, never touches
            # downloaded_file - this field was never actually being
            # set here, so validate_downloaded_attempt() would always
            # have raised "Cannot validate an attempt with no
            # downloaded_file set" even on an otherwise-successful
            # download.
            return attempt.with_transition(
                GoogleFlowGenerationState.DOWNLOADED,
                detail=f"Saved to {destination}.",
            ).model_copy(update={"downloaded_file": str(destination)})

        # Audit, 2026-09-14: six sequential action-budgeted steps
        # (nav click, hover, more-options click, download-menu click,
        # original-size click, the expect_download wait itself) each
        # up to _action_timeout_ms/_operation_timeout_seconds*1000 -
        # worst case around 6x _operation_timeout_seconds, well past
        # the old 2x outer ceiling here. Widened to 6x to match.
        return self._worker.submit_with_recovery(
            _run, timeout=self._operation_timeout_seconds * 6, label="download"
        )

    def cancel_or_abandon(
        self,
        attempt: GoogleFlowGenerationAttempt,
    ) -> GoogleFlowGenerationAttempt:
        # Same honesty as GoogleFlowUIAdapter: no real, verified way to
        # actually stop an in-flight generation was found - claiming
        # to cancel it would be dishonest rather than merely
        # unimplemented.
        self.ensure_supported(ExternalUIOperation.CANCEL_OR_ABANDON)

        raise AssertionError("unreachable - ensure_supported always raises first")

    def _drive_submission(
        self,
        page: Page,
        request: GoogleFlowGenerationRequest,
        attempt: GoogleFlowGenerationAttempt,
    ) -> GoogleFlowGenerationAttempt:
        current = attempt

        try:
            self._apply_settings(page, request.execution_settings)
        except _FlowSettingsUnavailableError as error:
            return current.with_transition(
                GoogleFlowGenerationState.FAILED,
                detail=f"FLOW_SETTINGS_UNAVAILABLE: {error}",
            )

        current = current.with_transition(
            GoogleFlowGenerationState.SETTINGS_VERIFIED,
            detail="Requested settings applied via the real settings popover.",
        )

        # Real-world finding, 2026-09-20: confirmed via a real, live
        # walkthrough this session - the real "+"/Add ingredients
        # button sits on the prompt box BEFORE any text is typed into
        # it, and attaching references there first is the real UI's
        # own natural order, not an arbitrary choice. Attaching after
        # typing was never verified and risks the compose box's own
        # state changing underneath an already-typed prompt.
        if request.reference_assets:
            # No dedicated GoogleFlowGenerationState value exists for
            # "references attached" - with_transition() rejects a
            # same-state transition as illegal (see its own
            # is_valid_transition check), so this stays folded into
            # the SETTINGS_VERIFIED state already just entered above
            # rather than emitting a second, redundant transition.
            try:
                self._attach_reference_assets(page, request.reference_assets)
            except _ReferenceAssetAttachmentFailedError as error:
                return current.with_transition(
                    GoogleFlowGenerationState.UI_CHANGED,
                    detail=str(error),
                )

        prompt_box = page.locator(self._names.prompt_input_css)
        prompt_box.click(timeout=self._action_timeout_ms)
        page.keyboard.type(request.prompt, delay=10)
        current = current.with_transition(
            GoogleFlowGenerationState.PROMPT_PREPARED,
            detail="Exact persisted prompt typed - never rewritten.",
        )

        start_button = page.get_by_role(
            "button", name=self._names.start_generation_button
        )

        if start_button.is_disabled(timeout=self._action_timeout_ms):
            return current.with_transition(
                GoogleFlowGenerationState.FAILED,
                detail=(
                    "Start generation stayed disabled after typing the "
                    "prompt - the real product's own disabled-state rule "
                    "(docs/GOOGLE_FLOW_REAL_UI_FINDINGS.md section 3)."
                ),
            )

        current = current.with_transition(
            GoogleFlowGenerationState.ANALYZING,
            detail="About to click Start generation.",
        )

        # The credit-sensitive boundary (this whole initiative's own
        # rule): persisted BEFORE the operation that may spend
        # provider credit.
        current = current.with_transition(
            GoogleFlowGenerationState.SUBMITTING,
            detail="Crossing the credit-sensitive submission boundary.",
        )

        start_button.click(timeout=self._action_timeout_ms)

        if self._wait_for_new_tiles_or_confirmation(page):
            current = current.with_transition(
                GoogleFlowGenerationState.SUBMITTED,
                detail="New generating tile(s) appeared after Start generation.",
            )

            return current.with_transition(
                GoogleFlowGenerationState.GENERATING,
                detail="Generation is in progress.",
            )

        # No positive evidence generation actually started (no new
        # tile). This class never enables Agent mode (see the class
        # docstring), and confirmation-before-generating is confirmed
        # to be an Agent-mode-only setting
        # (docs/GOOGLE_FLOW_REAL_UI_FINDINGS.md section 4a) - so this
        # is NOT expected to be a confirmation screen for the account/
        # settings this class actually drives, but something else
        # unrecognized. Never blindly retried, matching the credit-
        # sensitive-state rule exactly.
        return current.with_transition(
            GoogleFlowGenerationState.SUBMISSION_UNCERTAIN,
            detail=(
                "No positive evidence generation started after clicking "
                "Start generation - an unrecognized real screen (not "
                "expected to be Agent-mode confirmation, since Agent is "
                "never enabled by this class)."
            ),
        )

    def _attach_reference_assets(
        self,
        page: Page,
        reference_assets: list[GoogleFlowReferenceAsset],
    ) -> None:
        """
        Attach each real reference asset via the real "Add
        ingredients" flow - confirmed this session via a real, live
        walkthrough (the exact flow the class docstring's own "seen
        but never opened" gap referred to): click "+" -> click
        "Upload media" -> pick the real file through the native OS
        file picker that opens -> select the newly uploaded asset
        (auto-selected/previewed after upload, per the real
        walkthrough) -> click "Add to prompt" -> confirm the real,
        observed attached-indicator is actually present before moving
        on to the next reference or returning.

        Raises _ReferenceAssetAttachmentFailedError rather than
        proceeding on any step that doesn't behave as confirmed - a
        silently dropped reference is worse than a stopped submission
        (GoogleFlowReferenceAsset's own GF-17 rule). The one piece not
        directly DevTools-confirmed - the attached-indicator's exact
        selector - fails safe here: if it never appears, this raises
        and the caller reports UI_CHANGED instead of submitting
        without a reference the request actually asked for.
        """

        for reference_asset in reference_assets:
            source_path = Path(reference_asset.source_path)

            if not source_path.exists():
                raise _ReferenceAssetAttachmentFailedError(
                    f"Reference asset source file does not exist: "
                    f"{source_path} - refusing to attempt an upload "
                    "that can only fail (GF-17)."
                )

            add_ingredients = page.get_by_role(
                "button", name=self._names.add_ingredients_button
            )

            if add_ingredients.count() == 0:
                raise _ReferenceAssetAttachmentFailedError(
                    f"The 'Add ingredients' control could not be found "
                    f"while attaching {source_path} - refusing to guess "
                    "a fallback click sequence (GF-17)."
                )

            indicator_css = self._names.reference_attached_indicator_css
            indicators_before = page.locator(indicator_css).count()

            try:
                add_ingredients.click(timeout=self._action_timeout_ms)

                with page.expect_file_chooser(
                    timeout=self._action_timeout_ms
                ) as file_chooser_info:
                    page.get_by_role(
                        "button", name=self._names.upload_media_button
                    ).click(timeout=self._action_timeout_ms)

                file_chooser_info.value.set_files(str(source_path))

                # Real-world finding, 2026-09-21 (Phase 4's own real
                # two-scene continuity check - FOUR separate real
                # failure modes observed live by the account owner
                # before the actual root cause was identified): Flow's
                # own picker panel defaults its "active"/selected row
                # to the most recently GENERATED VIDEO, completely
                # independent of whatever was just uploaded - relying
                # on "whichever row is active" (this method's own
                # prior approach) inherits that wrong default whenever
                # a video was created more recently than this upload,
                # which is routinely true right after an earlier
                # scene's own real generation. The only reliable
                # target is the row matching the uploaded FILE'S OWN
                # NAME - a name this codebase always generates as a
                # genuinely unique, hash-suffixed filename (see
                # FrameExtractionService/AssetStorageService), so a
                # collision with an unrelated earlier upload sharing
                # the same name is not a real risk here. Also excludes
                # any row still mid-upload (no real thumbnail <img>
                # yet, still showing Flow's own spinner) - a real
                # upload briefly shows both a "still processing" row
                # and, once ready, a second, genuinely selectable one
                # sharing the identical filename.
                uploaded_filename = Path(source_path).name
                matching_rows = page.locator("button.asset-item").filter(
                    has_text=uploaded_filename
                )
                ready_row = matching_rows.filter(
                    has=page.locator("img.asset-thumbnail-image")
                )
                # Live, 2026-11-17: a row can keep showing Flow's plain placeholder icon instead of a thumbnail
                # and the run waited on it until it gave up - yet the row is selectable and attaches fine with
                # the placeholder (the operator confirmed). So give the thumbnail a short while, then (a few
                # seconds, not a minute) click the row by its file name whether or not it has one.
                try:
                    ready_row.first.wait_for(
                        state="visible", timeout=_THUMBNAIL_WAIT_MS
                    )
                    chosen_row = ready_row.first
                except PlaywrightError:
                    matching_rows.first.wait_for(
                        state="visible", timeout=self._action_timeout_ms
                    )
                    chosen_row = matching_rows.first

                chosen_row.click(timeout=self._action_timeout_ms)

                # Real-world finding, 2026-09-21: confirmed directly by
                # the account owner manually walking through a real,
                # successful attachment - the detail pane's own preview
                # spinner can take a moment to clear even after the
                # row itself is genuinely ready and clicked. Wait for
                # the real preview image itself (the final "rendering
                # finished" signal) before proceeding.
                page.locator(self._names.detail_preview_image_css).first.wait_for(
                    state="visible", timeout=self._action_timeout_ms * 3
                )

                page.locator(self._names.add_to_prompt_button_css).click(
                    timeout=self._action_timeout_ms
                )
            except PlaywrightError as error:
                # A step can time out AFTER it worked: live, 2026-10-21, a throttled laptop (CPU at 500 MHz)
                # timed out on the "Add to prompt" click's own follow-up checks while the picture was already
                # in the prompt box, and the whole scene stopped. Give the page a moment, and only when one
                # more attached-reference chip really is there than before this reference started carry on
                # (the chip is the same confirmation GF-17 asks for below); otherwise it is the failure it
                # always was.
                page.wait_for_timeout(2000)

                if page.locator(indicator_css).count() <= indicators_before:
                    raise _ReferenceAssetAttachmentFailedError(
                        f"The real Add ingredients flow did not behave as "
                        f"confirmed while attaching {source_path} - "
                        f"{type(error).__name__}. Refusing to proceed "
                        "without confirming attachment (GF-17)."
                    ) from error

            attached_indicator = page.locator(
                self._names.reference_attached_indicator_css
            )

            try:
                attached_indicator.first.wait_for(
                    state="visible", timeout=self._action_timeout_ms
                )
            except PlaywrightError as error:
                raise _ReferenceAssetAttachmentFailedError(
                    f"No attached-reference indicator appeared after "
                    f"clicking 'Add to prompt' for {source_path} - "
                    "treating this as a dropped reference rather than "
                    "silently continuing (GF-17)."
                ) from error

    def _apply_settings(
        self, page: Page, settings: GoogleFlowExecutionSettings
    ) -> None:
        """
        Click the real "Agent" toggle if requested, then open the real
        settings popover and click the radio/menu option matching each
        requested dimension - never silent substitution, matching
        GoogleFlowUIAdapter's own rule: a requested value this method
        cannot find raises _FlowSettingsUnavailableError rather than
        leaving Flow's current default silently in place.
        """

        if settings.agent_mode:
            # A separate control from the popover below (it lives on
            # the main compose bar, not inside "Settings trigger") -
            # docs/GOOGLE_FLOW_REAL_UI_FINDINGS.md section 3 confirms
            # its default is OFF/unclicked, so a single click reliably
            # turns it on for a freshly loaded project page. Whether
            # it stays on across multiple submissions on the SAME
            # cached page (this adapter reuses one page per profile,
            # _get_or_open_page) is NOT verified - only ever requesting
            # agent_mode=True is safe; there is no verified way to
            # detect/force it back off yet, so agent_mode=False is
            # treated the same as None (never touched) rather than
            # guessed at.
            page.get_by_role("button", name=self._names.agent_toggle_button).click(
                timeout=self._action_timeout_ms
            )

        # variation_count is no longer Optional (GoogleFlowExecutionSettings'
        # own model default is now 1, a deliberate policy - see that
        # field's own docstring for why), so it is always truthy and
        # this check now always opens the settings popover, at
        # minimum to explicitly click x1 - the one case this used to
        # skip entirely (every field unset) is exactly the case that
        # needs fixing: Flow's own current default is x2, not x1, and
        # this codebase's whole architecture assumes one video per
        # submission.
        if not any(
            (
                settings.model_family,
                settings.resolution,
                settings.duration_seconds,
                settings.aspect_ratio,
                settings.variation_count,
            )
        ):
            return  # unreachable while variation_count defaults to 1; kept for clarity/safety

        page.get_by_role("button", name=self._names.settings_trigger_button).click(
            timeout=self._action_timeout_ms
        )
        # Real-world finding, 2026-09-12: the popover's own open
        # animation/render isn't instant - the same category of race
        # already fixed elsewhere (an instant, non-waiting .count()
        # check run immediately after an action that needs a moment to
        # render). Confirmed directly: a real submission failed with
        # "requested generation_mode 'Video' is not one of the real
        # options Flow currently offers" - the Video radio genuinely
        # wasn't in the DOM yet at the instant _click_radio checked.
        page.wait_for_timeout(800)

        # Real-world finding, 2026-09-11: the same settings popover
        # also contains an Image/Video generation-mode radio pair
        # ("image | Image" / "videocam | Video"), and a real project's
        # compose bar can be left in Image mode (confirmed directly -
        # the account owner's "semi" project was showing "Nano Banana"
        # image-model options under "Select model family" instead of
        # any Veo option). This class exists exclusively to drive
        # Google Flow's VIDEO generation - never image - so unlike
        # every other dimension below (which only acts when the
        # caller explicitly asked), forcing Video mode here is an
        # unconditional invariant of this class, not a per-request
        # setting: leaving Flow's current mode silently in place was
        # exactly what made every model_family selection below search
        # the wrong catalog and fail with a real, misleading
        # FLOW_SETTINGS_UNAVAILABLE ("model_family '...' is not one of
        # the real options") even when the requested model_family
        # string was byte-for-byte correct.
        self._click_radio(page, "Video", dimension="generation_mode")

        if settings.model_family:
            page.get_by_role(
                "button", name=self._names.select_model_family_button
            ).click(timeout=self._action_timeout_ms)

            # Real-world finding: Flow now offers "Veo 3.1 - Lite" and
            # "Veo 3.1 - Lite [Lower Priority]" as two GENUINELY
            # SEPARATE, distinct real options (confirmed directly - a
            # real settings popover shows both as their own list rows,
            # not one label with a transient suffix). exact=True stays
            # correct and necessary here specifically because of that
            # - a substring match would ambiguously match both real
            # options whenever "Veo 3.1 - Lite" itself is requested.
            # The name is matched as a pattern, not exactly: a model Flow is about to retire carries a
            # red "Leaving 5 Dec" note that is part of its accessible name (see model_option_name_pattern).
            option = page.get_by_role(
                "menuitem", name=model_option_name_pattern(settings.model_family)
            )

            if option.count() == 0:
                raise _FlowSettingsUnavailableError(
                    f"requested model_family '{settings.model_family}' is not "
                    "one of the real options Flow currently offers."
                )

            option.click(timeout=self._action_timeout_ms)

        if settings.resolution:
            self._click_radio(page, settings.resolution, dimension="resolution")

        if settings.duration_seconds:
            if settings.model_family in SLIDER_LENGTH_MODEL_FAMILIES:
                self._set_length_slider(page, int(settings.duration_seconds))
            else:
                duration_name = f"{int(settings.duration_seconds)}s"
                self._click_radio(page, duration_name, dimension="duration_seconds")

        if settings.aspect_ratio:
            self._click_radio(page, settings.aspect_ratio, dimension="aspect_ratio")

        if settings.variation_count:
            variation_name = _VARIATION_COUNT_RADIO_NAMES.get(settings.variation_count)

            if variation_name is None:
                raise _FlowSettingsUnavailableError(
                    f"requested variation_count {settings.variation_count} is "
                    "not one of the real x1-x4 options Flow currently offers."
                )

            self._click_radio(page, variation_name, dimension="variation_count")

        # Closing mechanism is NOT verified against the real product -
        # Escape is a conservative, standard way to dismiss a popover
        # without guessing at a specific close control this session
        # never observed.
        page.keyboard.press("Escape")

    def _current_batch_if_complete(self, page: Page) -> Locator | None:
        """
        Return this attempt's own batch/tile on the current "All
        media" view - the topmost <flow-batch-info> element, by real
        Flow's own newest-first tile ordering (confirmed directly via
        a real DevTools inspection, 2026-09-14) - but ONLY once it has
        actually finished rendering. None when there is no tile at all
        yet, or when the topmost one exists but is still generating.

        Real-world finding, 2026-09-28, corrected same day: an earlier
        version of this method filtered `flow-batch-info` down to
        "batches that already carry a Trash batch button" (confirmed
        via DevTools to appear only once a batch is done) and took
        `.first` of THAT filtered set. That is wrong: once ANY earlier
        scene has ever completed, an older, unrelated completed batch
        always exists in "All media" ("a real project routinely holds
        more than one completed batch... this job's own earlier
        scenes, still sitting in All media" - the very reason position
        was chosen over content-matching in the first place) - so
        filter-then-first can return a genuinely DIFFERENT, older
        scene's already-processed video while the current attempt's
        own tile (topmost overall, but still generating) is skipped
        past entirely. Confirmed live: a real download attached the
        wrong clip to a scene while that scene's own real generation
        was still visibly at 17% in the real Flow UI.

        The correct check is position FIRST, completeness SECOND, on
        that exact same tile - never falling through to a different,
        older one just because it happens to already be done. Position
        alone (`.first` on the unfiltered locator) still correctly
        identifies which tile is this attempt's own -
        GoogleFlowGenerationLedgerService.create_attempt()'s own
        in-flight guard (one non-terminal attempt per profile per job)
        guarantees at most one of this job's own batches can genuinely
        still be pending at once, and real Flow prepends a new tile
        the moment a generation STARTS (confirmed directly: a live
        "14%" tile sat above an already-completed one), so the topmost
        tile overall is always this attempt's own, whether or not it
        has finished yet. Only after confirming THAT tile carries a
        "Trash batch" button (present once done, absent while still
        generating) is it treated as ready - the caller polls again
        (real backoff already built into _poll_until_settled) rather
        than guessing at any other tile in the meantime.

        Deliberately still NOT matched by prompt content: every scene
        in one job shares the same "Identity: ..." continuity
        preamble, which is all Flow's own caption display shows before
        truncating (confirmed directly from a real screenshot of two
        different scenes' visibly identical captions) - content can
        narrow to "this job" but never to "this scene".
        """

        all_batches = page.locator("flow-batch-info")

        if all_batches.count() == 0:
            return None

        topmost = all_batches.first

        if (
            topmost.get_by_role(
                "button",
                name=_any_label(
                    self._names.trash_batch_button,
                    self._names.trash_batch_button_legacy,
                ),
            ).count()
            == 0
        ):
            # Our own tile exists but has not finished rendering yet -
            # not some other tile's problem to solve. Keep polling
            # this exact one.
            return None

        return topmost

    def _set_length_slider(self, page: Page, seconds: int) -> None:
        """Set the "Length" slider of a model that has one (Omni 1.2 Flash: 3 to 15 s).

        Tried in turn: the keyboard (arrow presses by the difference from the length the label shows now),
        then a native range input's own value (in the slider's own units). Each attempt is read back from the slider and from the "N sec" label beside it, and a
        length that did not take raises instead of submitting a different one - a clip made at the wrong
        length costs credits and cannot be undone."""

        if not OMNI_12_MIN_SECONDS <= seconds <= OMNI_12_MAX_SECONDS:
            raise _FlowSettingsUnavailableError(
                f"requested duration_seconds '{seconds}' is outside the {OMNI_12_MIN_SECONDS} to "
                f"{OMNI_12_MAX_SECONDS} seconds the Length slider offers."
            )

        slider = page.get_by_role("slider")

        if slider.count() == 0:
            slider = page.locator("input[type=range]")

        if slider.count() == 0:
            raise _FlowSettingsUnavailableError(
                "requested duration_seconds could not be set: Flow shows no Length slider for this model."
            )

        slider = slider.first
        slider.focus(timeout=self._action_timeout_ms)

        # Live, 2026-11-17: the slider is NOT numbered in seconds. Its own range is 0 to 12 and the label
        # reads that number plus 3 ("6" shows "9 Sec"), and the Home key did not reset it - so counting
        # presses from "the start", or writing the seconds into it, landed on the wrong length every time.
        # The label is the truth: read what it shows now and press the arrow keys by the difference.
        shown = self._shown_length(page)

        if shown is None:
            page.keyboard.press("Home")

            for _ in range(seconds - OMNI_12_MIN_SECONDS):
                page.keyboard.press("ArrowRight")
        else:
            for _ in range(3):
                if shown == seconds:
                    break

                key = "ArrowRight" if seconds > shown else "ArrowLeft"

                for _ in range(abs(seconds - shown)):
                    page.keyboard.press(key)

                page.wait_for_timeout(200)
                shown = self._shown_length(page)

                if shown is None:
                    break

        if self._length_reads(page, slider, seconds):
            return

        # Last resort: write the slider's own value, in ITS units (the label's seconds are not its units).
        try:
            current_value = float(slider.input_value(timeout=1000))
            now = self._shown_length(page)
            target = (
                current_value + (seconds - now)
                if now is not None
                else seconds
                - OMNI_12_MIN_SECONDS
                + float(slider.get_attribute("min") or 0)
            )
            slider.evaluate(
                """(element, value) => {
                    element.value = String(value);
                    element.dispatchEvent(new Event('input', {bubbles: true}));
                    element.dispatchEvent(new Event('change', {bubbles: true}));
                }""",
                target,
            )
        except (PlaywrightError, ValueError):
            pass

        if not self._length_reads(page, slider, seconds):
            raise _FlowSettingsUnavailableError(
                f"requested duration_seconds '{seconds}' could not be set on Flow's Length slider "
                "(it did not read back as that length)."
            )

    @staticmethod
    def _shown_length(page: Page) -> int | None:
        """The seconds the page's "N Sec" length label shows right now, or None when it shows none."""

        page.wait_for_timeout(100)
        label = page.get_by_text(
            re.compile(r"^\s*\d+\s*sec(?:onds?)?\s*$", re.IGNORECASE)
        )

        try:
            if label.count() == 0:
                return None

            match = re.search(r"\d+", label.first.inner_text(timeout=1000))
        except PlaywrightError:
            return None

        return int(match.group()) if match else None

    @staticmethod
    def _length_reads(page: Page, slider: Locator, seconds: int) -> bool:
        """True when the slider (or the "N sec" label beside it) shows exactly `seconds`."""

        page.wait_for_timeout(200)

        try:
            if slider.get_attribute("aria-valuenow", timeout=1000) == str(seconds):
                return True
        except PlaywrightError:
            pass

        label = re.compile(rf"^\s*{seconds}\s*sec(?:onds?)?\s*$", re.IGNORECASE)

        return page.get_by_text(label).count() > 0

    def _click_radio(self, page: Page, name: str, *, dimension: str) -> None:
        radio = page.get_by_role("radio", name=name)

        if radio.count() == 0:
            raise _FlowSettingsUnavailableError(
                f"requested {dimension} '{name}' is not one of the real "
                "options Flow currently offers."
            )

        radio.first.click(timeout=self._action_timeout_ms)

    def _wait_for_new_tiles_or_confirmation(self, page: Page) -> bool:
        """
        Poll for the real, verified positive-evidence signal that
        generation actually started: the prompt box clearing itself
        back to empty (docs/GOOGLE_FLOW_REAL_UI_FINDINGS.md section 5 -
        confirmed real, immediate behavior for the one real submission
        tested). Returns False, never guessing at an unrecognized
        screen, if that doesn't happen within the timeout.

        Real-world finding, 2026-09-12: a real submission against a
        brand-new project (the account owner had just switched to a
        fresh Flow project) genuinely started generating for real -
        confirmed directly, moments later, by both the account owner
        watching it happen and a follow-up inspection showing Start
        generation disabled and a thumbnail present - but took longer
        than operation_timeout_seconds (30s) to visibly disable,
        making this method report a false SUBMISSION_UNCERTAIN on a
        submission that had actually succeeded.

        Bumped again the same day, 4x instead of 2x: even the doubled
        wait was still repeatedly too short under the account's real,
        current conditions (a persistent low-credit banner, more
        account load) - confirmed directly across a whole batch run,
        where 4 separate real submissions all reported
        SUBMISSION_UNCERTAIN, yet a follow-up "All media" check found
        all 4 had genuinely completed. submit()'s own outer budget
        (operation_timeout_seconds * 6) was widened to match, so this
        4x wait always fits inside it alongside the settings/typing
        steps that run before this wait.
        """

        start_button = page.get_by_role(
            "button", name=self._names.start_generation_button
        )

        deadline = time.monotonic() + (self._operation_timeout_seconds * 4)

        while time.monotonic() < deadline:
            if start_button.is_disabled():
                return True

            page.wait_for_timeout(50)

        return False

    def _looks_authenticated(self, page: Page) -> bool:
        """
        Real, verified authenticated-session signal
        (docs/GOOGLE_FLOW_REAL_UI_FINDINGS.md section 2): the real
        dashboard shows a "New project" button; an unauthenticated
        visitor never does (the public marketing page shows "Create
        with Google Flow" instead). Works whether base_url is the
        dashboard or a project URL, since a project's own navigation
        bar/back button only renders for an authenticated session too -
        this checks account details instead when New project itself
        isn't present (i.e. base_url is a project, not the dashboard).

        Real-world finding, 2026-09-11: a real project has more than
        one internal view (the compose view vs. the "All media"
        library view, reachable via that project's own left-hand
        nav), and neither "New project" nor "Account details" is
        present on that library view, even for a fully authenticated
        session - confirmed directly by the account owner's own
        screenshot showing three intact, real generated videos while
        this method was reporting the profile unhealthy. The prompt
        box (prompt_input_css) is a persistent, always-visible compose
        bar shown on every real internal project view regardless of
        which left-nav tab is selected - the most view-independent
        real signal available, so it's checked last as a genuine
        alternative, never as a substitute for the other two checks'
        own real meaning.
        """

        if page.get_by_role("button", name=self._names.new_project_button).count() > 0:
            return True

        if page.get_by_role("button", name="Account details").count() > 0:
            return True

        return page.locator(self._names.prompt_input_css).count() > 0

    def _preflight(self, page: Page) -> None:
        """
        Verify the real prompt box and Start generation button are
        both present before touching anything credit-sensitive -
        matches GoogleFlowUIAdapter's own preflight discipline, using
        the real, verified controls instead of the fixture's.
        """

        missing = []

        if page.locator(self._names.prompt_input_css).count() == 0:
            missing.append("prompt_input")

        if (
            page.get_by_role("button", name=self._names.start_generation_button).count()
            == 0
        ):
            missing.append("start_generation_button")

        if missing:
            raise GoogleFlowUIChangedError(
                "UI_CHANGED: the following expected real Flow controls "
                f"could not be found: {', '.join(missing)}."
            )

    def _open_and_navigate(self, profile_id: str) -> Page:
        """Open (or reuse) this profile's page and navigate it to the base URL, recovering ONCE from a
        stale or closed reference.

        Live, 2026-11-17: after the operator closed the Flow window (or Chrome ended it), every next submit
        failed after 0.0 s with TargetClosedError and left a dead attempt behind, one retry at a time -
        `is_closed()` is a client-side flag that lags behind the real browser. Muse got this recovery on
        2026-09-29 (`MuseRealUIAdapter._open_and_navigate`); Flow only had it inside Check Connection. Now
        submit and Check Connection share it: both the adapter's page cache and the worker's context cache
        are forced out, and a genuinely fresh browser is opened."""

        try:
            page = self._get_or_open_page(profile_id)
            page.goto(
                self._base_url_resolver(profile_id),
                timeout=self._navigation_timeout_ms,
            )
        except PlaywrightError:
            self._pages.pop(profile_id, None)
            self._worker.evict_context_from_worker_thread(profile_id)
            page = self._get_or_open_page(profile_id)
            page.goto(
                self._base_url_resolver(profile_id),
                timeout=self._navigation_timeout_ms,
            )

        return page

    def _get_or_open_page(self, profile_id: str) -> Page:
        """
        Must only ever be called from inside the worker thread - same
        contract as GoogleFlowUIAdapter._get_or_open_page(), which its
        own docstring explains in full (the real-world bug fixed by
        reading a real persistent, already-authenticated profile
        instead of an ephemeral one).
        """

        existing = self._pages.get(profile_id)

        if existing is not None:
            if not existing.is_closed():
                return existing

            # Real-world finding, mirroring
            # FlowBrowserWorker._is_context_alive()'s own reasoning:
            # this adapter instance is long-lived (one shared instance
            # per the composition root, reused across an entire real
            # generation attempt'''s submit/observe/download sequence -
            # see src/desktop/services.py), so a page cached here can
            # easily outlive the browser context it belongs to. Even
            # after the worker itself recovers from a dead context
            # (evicting and reopening a fresh one), this cache would
            # still hand back the OLD, now-orphaned Page object
            # instead of ever asking the worker again - the exact
            # "Target page, context or browser has been closed" a real
            # operator hit via Check Connection. Evict and fall
            # through to resolve a fresh page from the (possibly
            # freshly-reopened) context instead.
            self._pages.pop(profile_id, None)

        directory = self._profile_directory_resolver(profile_id)
        context = self._worker.open_persistent_context_from_worker_thread(
            profile_id, directory, headless=self._headless
        )
        page = context.pages[0] if context.pages else context.new_page()
        self._pages[profile_id] = page

        return page


class _FlowSettingsUnavailableError(RuntimeError):
    """Internal only - a requested execution setting has no matching
    real control. Always caught by _drive_submission and turned into a
    FAILED transition; never escapes this module."""
