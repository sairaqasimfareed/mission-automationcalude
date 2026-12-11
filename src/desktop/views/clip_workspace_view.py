from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from uuid import UUID

from PySide6.QtCore import QObject, Qt, QThread, Signal
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from src.browser.login_window_check import LoginWindow, login_window_message
from src.desktop.icons import icon
from src.desktop.job_store import JobStore
from src.desktop.notifications import begin_busy, end_busy, notify_success
from src.desktop.recovery_dialog import show_recoverable_error
from src.desktop.scroll_preservation import keep_scroll_on_refresh
from src.desktop.views.reference_candidates_dialog import ReferenceCandidatesDialog
from src.desktop.views.stock_candidates_dialog import StockCandidatesDialog
from src.desktop.widgets import (
    ExpandableList,
    badge,
    button,
    card,
    muted,
    row,
    small_muted,
    status_label,
    subheading,
)
from src.models.asset_state import AssetCandidate
from src.models.bulk_clip_ingestion import BulkClipIngestionEntryStatus
from src.models.bulk_stock_assignment import BulkStockAssignmentEntryStatus
from src.models.clip_attachment_verification import (
    ClipAttachmentVerificationReport,
    ClipVerificationIssueCode,
    ClipVerificationSeverity,
    ReferenceUse,
    SceneClipVerification,
    SceneReferenceStatus,
)
from src.models.clip_length_fix import ClipLengthFix
from src.models.google_flow_generation import (
    GoogleFlowGenerationAttempt,
    GoogleFlowGenerationState,
    is_terminal_state,
)
from src.models.media_strategy import SceneSourceType
from src.models.muse_generation import MuseGenerationAttempt, MuseGenerationState
from src.models.muse_generation import is_terminal_state as muse_is_terminal_state
from src.models.provider_profile import ProviderCategory
from src.models.scene import Scene
from src.models.scene_completeness import SceneCompletenessStatus
from src.models.source_suggestion import SceneSourceSuggestion, SuggestedSource
from src.models.video_clip import VideoClip
from src.models.video_job import VideoJob
from src.models.video_provider import VideoProvider
from src.services.bulk_clip_ingestion_service import BulkClipIngestionService
from src.services.bulk_stock_assignment_service import BulkStockAssignmentService
from src.services.clip_attachment_verification_service import (
    ClipAttachmentVerificationService,
    clip_signature,
)
from src.services.clip_color_matching_service import (
    ClipColorMatchingService,
    ColorMatchingReport,
)
from src.services.clip_length_fix import (
    SHORT_TOLERANCE_SECONDS,
    fix_options,
    needed_clip_seconds,
)
from src.services.google_flow_generation_orchestrator_service import (
    GoogleFlowAttemptCreditSensitiveError,
)
from src.services.identity_use import bible_in_use
from src.services.muse_generation_orchestrator_service import (
    MuseAttemptCreditSensitiveError,
)
from src.services.recurring_identity_service import ReferenceCandidate
from src.services.reference_frame_selection_service import (
    ReferenceFrameSelectionService,
)
from src.services.reference_picture_notes import (
    MAX_PICTURE_LABEL_CHARACTERS,
    picture_warnings,
)
from src.services.reference_picture_service import remove_from_scene
from src.services.reference_refresh_service import (
    ReferenceRefreshReport,
    ReferenceRefreshService,
)
from src.services.registry.provider_registry import ProviderRegistry
from src.services.scene_asset_workflow_service import SceneAssetWorkflowService
from src.services.scene_completeness_service import SceneCompletenessService
from src.services.scene_generation_dispatch_service import (
    SceneGenerationDispatchService,
)
from src.services.scene_hold import clip_sizing_seconds
from src.services.scene_prompt_export_service import ScenePromptExportService
from src.services.scene_reference_override import uploaded_references
from src.services.scene_reference_service import SceneReferenceService
from src.services.scene_visual_treatment import is_graphic_scene
from src.services.source_planning_service import (
    SourcePlanningService,
    scene_source_hash,
)
from src.services.split_scene_parts import (
    generated_parts_available,
    planned_part_count,
)
from src.services.video_provider_rules import (
    muse_target_seconds,
    resolve_scene_video_provider,
    rules_for,
)
from src.shared.logger import logger

_LEFT = Qt.AlignmentFlag.AlignLeft

# How many rows each long list shows before "Show all" (a 100-scene project
# would otherwise be a very long scroll).
_CLIP_CHECK_PROBLEM_ROWS_VISIBLE = 10
_CLIP_CHECK_OK_ROWS_VISIBLE = 3
_SCENE_ROWS_VISIBLE = 15

# Clips that come from a file (not AI-made, which are sized to the voice when generated) and so can be short.
_FIXABLE_SOURCES = frozenset(
    {
        SceneSourceType.STOCK_FOOTAGE,
        SceneSourceType.MANUAL_UPLOAD,
        SceneSourceType.LOCAL_LIBRARY,
    }
)

# Reference problems are shown on the reference's own line (with its picture),
# so their issue messages are not repeated below it.
_REFERENCE_ISSUE_CODES = frozenset(
    {
        ClipVerificationIssueCode.CHARACTER_WITHOUT_REFERENCE,
        ClipVerificationIssueCode.REFERENCE_NOT_ATTACHED,
    }
)

_COMPLETENESS_STATUS_ROLE = {
    SceneCompletenessStatus.READY: "success",
    SceneCompletenessStatus.IN_PROGRESS: "warning",
    SceneCompletenessStatus.NEEDS_ATTENTION: "error",
    SceneCompletenessStatus.NOT_STARTED: "warning",
}


def _sub_clip_status_role(status_text: str) -> str:
    """
    Same color convention as _COMPLETENESS_STATUS_ROLE, applied to
    SceneCompletenessService.sub_clip_statuses' own plain-text labels
    (not a SceneCompletenessStatus enum, since a sub-clip's own state
    is a raw provider state string, not a full completeness judgment -
    see that method's own docstring for why).
    """

    if status_text.startswith("needs_attention"):
        return "error"

    if status_text == "ready" or status_text.startswith("attached"):
        return "success"

    return "warning"


def _load_picture(path: str) -> QPixmap:
    """A picture for a thumbnail. Qt first; when Qt cannot decode the file (some JPEG/PNG/WebP variants), Pillow
    is tried, so a picture that is really on disk is not hidden. A null pixmap means it truly cannot be read.
    """

    pixmap = QPixmap(path)

    if not pixmap.isNull():
        return pixmap

    try:
        from PIL import Image

        with Image.open(path) as picture:
            rgba = picture.convert("RGBA")
            data = rgba.tobytes("raw", "RGBA")
            image = QImage(
                data,
                rgba.width,
                rgba.height,
                4 * rgba.width,
                QImage.Format.Format_RGBA8888,
            )

            return QPixmap.fromImage(image.copy())
    except Exception:  # noqa: BLE001 - an unreadable file just has no thumbnail
        return QPixmap()


class _SceneVideoGenerationWorker(QObject):
    """
    Runs one Google Flow scene-generation call (one scene, or every
    planned scene) off the Qt main thread.

    Real Flow generation is a multi-minute, polling-based operation
    (SceneVideoGenerationService.generate_one/generate_all block on
    real waits) - calling it directly from a button handler would
    freeze the whole UI for however long that takes. Mirrors
    _RenderWorker's own established pattern exactly (bound-method
    signal connections, job_id carried as a plain attribute rather
    than a lambda closure) for the same real thread-affinity reason
    documented on that class - a lambda slot has no owning QObject for
    Qt's AutoConnection to detect, and silently runs on the wrong
    thread instead of being queued back to the GUI thread.

    Real-world finding: a multi-scene "Generate All" run genuinely can
    fail or be interrupted partway through (a browser crash on a later
    scene, an unrelated exception, the app closing) - losing every
    already-completed scene's real progress in that case, because
    nothing persisted it until the whole batch finished. scene_completed
    fires after every individual scene (via
    SceneVideoGenerationService.generate_all()'s on_scene_complete
    hook), carrying a deep-copied snapshot rather than the live job
    object - the worker thread keeps mutating the live job for the
    next scene immediately after emitting, so a listener reading the
    live object off the GUI thread could observe a torn, half-mutated
    state; a snapshot taken at a known-consistent instant has no such
    race. The `except Exception` below (not just RuntimeError/ValueError)
    exists for the same reason: a failure type this module hasn't seen
    before should still reach failed.emit() and get a chance to persist,
    not silently kill this thread with no signal at all.
    """

    finished = Signal()
    failed = Signal(str)
    scene_completed = Signal(object)

    def __init__(
        self,
        *,
        service: SceneGenerationDispatchService,
        job: VideoJob,
        scene_number: int | None,
        retry_after_auth: bool = False,
        forced_profile_id: str | None = None,
        verifier: ClipAttachmentVerificationService | None = None,
    ) -> None:
        super().__init__()

        self._service = service
        self._verifier = verifier
        self._job = job
        self.job = job
        self.job_id = job.id
        self.scene_number = scene_number
        self._retry_after_auth = retry_after_auth
        self._forced_profile_id = forced_profile_id

    def run(self) -> None:
        try:
            if self._retry_after_auth:
                assert self.scene_number is not None  # only ever set together
                self._service.retry_scene_after_auth(self._job, self.scene_number)
            elif self.scene_number is None:
                self._service.generate_all(
                    self._job,
                    forced_profile_id=self._forced_profile_id,
                    on_scene_complete=self._handle_scene_complete,
                )
            else:
                self._service.generate_one(self._job, self.scene_number)
        except Exception as error:  # noqa: BLE001 - reported to the UI thread
            self._verify_quietly()
            self.failed.emit(str(error))

            return

        self._verify_quietly()
        self.finished.emit()

    def _verify_quietly(self) -> None:
        """
        After a whole-project run, check that every scene really ended up
        with its own clip, so a run left unattended has its verdict waiting.
        Runs on this worker thread (it probes and thumbnails every clip) and
        can never fail the run itself - a check that cannot run is just
        absent, and the Check clips button is still there.
        """

        if self._verifier is None or self.scene_number is not None:
            return

        try:
            self._job.clip_verification_report = self._verifier.verify(self._job)
        except Exception:  # noqa: BLE001
            logger.exception("Post-generation clip check failed.")

    def _handle_scene_complete(self, job: VideoJob, scene_number: int) -> None:
        self.scene_completed.emit(job.model_copy(deep=True))


class _ClipVerificationWorker(QObject):
    """Runs one clip check off the Qt main thread (it runs ffprobe and
    ffmpeg once per clip). Same bound-method signal convention as
    _SceneVideoGenerationWorker; verifies a snapshot, so the GUI thread never
    shares the job with this one."""

    finished = Signal(object)
    failed = Signal(str)

    def __init__(
        self, *, verifier: ClipAttachmentVerificationService, job: VideoJob
    ) -> None:
        super().__init__()

        self._verifier = verifier
        self._job = job
        self.job_id = job.id

    def run(self) -> None:
        try:
            report = self._verifier.verify(self._job)
        except Exception as error:  # noqa: BLE001 - reported to the UI thread
            self.failed.emit(str(error))

            return

        self.finished.emit(report)


class _SourcePlanWorker(QObject):
    """Plans the clip sources (stock or AI) off the Qt main thread: it asks the AI and searches the stock
    sites. Works on a deep copy; the advice is brought back onto the real job on the GUI thread.
    """

    finished = Signal(object)
    failed = Signal(str)

    def __init__(
        self,
        *,
        service: SourcePlanningService,
        job: VideoJob,
        scene_numbers: list[int] | None,
    ) -> None:
        super().__init__()

        self._service = service
        self._job = job
        self._scene_numbers = scene_numbers
        self.job_id = job.id

    def run(self) -> None:
        try:
            suggestions = self._service.suggest(self._job, self._scene_numbers)
        except Exception as error:  # noqa: BLE001 - reported to the UI thread
            self.failed.emit(str(error))

            return

        self.finished.emit(suggestions)


class _ReferenceRefreshWorker(QObject):
    """Re-picks the references off the Qt main thread (it decodes and scores frames
    of every generated clip). Works on a deep copy; the result is brought back onto
    the real job on the GUI thread with ReferenceRefreshService.apply_to."""

    finished = Signal(object)
    failed = Signal(str)

    def __init__(self, *, service: ReferenceRefreshService, job: VideoJob) -> None:
        super().__init__()

        self._service = service
        self._job = job
        self.job_id = job.id

    def run(self) -> None:
        try:
            report = self._service.refresh(self._job)
        except Exception as error:  # noqa: BLE001 - reported to the UI thread
            self.failed.emit(str(error))

            return

        self.finished.emit((self._job, report))


class _ColorMatchWorker(QObject):
    """Measures the clips' colours off the Qt main thread (it decodes frames of every
    generated clip). Works on a deep copy; the corrections are brought back onto the
    real job on the GUI thread with ClipColorMatchingService.apply_to."""

    finished = Signal(object)
    failed = Signal(str)

    def __init__(self, *, service: ClipColorMatchingService, job: VideoJob) -> None:
        super().__init__()

        self._service = service
        self._job = job
        self.job_id = job.id

    def run(self) -> None:
        try:
            report = self._service.match(self._job)
        except Exception as error:  # noqa: BLE001 - reported to the UI thread
            self.failed.emit(str(error))

            return

        self.finished.emit((self._job, report))


class _SceneReferenceWorker(QObject):
    """Finds the frames offered for one scene's reference picture off the Qt main thread
    (it decodes several frames of each earlier clip)."""

    finished = Signal(object)
    failed = Signal(str)

    def __init__(
        self,
        *,
        service: SceneReferenceService,
        job: VideoJob,
        scene_number: int,
        cache_directory: Path,
        include_all: bool,
    ) -> None:
        super().__init__()

        self._service = service
        self._job = job
        self._scene_number = scene_number
        self._cache_directory = cache_directory
        self._include_all = include_all
        self.job_id = job.id
        self.scene_number = scene_number
        self.include_all = include_all

    def run(self) -> None:
        try:
            candidates = self._service.candidates(
                self._job,
                self._scene_number,
                cache_directory=self._cache_directory,
                include_all=self._include_all,
            )
        except Exception as error:  # noqa: BLE001 - reported to the UI thread
            self.failed.emit(str(error))

            return

        self.finished.emit(candidates)


class ClipWorkspaceView(QWidget):
    """
    Clip Workspace: per-scene duration and resolved-clip review, plus
    a bulk external-generation workflow.

    Mission Automation plans one visual clip per scene, sized to that
    scene's estimated_duration_seconds - there is no scene-splitting
    backend capability yet (a scene always maps to exactly one
    VideoClip). Most of this workspace is a review surface: each
    scene's planned duration next to its resolved VideoClip (once
    assets are acquired via the Render Workspace) and any workflow
    warnings recorded on the job.

    The one active workflow here is deliberately manual on the
    generation side: this app does not automate any external AI video
    tool's UI (see ScenePromptExportService/BulkClipIngestionService's
    docstrings). It exports every scene's prompt for a human to use in
    whatever tool they choose, then bulk-assigns the downloaded
    results back to their scenes through the same manual-upload
    workflow the Render Workspace already uses one file at a time.
    """

    def __init__(
        self,
        *,
        job_store: JobStore,
        asset_workflow_service: SceneAssetWorkflowService,
        on_change: Callable[[], None],
        scene_video_generation_service: SceneGenerationDispatchService | None = None,
        provider_registry: ProviderRegistry | None = None,
        clip_verification_service: ClipAttachmentVerificationService | None = None,
        reference_refresh_service: ReferenceRefreshService | None = None,
        recompile_prompts: Callable[[VideoJob], object] | None = None,
        scene_reference_service: SceneReferenceService | None = None,
        login_window_check: Callable[[], list[LoginWindow]] | None = None,
        source_planning_service_factory: (
            Callable[[], SourcePlanningService] | None
        ) = None,
    ) -> None:
        super().__init__()

        # Rebuilds the compiled prompts (deterministic, no Claude call) after a
        # scene is switched between graphic and live footage.
        self._recompile_prompts = recompile_prompts

        self._job_store = job_store
        self._clip_verification_service = (
            clip_verification_service
            or ClipAttachmentVerificationService(
                thumbnails_root=Path("data/clip_thumbnails")
            )
        )
        self._reference_refresh_service = (
            reference_refresh_service
            or ReferenceRefreshService(
                selection_service=ReferenceFrameSelectionService(),
                storage_root=Path("data/extracted_frames"),
            )
        )
        self._color_matching_service = ClipColorMatchingService()
        # A reference picture the operator picks for one scene (see SceneReferenceService).
        self._scene_reference_service = (
            scene_reference_service
            or SceneReferenceService(
                selection_service=ReferenceFrameSelectionService(),
                storage_root=Path("data/extracted_frames"),
            )
        )
        self._reference_finding: set[UUID] = set()
        self._reference_threads: dict[UUID, tuple[QThread, _SceneReferenceWorker]] = {}
        self._reference_dialog: ReferenceCandidatesDialog | None = None
        # Selection state, not a fact about the video: the "only scenes without a
        # reference" filter.
        self._only_scenes_without_reference = False
        self._matching_job_ids: set[UUID] = set()
        self._match_threads: dict[UUID, tuple[QThread, _ColorMatchWorker]] = {}
        self._match_notices: dict[UUID, tuple[str, str]] = {}
        # The source planner (stock or AI per scene). A factory, so the stock accounts the operator has set up
        # at the moment of the click are the ones searched.
        self._source_planning_service_factory = source_planning_service_factory
        self._login_window_check = login_window_check
        self._planning_job_ids: set[UUID] = set()
        self._planning_threads: dict[UUID, tuple[QThread, _SourcePlanWorker]] = {}
        self._planning_notices: dict[UUID, tuple[str, str]] = {}
        self._refreshing_job_ids: set[UUID] = set()
        self._refresh_threads: dict[UUID, tuple[QThread, _ReferenceRefreshWorker]] = {}
        # What the last refresh did, shown under the buttons. Feedback about an
        # action, not a fact about the video, so it lives with the view.
        self._refresh_notices: dict[UUID, tuple[str, str]] = {}
        self._verifying_job_ids: set[UUID] = set()
        self._verification_threads: dict[
            UUID, tuple[QThread, _ClipVerificationWorker]
        ] = {}
        self._on_change = on_change
        self._job_id: UUID | None = None
        self._selected_scene_numbers: set[int] = set()
        self._provider_registry = provider_registry
        # Holds the "Generate all scenes" account dropdown's current
        # combo box - rebuilt on every refresh() (matching this
        # view's own "no widgets survive a refresh" convention), so
        # _handle_generate_all_scene_videos() reads whatever the
        # operator currently has selected.
        self._generate_all_account_combo: QComboBox | None = None

        self._prompt_export_service = ScenePromptExportService()
        self._bulk_ingestion_service = BulkClipIngestionService(
            asset_workflow_service=asset_workflow_service
        )
        self._bulk_stock_assignment_service = BulkStockAssignmentService(
            asset_workflow_service=asset_workflow_service
        )

        # Optional: real Google Flow generation requires a configured
        # provider/account (browser profile, provider profile) that
        # not every install has - None disables the automatic
        # generation card entirely rather than failing to construct
        # this view, matching this codebase's established "optional to
        # preserve older call sites" convention.
        self._scene_video_generation_service = scene_video_generation_service
        self._generating_job_ids: set[UUID] = set()
        self._busy_tokens: dict[UUID, int] = {}
        self._generation_threads: dict[
            UUID, tuple[QThread, _SceneVideoGenerationWorker]
        ] = {}

        outer_layout = QVBoxLayout(self)
        outer_layout.setContentsMargins(0, 0, 0, 0)

        scroll_area = QScrollArea()
        scroll_area.setWidgetResizable(True)
        scroll_area.setFrameShape(QFrame.Shape.NoFrame)

        content_container = QWidget()
        self._layout = QVBoxLayout(content_container)
        self._layout.setContentsMargins(0, 12, 4, 0)
        self._layout.setSpacing(16)

        scroll_area.setWidget(content_container)
        outer_layout.addWidget(scroll_area)

        # Every action rebuilds this tab's cards; without this each one threw the
        # operator back to the top (see src/desktop/scroll_preservation.py).
        keep_scroll_on_refresh(self, scroll_area)

    def set_job(self, job_id: UUID) -> None:
        self._job_id = job_id

    def refresh(self, job: VideoJob) -> None:
        while self._layout.count():
            item = self._layout.takeAt(0)

            if item is None:
                continue

            widget = item.widget()

            if widget is not None:
                widget.deleteLater()

        self._build_summary_card(job)
        self._build_verification_card(job)
        self._build_automatic_generation_card(job)
        self._build_bulk_generation_card(job)
        self._build_clips_card(job)

    def _build_summary_card(self, job: VideoJob) -> None:
        frame, layout = card("Duration summary", icon_name="clapper")

        total_planned = sum(scene.estimated_duration_seconds for scene in job.scenes)
        total_resolved = sum(clip.duration_seconds for clip in job.video_clips)

        layout.addWidget(
            muted(
                f"{len(job.scenes)} scene(s) planned, "
                f"{total_planned}s total. "
                f"{len(job.video_clips)} clip(s) resolved, "
                f"{total_resolved}s total."
            )
        )

        duration_warnings = [
            warning for warning in job.warnings if "narration" in warning.lower()
        ]

        if duration_warnings:
            layout.addWidget(
                status_label(
                    "Duration warnings:\n"
                    + "\n".join(f"- {warning}" for warning in duration_warnings),
                    role="warning",
                )
            )

        self._layout.addWidget(frame)

    def _build_verification_card(self, job: VideoJob) -> None:
        """
        "Did every scene get the right clip?" - one verdict, then a still from
        each scene's clip beside its narration so the picture can be checked
        by eye. Filled in automatically at the end of Generate all scenes;
        Check clips re-runs it any time (after a manual swap, say).
        """

        frame, layout = card("Clip check", icon_name="clapper")

        if not job.scenes:
            layout.addWidget(small_muted("No scenes planned yet - see Content Studio."))
            self._layout.addWidget(frame)

            return

        checking = job.id in self._verifying_job_ids
        check_button = button(
            "Checking clips..." if checking else "Check clips now",
            variant="primary",
            icon_name="clapper",
        )
        check_button.setEnabled(not checking and job.id not in self._generating_job_ids)
        check_button.clicked.connect(self._handle_check_clips)

        bible = bible_in_use(job)
        has_identities = bible is not None and bool(bible.identities)
        refreshing = job.id in self._refreshing_job_ids
        refresh_button = button(
            "Refreshing references..." if refreshing else "Refresh references",
            icon_name="clapper",
        )
        refresh_button.setToolTip(
            "Re-pick each character's and place's reference picture from the "
            "clips generated so far, replacing one only when the new frame is "
            "clearly better. Existing clips are not changed."
        )
        refresh_button.setEnabled(
            has_identities
            and not refreshing
            and not checking
            and job.id not in self._generating_job_ids
        )
        refresh_button.setVisible(has_identities)
        refresh_button.clicked.connect(self._handle_refresh_references)
        layout.addLayout(row(check_button, refresh_button))

        notice = self._refresh_notices.get(job.id)

        if notice is not None:
            layout.addWidget(status_label(notice[0], role=notice[1]))

        self._build_color_matching_controls(layout, job, checking=checking)

        report = job.clip_verification_report

        if report is None:
            layout.addWidget(
                small_muted(
                    "Not checked yet. This runs by itself when Generate all scenes "
                    "finishes: it confirms every scene has a readable clip of the "
                    "right length, that no two scenes share the same footage, and "
                    "shows a still from each clip next to its narration."
                )
            )
            self._layout.addWidget(frame)

            return

        stale = report.clip_signature != clip_signature(job)
        layout.addWidget(self._verification_headline(report, stale=stale))

        # Scenes that need a look come first and in full; the ones that are
        # fine are tucked behind a button so a 100-scene project is not a
        # 100-row scroll. Every scene is still one click away.
        needs_attention = [
            r for r in report.scenes if r.severity != ClipVerificationSeverity.OK
        ]
        fine = [r for r in report.scenes if r.severity == ClipVerificationSeverity.OK]

        if needs_attention:
            layout.addWidget(subheading(f"Needs attention ({len(needs_attention)})"))
            layout.addWidget(
                ExpandableList(
                    [self._verification_row(r) for r in needs_attention],
                    visible_count=_CLIP_CHECK_PROBLEM_ROWS_VISIBLE,
                    noun="scenes needing attention",
                )
            )

        if fine:
            layout.addWidget(subheading(f"OK ({len(fine)})"))
            layout.addWidget(
                ExpandableList(
                    [self._verification_row(r) for r in fine],
                    visible_count=_CLIP_CHECK_OK_ROWS_VISIBLE,
                    noun="OK scenes",
                )
            )

        self._layout.addWidget(frame)

    @staticmethod
    def _verification_headline(
        report: ClipAttachmentVerificationReport, *, stale: bool
    ) -> QLabel:
        checked_at = report.verified_at.astimezone().strftime("%H:%M")
        total = len(report.scenes)

        if stale:
            return status_label(
                f"Out of date - the clips changed after this check ({checked_at}). "
                "Check again before trusting it.",
                role="warning",
            )

        if report.is_clean:
            return status_label(
                f"All {total} scene(s) have a readable clip of the right length and "
                f"no repeated footage (checked {checked_at}). Compare each still with "
                "its narration below.",
                role="success",
            )

        parts = [f"{report.ok_count} OK"]

        if report.warning_count:
            parts.append(f"{report.warning_count} to look at")

        if report.error_count:
            parts.append(f"{report.error_count} with a problem")

        return status_label(
            f"{total} scene(s): {', '.join(parts)} (checked {checked_at}).",
            role="error" if report.error_count else "warning",
        )

    @staticmethod
    def _verification_row(result: SceneClipVerification) -> QFrame:
        row_frame = QFrame()
        row_frame.setProperty("sceneRow", True)

        row_layout = QHBoxLayout(row_frame)
        row_layout.setContentsMargins(12, 8, 12, 8)
        row_layout.setSpacing(12)

        picture = QLabel()
        picture.setFixedWidth(176)
        picture.setAlignment(Qt.AlignmentFlag.AlignCenter)

        pixmap = QPixmap(result.thumbnail_file) if result.thumbnail_file else QPixmap()

        if pixmap.isNull():
            picture.setText("No preview")
            picture.setProperty("role", "small-muted")
            picture.setFixedHeight(99)
        else:
            picture.setPixmap(
                pixmap.scaledToWidth(176, Qt.TransformationMode.SmoothTransformation)
            )

        row_layout.addWidget(picture)

        text_layout = QVBoxLayout()
        text_layout.setSpacing(3)

        lengths = (
            f"{result.actual_seconds:g}s of footage"
            if result.actual_seconds is not None
            else "length unknown"
        )

        if result.expected_seconds is not None:
            lengths += f" for {result.expected_seconds:g}s of narration"

        verdict = {
            ClipVerificationSeverity.OK: "OK",
            ClipVerificationSeverity.WARNING: "Look at this",
            ClipVerificationSeverity.ERROR: "Problem",
        }[result.severity]
        text_layout.addWidget(
            badge(
                f"#{result.scene_number} {result.scene_title} - {verdict}"
                + (f" - {result.provider}" if result.provider else "")
            )
        )
        text_layout.addWidget(small_muted(lengths))

        narration = result.narration

        if len(narration) > 160:
            narration = narration[:157] + "..."

        text_layout.addWidget(small_muted(narration))

        for reference in result.references:
            text_layout.addLayout(ClipWorkspaceView._reference_line(reference))

        for issue in result.issues:
            if issue.code in _REFERENCE_ISSUE_CODES:
                continue

            text_layout.addWidget(
                status_label(
                    issue.message,
                    role=(
                        "error"
                        if issue.severity == ClipVerificationSeverity.ERROR
                        else "warning"
                    ),
                )
            )

        row_layout.addLayout(text_layout, stretch=1)

        return row_frame

    @staticmethod
    def _reference_line(reference: SceneReferenceStatus) -> QHBoxLayout:
        """One character or place on screen: its reference picture (so it can be
        compared with the still beside it) and what became of it in this scene."""

        line = QHBoxLayout()
        line.setSpacing(8)

        picture = QLabel()
        picture.setFixedSize(44, 44)
        picture.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pixmap = (
            QPixmap(reference.reference_file) if reference.reference_file else QPixmap()
        )

        if pixmap.isNull():
            picture.setText("-")
            picture.setProperty("role", "small-muted")
        else:
            picture.setPixmap(
                pixmap.scaled(
                    44,
                    44,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )

        line.addWidget(picture)

        kind = "character" if reference.is_person else "place"
        name = reference.name

        if reference.state == ReferenceUse.NO_REFERENCE:
            label: QLabel = status_label(
                f"{name} is on screen but has no reference picture yet - this "
                f"{kind} is held to the written description only.",
                role="warning",
            )
        elif reference.state == ReferenceUse.NOT_ATTACHED:
            label = status_label(
                f"{name} has a reference (from scene {reference.reference_scene}) "
                "but this scene was generated without it - they may not look the "
                "same as in the other scenes.",
                role="warning",
            )
        elif reference.state == ReferenceUse.SOURCE_SCENE:
            label = small_muted(
                f"{name} ({kind}) - this scene is where their reference was taken from"
            )
        elif reference.state == ReferenceUse.BEFORE_REFERENCE:
            label = small_muted(
                f"{name} ({kind}) - generated before a reference existed"
            )
        else:
            label = small_muted(f"{name} ({kind}) - reference attached")

        line.addWidget(label, stretch=1)

        return line

    # ------------------------------------------------------- colour matching

    def _build_color_matching_controls(
        self, layout: QVBoxLayout, job: VideoJob, *, checking: bool
    ) -> None:
        """Bring the generated clips toward one shared look. Off by default; the
        measuring button works out each clip's mild correction, and the render applies
        them while the checkbox is on. The clip files are never changed."""

        matching = job.id in self._matching_job_ids
        has_clips = any(clip.local_file for clip in job.video_clips)

        checkbox = QCheckBox("Match colours between scenes when rendering")
        checkbox.setChecked(job.color_matching_enabled)
        checkbox.setToolTip(
            "Each clip is nudged a little toward the typical brightness, colour and "
            "warmth of the video so a bright clip does not jump out between dark ones."
        )
        checkbox.toggled.connect(self._handle_color_matching_toggled)
        layout.addWidget(checkbox)

        measure_button = button(
            "Measuring..." if matching else "Measure clip colours", icon_name="clapper"
        )
        measure_button.setEnabled(
            has_clips
            and not matching
            and not checking
            and job.id not in self._generating_job_ids
        )
        measure_button.clicked.connect(self._handle_match_colours)
        layout.addLayout(row(measure_button))

        notice = self._match_notices.get(job.id)

        if notice is not None:
            layout.addWidget(status_label(notice[0], role=notice[1]))
        elif self._colours_are_stale(job):
            layout.addWidget(
                status_label(
                    "A clip was regenerated since the colours were measured, so the "
                    "corrections are out of date. They are measured again when you "
                    "render, or press the button to do it now.",
                    role="warning",
                )
            )
        elif any(clip.color_correction is not None for clip in job.video_clips):
            layout.addWidget(
                small_muted(
                    "Corrections are measured - they are applied at render while the "
                    "box above is ticked."
                )
            )

    @staticmethod
    def _colours_are_stale(job: VideoJob) -> bool:
        try:
            return ClipColorMatchingService.is_stale(job)
        except OSError:
            return False

    def _handle_color_matching_toggled(self, checked: bool) -> None:
        job = self._current_job()

        if job is None or job.color_matching_enabled == checked:
            return

        job.color_matching_enabled = checked
        self._job_store.add(job)
        self._on_change()

    def _handle_match_colours(self) -> None:
        job = self._current_job()

        if job is None or job.id in self._matching_job_ids:
            return

        thread = QThread()
        worker = _ColorMatchWorker(
            service=self._color_matching_service, job=job.model_copy(deep=True)
        )
        worker.moveToThread(thread)
        thread.job_id = job.id  # type: ignore[attr-defined]

        thread.started.connect(worker.run)
        worker.finished.connect(self._handle_match_finished)
        worker.failed.connect(self._handle_match_failed)
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(self._handle_match_thread_finished)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)

        self._match_threads[job.id] = (thread, worker)
        self._matching_job_ids.add(job.id)
        self._match_notices.pop(job.id, None)

        self._rebuild_card(job)

        thread.start()

    def _handle_match_finished(self, result: object) -> None:
        worker = self.sender()

        if not isinstance(worker, _ColorMatchWorker):
            return

        job_id = worker.job_id
        self._matching_job_ids.discard(job_id)

        if not isinstance(result, tuple) or len(result) != 2:
            return

        matched, report = result
        job = self._job_store.get(job_id)

        if job is not None and isinstance(report, ColorMatchingReport):
            ClipColorMatchingService.apply_to(job, matched)

            if report.corrected_count and not job.color_matching_enabled:
                job.color_matching_enabled = True

            self._job_store.add(job)
            self._match_notices[job_id] = (
                report.text(),
                "success" if report.corrected_count else "warning",
            )

        if job_id == self._job_id:
            self._on_change()

    def _handle_match_failed(self, message: str) -> None:
        worker = self.sender()

        if not isinstance(worker, _ColorMatchWorker):
            return

        job_id = worker.job_id
        self._matching_job_ids.discard(job_id)
        self._match_notices[job_id] = (
            f"Colours could not be measured: {message}",
            "error",
        )

        if job_id == self._job_id:
            self._on_change()

    def _handle_match_thread_finished(self) -> None:
        thread = self.sender()
        job_id = getattr(thread, "job_id", None)

        if job_id is not None:
            self._match_threads.pop(job_id, None)

    def _handle_refresh_references(self) -> None:
        job = self._current_job()

        if job is None or job.id in self._refreshing_job_ids:
            return

        thread = QThread()
        worker = _ReferenceRefreshWorker(
            service=self._reference_refresh_service, job=job.model_copy(deep=True)
        )
        worker.moveToThread(thread)
        thread.job_id = job.id  # type: ignore[attr-defined]

        thread.started.connect(worker.run)
        worker.finished.connect(self._handle_refresh_finished)
        worker.failed.connect(self._handle_refresh_failed)
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(self._handle_refresh_thread_finished)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)

        self._refresh_threads[job.id] = (thread, worker)
        self._refreshing_job_ids.add(job.id)
        self._refresh_notices.pop(job.id, None)

        self._rebuild_card(job)

        thread.start()

    def _handle_refresh_finished(self, result: object) -> None:
        worker = self.sender()

        if not isinstance(worker, _ReferenceRefreshWorker):
            return

        job_id = worker.job_id
        self._refreshing_job_ids.discard(job_id)

        if not isinstance(result, tuple) or len(result) != 2:
            return

        refreshed, report = result
        job = self._job_store.get(job_id)

        if job is not None and isinstance(report, ReferenceRefreshReport):
            ReferenceRefreshService.apply_to(job, refreshed)
            self._job_store.add(job)
            self._refresh_notices[job_id] = (
                report.text(),
                "success" if report.replaced_count else "warning",
            )

        if job_id == self._job_id:
            self._on_change()

    def _handle_refresh_failed(self, message: str) -> None:
        worker = self.sender()

        if not isinstance(worker, _ReferenceRefreshWorker):
            return

        job_id = worker.job_id
        self._refreshing_job_ids.discard(job_id)
        self._refresh_notices[job_id] = (
            f"References could not be refreshed: {message}",
            "error",
        )

        if job_id == self._job_id:
            self._on_change()

    def _handle_refresh_thread_finished(self) -> None:
        thread = self.sender()
        job_id = getattr(thread, "job_id", None)

        if job_id is not None:
            self._refresh_threads.pop(job_id, None)

    def _handle_check_clips(self) -> None:
        job = self._current_job()

        if job is None or job.id in self._verifying_job_ids:
            return

        thread = QThread()
        worker = _ClipVerificationWorker(
            verifier=self._clip_verification_service,
            job=job.model_copy(deep=True),
        )
        worker.moveToThread(thread)
        thread.job_id = job.id  # type: ignore[attr-defined]

        thread.started.connect(worker.run)
        worker.finished.connect(self._handle_verification_finished)
        worker.failed.connect(self._handle_verification_failed)
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(self._handle_verification_thread_finished)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)

        self._verification_threads[job.id] = (thread, worker)
        self._verifying_job_ids.add(job.id)

        self._rebuild_card(job)

        thread.start()

    def _handle_verification_finished(self, report: object) -> None:
        worker = self.sender()

        if not isinstance(worker, _ClipVerificationWorker):
            return

        job_id = worker.job_id
        self._verifying_job_ids.discard(job_id)

        job = self._job_store.get(job_id)

        if job is not None and isinstance(report, ClipAttachmentVerificationReport):
            job.clip_verification_report = report
            self._job_store.add(job)

        if job_id == self._job_id:
            self._on_change()

    def _handle_verification_failed(self, message: str) -> None:
        worker = self.sender()

        if not isinstance(worker, _ClipVerificationWorker):
            return

        job_id = worker.job_id
        self._verifying_job_ids.discard(job_id)

        if job_id == self._job_id:
            show_recoverable_error(self, "Clip check failed", message)
            self._on_change()

    def _handle_verification_thread_finished(self) -> None:
        thread = self.sender()
        job_id = getattr(thread, "job_id", None)

        if job_id is not None:
            self._verification_threads.pop(job_id, None)

    def _build_automatic_generation_card(self, job: VideoJob) -> None:
        """
        Real, automatic Google Flow generation: submit -> poll ->
        download -> attach per scene, via SceneVideoGenerationService.

        Separate from the manual export/bulk-ingest workflow below,
        which remains available unchanged - this is an additional,
        faster path for a project with a real Flow account configured,
        not a replacement.
        """

        frame, layout = card(
            f"Automatic scene generation ({self._provider_label(job)})",
            icon_name="clapper",
        )

        service = self._scene_video_generation_service

        if service is None:
            layout.addWidget(
                small_muted(
                    "No Google Flow provider is configured for this "
                    "installation - use the manual export workflow below."
                )
            )
            self._layout.addWidget(frame)

            return

        if not job.scenes:
            layout.addWidget(small_muted("No scenes planned yet - see Content Studio."))
            self._layout.addWidget(frame)

            return

        is_generating = job.id in self._generating_job_ids

        completeness_service = SceneCompletenessService()
        report = completeness_service.check(job)
        entries_by_scene = {entry.scene_number: entry for entry in report.entries}

        ready_count = sum(
            1
            for entry in report.entries
            if entry.status == SceneCompletenessStatus.READY
        )
        layout.addWidget(
            muted(f"{ready_count} / {len(report.entries)} scene(s) ready.")
        )

        if is_generating:
            layout.addWidget(
                status_label(
                    "Generating - this can take several minutes per scene.",
                    role="warning",
                )
            )

        all_button = button(
            "Generate all scenes", variant="primary", icon_name="clapper"
        )
        all_button.setEnabled(not is_generating and ready_count < len(report.entries))
        all_button.clicked.connect(self._handle_generate_all_scene_videos)

        account_combo = QComboBox()
        account_combo.setEnabled(not is_generating)
        self._populate_account_combo(account_combo, selected_profile_id=None)
        self._generate_all_account_combo = account_combo

        layout.addLayout(row(all_button, account_combo))

        if job.video_provider == VideoProvider.MUSE and not self._enabled_accounts_of(
            "muse"
        ):
            layout.addWidget(
                status_label(
                    "This project uses Muse, but no Muse account is switched on - turn one on "
                    "in the Muse screen (top bar), or the scenes cannot be generated.",
                    role="warning",
                )
            )

        refresh_button = button("Refresh clip lengths", icon_name="clapper")
        refresh_button.setEnabled(not is_generating)
        refresh_button.setToolTip(
            "After the voiceover was made again: re-reads the voice lengths and marks the clips "
            "that are now shorter than their voice. It does not generate anything."
        )
        refresh_button.clicked.connect(self._handle_refresh_clips_to_voiceover)
        layout.addWidget(refresh_button, alignment=_LEFT)

        short_scenes = [
            scene.scene_number
            for scene in sorted(job.scenes, key=lambda item: item.scene_number)
            if self._short_clip_lengths(job, scene) is not None
        ]

        if short_scenes:
            layout.addWidget(
                status_label(
                    "Clips shorter than their voice: scene "
                    + ", ".join(str(number) for number in short_scenes)
                    + ". Press Regenerate on those rows to make them fit.",
                    role="warning",
                )
            )

        missing_reference = self._scene_reference_service.scenes_needing_reference(job)
        layout.addWidget(
            small_muted(
                f"{len(missing_reference)} of {len(job.scenes)} scene(s) have no "
                "reference picture. A reference keeps scenery and light the same from "
                "shot to shot."
            )
        )
        only_missing = QCheckBox("Show only scenes without a reference")
        only_missing.setChecked(self._only_scenes_without_reference)
        only_missing.toggled.connect(self._handle_reference_filter_toggled)
        layout.addWidget(only_missing)

        for scene in sorted(job.scenes, key=lambda scene: scene.scene_number):
            if (
                self._only_scenes_without_reference
                and scene.scene_number not in missing_reference
            ):
                continue

            entry = entries_by_scene.get(scene.scene_number)

            row_layout = QVBoxLayout()
            row_layout.setContentsMargins(0, 4, 0, 4)
            row_layout.setSpacing(2)

            row_layout.addWidget(
                small_muted(
                    f"Scene {scene.scene_number}: {scene.title}  \u00b7  "
                    f"{self._clip_length_text(job, scene)}"
                )
            )

            if entry is not None:
                row_layout.addWidget(
                    status_label(
                        f"{entry.status.value} - {entry.detail}",
                        role=_COMPLETENESS_STATUS_ROLE[entry.status],
                    )
                )

            # Multi-clip scene splitting (2026-09-29): a split scene's
            # entry above reports only its MOST RECENT sub-clip's
            # state - this breakdown gives an operator visibility into
            # which specific sub-clip is stuck, mirroring the Prompts
            # tab's own "Part X of Y" labeling for the same feature.
            # Read-only by design: Generate/Abandon/Retry below still
            # act on the whole scene, since generate_one() already
            # resumes a split scene from wherever it left off.
            sub_clip_statuses = completeness_service.sub_clip_statuses(
                job, scene.scene_number
            )

            for index, sub_clip_status in sub_clip_statuses:
                row_layout.addWidget(
                    status_label(
                        f"Part {index + 1} of {len(sub_clip_statuses)}: "
                        f"{sub_clip_status}",
                        role=_sub_clip_status_role(sub_clip_status),
                    )
                )

            pinned_note = self._pinned_to_other_provider_note(job, scene)

            if pinned_note is not None:
                row_layout.addWidget(status_label(pinned_note, role="warning"))

            self._add_graphic_treatment_row(row_layout, job, scene)
            reference = self._scene_reference_service.status(job, scene)
            self._add_scene_reference_line(row_layout, reference, scene.scene_number)

            too_short = self._too_short_text(job, scene)

            if too_short is not None:
                row_layout.addWidget(status_label(too_short, role="warning"))

            if not sub_clip_statuses:
                plan_text = self._planned_split_text(job, scene)

                if plan_text is not None:
                    row_layout.addWidget(small_muted(plan_text))

            stuck_on_auth = self._auth_required_attempt(job, scene.scene_number)
            stuck_other = (
                self._other_stuck_attempt(job, scene.scene_number)
                if stuck_on_auth is None
                else None
            )

            # A scene stuck waiting for a login also needs a way OUT: "Retry after login" resumes the
            # attempt on the account that asked for it, so a scene whose account was changed or whose login
            # cannot be fixed stayed pointed at the old account (live, 2026-12-08, another machine). The
            # attempt never started generating, so dropping it is safe and the scene can be generated again
            # with another account.
            abandon_auth_button: QPushButton | None = None

            if stuck_on_auth is not None:
                abandon_auth_button = button("Abandon attempt", variant="danger")
                abandon_auth_button.setEnabled(not is_generating)
                abandon_auth_button.setToolTip(
                    "Drop this stuck attempt (it never started generating) so the scene can be "
                    "generated again - for example with another account."
                )
                abandon_auth_button.clicked.connect(
                    lambda checked=False, number=scene.scene_number: (
                        self._handle_abandon_stuck_attempt(number)
                    )
                )
                primary_button = button("Retry after login", variant="primary")
                primary_button.setEnabled(not is_generating)
                primary_button.clicked.connect(
                    lambda checked=False, number=scene.scene_number: (
                        self._handle_retry_scene_after_auth(number)
                    )
                )
            elif stuck_other is not None:
                primary_button = button("Abandon attempt", variant="danger")
                primary_button.setEnabled(not is_generating)
                primary_button.clicked.connect(
                    lambda checked=False, number=scene.scene_number: (
                        self._handle_abandon_stuck_attempt(number)
                    )
                )
            else:
                primary_button = button(
                    "Regenerate"
                    if entry is not None
                    and entry.status == SceneCompletenessStatus.READY
                    else "Generate"
                )
                primary_button.setEnabled(not is_generating)
                primary_button.clicked.connect(
                    lambda checked=False, number=scene.scene_number: (
                        self._handle_generate_scene_video(number)
                    )
                )

            # Real-world finding, 2026-09-26: the only manual-upload
            # path used to be the separate "Bulk external generation"
            # card below (export every prompt, generate elsewhere,
            # re-import a whole folder at once) - awkward for the
            # actual live workflow of generating most scenes
            # automatically and only a few manually (e.g. through a
            # second provider). This button attaches one file to just
            # this scene, right where the decision to generate it
            # automatically is already being made.
            upload_button = button("Upload...", icon_name="upload")
            upload_button.setEnabled(not is_generating)
            part_count = planned_part_count(job, scene)

            if part_count > 1:
                # A scene made of several clips: one file cannot stand for all of them, so the
                # operator says which part the file is.
                part_menu = QMenu(upload_button)

                for part_index in range(part_count):
                    part_menu.addAction(f"Part {part_index + 1}").triggered.connect(
                        lambda checked=False, number=scene.scene_number, part=part_index, count=part_count: (
                            self._handle_upload_scene_part(number, part, count)
                        )
                    )

                upload_button.setMenu(part_menu)
            else:
                upload_button.clicked.connect(
                    lambda checked=False, number=scene.scene_number: (
                        self._handle_upload_scene_clip(number)
                    )
                )

            use_generated_button: QPushButton | None = None

            if generated_parts_available(job, scene):
                use_generated_button = button("Use generated clips", variant="primary")
                use_generated_button.setEnabled(not is_generating)
                use_generated_button.clicked.connect(
                    lambda checked=False, number=scene.scene_number: (
                        self._handle_use_generated_parts(number)
                    )
                )

            has_resolved_clip = (
                entry is not None and entry.status == SceneCompletenessStatus.READY
            )
            remove_button = button("Remove", variant="danger")
            remove_button.setEnabled(not is_generating and has_resolved_clip)
            remove_button.clicked.connect(
                lambda checked=False, number=scene.scene_number: (
                    self._handle_remove_scene_clip(number)
                )
            )

            # Per-scene account picker (locked design, generalized to
            # both providers once Muse existed): "Auto" (None) keeps
            # today's priority-based routing unchanged; picking a
            # specific account routes that scene's next Generate click
            # through SceneGenerationDispatchService to whichever
            # provider that account actually belongs to.
            account_combo = QComboBox()
            account_combo.setEnabled(not is_generating)
            self._populate_account_combo(
                account_combo, selected_profile_id=scene.preferred_profile_id
            )
            account_combo.currentIndexChanged.connect(
                lambda index, combo=account_combo, number=scene.scene_number: (
                    self._handle_scene_preferred_profile_changed(
                        number, combo.itemData(index)
                    )
                )
            )

            # stretch_at_end (row()'s own default, True) is what keeps
            # these three compact and left-aligned - a real, found bug
            # in the original per-scene Upload button pass: passing
            # stretch_at_end=False here left nothing to absorb the
            # row's leftover width, so Qt's own layout gave it to the
            # buttons themselves instead, stretching them to fill the
            # whole card - confirmed by comparison against the
            # Dashboard's own "Continue Production"/"Delete Project"
            # row, which already uses this same row() helper's default
            # and renders compact.
            reference_buttons: list[QWidget] = []

            if reference.role != "muted":
                reference_button = button(
                    "Change reference" if reference.has_override else "Add reference"
                )
                reference_button.setEnabled(
                    not is_generating and job.id not in self._reference_finding
                )
                reference_button.clicked.connect(
                    lambda checked=False, number=scene.scene_number: (
                        self._handle_scene_reference(number, include_all=False)
                    )
                )
                reference_buttons.append(reference_button)

            upload_reference_button = button(
                "Upload reference image(s)", variant="ghost"
            )
            upload_reference_button.setToolTip(
                "Add one or more pictures from your computer (PNG, JPG or WebP) to this scene's "
                "references. It is sent in addition to the others; nothing is replaced."
            )
            upload_reference_button.setEnabled(not is_generating)
            upload_reference_button.clicked.connect(
                lambda checked=False, number=scene.scene_number: (
                    self._handle_upload_scene_reference(number)
                )
            )
            reference_buttons.append(upload_reference_button)

            if reference.has_override:
                clear_reference_button = button("Remove my reference", variant="ghost")
                clear_reference_button.setEnabled(not is_generating)
                clear_reference_button.clicked.connect(
                    lambda checked=False, number=scene.scene_number: (
                        self._handle_clear_scene_reference(number)
                    )
                )
                reference_buttons.append(clear_reference_button)

            row_layout.addLayout(
                row(
                    primary_button,
                    *([abandon_auth_button] if abandon_auth_button else []),
                    *([use_generated_button] if use_generated_button else []),
                    upload_button,
                    remove_button,
                    account_combo,
                    *reference_buttons,
                )
            )

            layout.addLayout(row_layout)

        self._layout.addWidget(frame)

    def _add_scene_reference_line(
        self, row_layout: QVBoxLayout, reference: object, scene_number: int
    ) -> None:
        """One line under a scene: its reference picture (if it has one) and where it
        came from, or why it has none."""

        from src.services.scene_reference_service import SceneReferenceStatus

        if not isinstance(reference, SceneReferenceStatus):
            return

        line = QHBoxLayout()

        # Every picture that goes with the scene, side by side (a scene with two characters
        # shows both), not just the first.
        paths = list(reference.image_paths) or (
            [reference.image_path] if reference.image_path is not None else []
        )

        job = self._current_job()
        scene = (
            next((s for s in job.scenes if s.scene_number == scene_number), None)
            if job is not None
            else None
        )
        uploads = (
            uploaded_references(job.extracted_frame_asset_index, scene)
            if job is not None and scene is not None
            else []
        )
        uploaded_paths = {upload.source_path for upload in uploads}

        for index, path in enumerate(paths):
            if path in uploaded_paths:
                continue  # drawn below, each with its own remove button

            pixmap = _load_picture(path)

            if pixmap.isNull():
                continue

            picture = QLabel()
            picture.setPixmap(
                pixmap.scaledToWidth(72, Qt.TransformationMode.SmoothTransformation)
            )
            name = (
                reference.image_names[index]
                if index < len(reference.image_names)
                else None
            )

            if not name:
                line.addWidget(picture)
                continue

            # One cross per picture: takes just that character or place off this scene.
            cell = QVBoxLayout()
            cross = QPushButton()
            cross.setIcon(icon("x-circle"))
            cross.setFixedSize(28, 28)
            cross.setToolTip(f"Remove {name} from this scene")
            cross.setAccessibleName(f"Remove {name} from scene {scene_number}")
            cross.clicked.connect(
                lambda _=False, n=name, s=scene_number: self._handle_remove_reference(
                    n, s
                )
            )
            cell.addWidget(picture)
            cell.addWidget(cross, alignment=Qt.AlignmentFlag.AlignHCenter)
            line.addLayout(cell)

        for upload in uploads:
            pixmap = _load_picture(upload.source_path)

            picture = QLabel()

            if pixmap.isNull():
                # Qt and Pillow both failed to draw it: say so and keep the cross, so the picture can be
                # removed - never silently hide an uploaded picture (the operator then thinks nothing happened).
                picture.setText(
                    "This picture cannot be shown.\nIt will still be sent; remove\nit if it looks wrong."
                )
                picture.setWordWrap(True)
                picture.setMaximumWidth(150)
                picture.setStyleSheet("color: #b45309;")
            else:
                picture.setPixmap(
                    pixmap.scaledToWidth(72, Qt.TransformationMode.SmoothTransformation)
                )

            cell = QVBoxLayout()
            cross = QPushButton()
            cross.setIcon(icon("x-circle"))
            cross.setFixedSize(28, 28)
            cross.setToolTip("Remove this uploaded picture from the scene")
            cross.setAccessibleName(
                f"Remove uploaded reference picture from scene {scene_number}"
            )
            cross.clicked.connect(
                lambda _=False, a=upload.asset_id, s=scene_number: (
                    self._handle_remove_uploaded_reference(s, a)
                )
            )
            cell.addWidget(picture)
            cell.addWidget(cross, alignment=Qt.AlignmentFlag.AlignHCenter)
            # A few words saying what the picture shows: the prompt then names it ("reference image 2
            # shows the old man's hands") and the beat about it is told to use it.
            name_box = QLineEdit()
            name_box.setMaximumWidth(150)
            name_box.setMaxLength(MAX_PICTURE_LABEL_CHARACTERS)
            name_box.setPlaceholderText("What is it? e.g. the lane")
            name_box.setAccessibleName(
                f"Name of uploaded picture {upload.asset_id[:8]} in scene {scene_number}"
            )
            name_box.setText(
                scene.extra_reference_labels.get(upload.asset_id, "")
                if scene is not None
                else ""
            )
            name_box.editingFinished.connect(
                lambda box=name_box, a=upload.asset_id, s=scene_number: (
                    self._handle_name_uploaded_reference(s, a, box.text())
                )
            )
            cell.addWidget(name_box)
            line.addLayout(cell)

        line.addWidget(
            (
                status_label(reference.text, role=reference.role)
                if reference.role in ("success", "warning")
                else small_muted(reference.text)
            ),
            stretch=1,
        )
        row_layout.addLayout(line)

        if job is not None and scene is not None and uploads:
            package = job.cinematic_prompt_package
            compiled = (
                package.prompt_for_scene(scene_number) if package is not None else None
            )

            for warning in picture_warnings(
                scene, uploads, compiled.prompt_text if compiled else None
            ):
                row_layout.addWidget(status_label(warning, role="warning"))

    def _handle_name_uploaded_reference(
        self, scene_number: int, asset_id: str, label: str
    ) -> None:
        """Save the name of one uploaded picture. Deliberately no card rebuild: the box keeps the
        focus and the scroll position (a rebuild here would jump the tab)."""

        job = self._current_job()

        if job is None:
            return

        try:
            self._scene_reference_service.set_uploaded_label(
                job, scene_number, asset_id, label
            )
        except ValueError:
            return

        self._job_store.add(job)

    def _handle_reference_filter_toggled(self, checked: bool) -> None:
        if self._only_scenes_without_reference == checked:
            return

        self._only_scenes_without_reference = checked
        job = self._current_job()

        if job is not None:
            self._rebuild_card(job)

    def _handle_scene_reference(self, scene_number: int, *, include_all: bool) -> None:
        job = self._current_job()

        if job is None or job.id in self._reference_finding:
            return

        thread = QThread()
        worker = _SceneReferenceWorker(
            service=self._scene_reference_service,
            job=job.model_copy(deep=True),
            scene_number=scene_number,
            cache_directory=Path("data/reference_candidates") / str(job.id),
            include_all=include_all,
        )
        worker.moveToThread(thread)
        thread.job_id = job.id  # type: ignore[attr-defined]

        thread.started.connect(worker.run)
        worker.finished.connect(self._handle_scene_reference_candidates)
        worker.failed.connect(self._handle_scene_reference_failed)
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(self._handle_scene_reference_thread_finished)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)

        self._reference_threads[job.id] = (thread, worker)
        self._reference_finding.add(job.id)
        self._rebuild_card(job)

        thread.start()

    def _handle_scene_reference_candidates(self, result: object) -> None:
        worker = self.sender()

        if not isinstance(worker, _SceneReferenceWorker):
            return

        self._reference_finding.discard(worker.job_id)
        job = self._job_store.get(worker.job_id)

        if job is not None and worker.job_id == self._job_id:
            self._rebuild_card(job)

        if not isinstance(result, list) or not result or worker.job_id != self._job_id:
            return

        candidates: list[ReferenceCandidate] = result
        scene_number = worker.scene_number
        dialog = ReferenceCandidatesDialog(
            self,
            identity_name=f"scene {scene_number}",
            candidates=candidates,
            intro=(
                f"Frames of clips made before scene {scene_number}, nearest scenes "
                "first (scenes planned in the same place come first). The one you pick "
                f"is the reference picture scene {scene_number} is generated with - it "
                "keeps the scenery and light the same. Pick a frame without text on it."
            ),
            more_text=(
                None if worker.include_all else "Show frames from all earlier scenes"
            ),
        )
        dialog.chosen.connect(
            lambda index: self._handle_use_scene_reference(
                scene_number, candidates[index]
            )
        )
        dialog.show_more.connect(
            lambda: self._handle_scene_reference(scene_number, include_all=True)
        )
        self._reference_dialog = dialog
        dialog.open()

    def _handle_scene_reference_failed(self, message: str) -> None:
        worker = self.sender()

        if not isinstance(worker, _SceneReferenceWorker):
            return

        self._reference_finding.discard(worker.job_id)
        job = self._job_store.get(worker.job_id)

        if job is None:
            return

        job.errors.append(f"Could not offer reference frames: {message}")
        self._job_store.add(job)
        show_recoverable_error(self, "Step failed", message)

        if worker.job_id == self._job_id:
            self._rebuild_card(job)
            self._on_change()

    def _handle_scene_reference_thread_finished(self) -> None:
        thread = self.sender()
        job_id = getattr(thread, "job_id", None)

        if job_id is not None:
            self._reference_threads.pop(job_id, None)

    def _handle_use_scene_reference(
        self, scene_number: int, candidate: ReferenceCandidate
    ) -> None:
        job = self._current_job()

        if job is None:
            return

        try:
            self._scene_reference_service.set_override(job, scene_number, candidate)
        except ValueError as error:
            job.errors.append(f"Could not use that frame: {error}")
            show_recoverable_error(self, "Step failed", str(error))
            self._job_store.add(job)
            self._on_change()

            return

        self._job_store.add(job)
        self._on_change()

    def _handle_remove_reference(self, name: str, scene_number: int) -> None:
        job = self._current_job()

        if job is None:
            return

        remove_from_scene(job, name, scene_number)
        self._job_store.add(job)
        self._on_change()

    def _handle_upload_scene_reference(self, scene_number: int) -> None:
        job = self._current_job()

        if job is None:
            return

        file_paths, _selected_filter = QFileDialog.getOpenFileNames(
            self,
            f"Upload reference images for scene {scene_number}",
            "",
            "Pictures (*.png *.jpg *.jpeg *.webp)",
        )

        if not file_paths:
            return

        scene = next((s for s in job.scenes if s.scene_number == scene_number), None)
        before = len(scene.extra_reference_asset_ids) if scene is not None else 0

        try:
            added, problems = self._scene_reference_service.add_uploaded_references(
                job, scene_number, file_paths
            )
        except (
            Exception
        ) as error:  # noqa: BLE001 - a slot must never swallow a failure silently
            problems = [str(error) or type(error).__name__]
            added = 0

        if added:
            self._job_store.add(job)
            new = (
                (len(scene.extra_reference_asset_ids) - before)
                if scene is not None
                else added
            )
            notify_success(
                f"Scene {scene_number}: added {new} picture(s)."
                if new
                else f"Scene {scene_number} already has that picture."
            )

        if problems:
            self._record_error(
                job,
                f"Could not use {len(problems)} of {len(file_paths)} picture(s) for "
                f"scene {scene_number}: " + "; ".join(problems),
                on_retry=lambda: self._handle_upload_scene_reference(scene_number),
            )

            return

        self._on_change()

    def _handle_remove_uploaded_reference(
        self, scene_number: int, asset_id: str
    ) -> None:
        job = self._current_job()

        if job is None:
            return

        self._scene_reference_service.remove_uploaded_reference(
            job, scene_number, asset_id
        )
        self._job_store.add(job)
        self._on_change()

    def _handle_clear_scene_reference(self, scene_number: int) -> None:
        job = self._current_job()

        if job is None:
            return

        self._scene_reference_service.clear_override(job, scene_number)
        self._job_store.add(job)
        self._on_change()

    @staticmethod
    def _auth_required_attempt(
        job: VideoJob, scene_number: int
    ) -> GoogleFlowGenerationAttempt | MuseGenerationAttempt | None:
        """
        The scene's stuck AUTH_REQUIRED attempt, if any - checked
        across every sub-clip index (a Phase 5 split scene's stuck
        attempt need not be clip_sequence_index=0), not just via
        SceneCompletenessService's own default-index lookup.

        Real-world finding, 2026-09-29: this used to check only
        job.flow_generation_attempts - once Muse existed as a second
        provider, a scene stuck on Muse's own AUTH_REQUIRED never got
        a "Retry after login" button at all. Checked across both
        ledgers now, same reasoning as
        SceneCompletenessService._latest_attempt_for_scene.
        """

        flow_attempt = next(
            (
                attempt
                for attempt in job.flow_generation_attempts
                if attempt.request.scene_number == scene_number
                and attempt.state == GoogleFlowGenerationState.AUTH_REQUIRED
            ),
            None,
        )

        if flow_attempt is not None:
            return flow_attempt

        return next(
            (
                attempt
                for attempt in job.muse_generation_attempts
                if attempt.request.scene_number == scene_number
                and attempt.state == MuseGenerationState.AUTH_REQUIRED
            ),
            None,
        )

    @staticmethod
    def _other_stuck_attempt(
        job: VideoJob, scene_number: int
    ) -> GoogleFlowGenerationAttempt | MuseGenerationAttempt | None:
        """
        A scene's stuck non-terminal attempt that ISN'T AUTH_REQUIRED
        (which already has its own "Retry after login" recovery path
        above) - e.g. UI_CHANGED, or a PLANNED attempt that never
        actually started. Checked across every sub-clip index, same
        reasoning as _auth_required_attempt.

        Real-world finding, 2026-09-29: this used to check only
        job.flow_generation_attempts - a scene whose latest attempt
        was a stuck, never-progressed Muse PLANNED attempt (submit()
        raised before ever reaching replace_attempt()) showed a plain
        "Generate" button instead of "Abandon attempt", and clicking
        it was a silent no-op (_drive_to_terminal only resubmits a
        None/orphaned-READY/FAILED/QC_FAILED attempt - a lone PLANNED
        attempt is none of those). Checked across both ledgers now.
        """

        flow_attempt = next(
            (
                attempt
                for attempt in job.flow_generation_attempts
                if attempt.request.scene_number == scene_number
                and not is_terminal_state(attempt.state)
                and attempt.state != GoogleFlowGenerationState.AUTH_REQUIRED
            ),
            None,
        )

        if flow_attempt is not None:
            return flow_attempt

        return next(
            (
                attempt
                for attempt in job.muse_generation_attempts
                if attempt.request.scene_number == scene_number
                and not muse_is_terminal_state(attempt.state)
                and attempt.state != MuseGenerationState.AUTH_REQUIRED
            ),
            None,
        )

    @staticmethod
    def _provider_label(job: VideoJob) -> str:
        return "Muse" if job.video_provider == VideoProvider.MUSE else "Google Flow"

    def _enabled_accounts_of(self, provider_name: str) -> list[str]:
        if self._provider_registry is None:
            return []

        return [
            profile.profile_id
            for profile in self._provider_registry.list_by_category(
                ProviderCategory.EXTERNAL_UI_VIDEO, enabled_only=True
            )
            if profile.provider_name.strip().lower() == provider_name
        ]

    def _pinned_to_other_provider_note(self, job: VideoJob, scene: Scene) -> str | None:
        """A note for a scene whose chosen account causes trouble: it keeps using that account's provider
        whatever the project's provider is (the project setting alone does not move it), or the account it
        names is not registered any more."""

        if scene.preferred_profile_id is None or self._provider_registry is None:
            return None

        try:
            profile = self._provider_registry.get(scene.preferred_profile_id)
        except KeyError:
            return (
                f"This scene is set to the account '{scene.preferred_profile_id}', which is not "
                "registered any more (it was deleted or renamed), so it cannot be generated. Choose "
                "Auto in the list, or another account."
            )

        pinned_is_muse = profile.provider_name.strip().lower() == "muse"

        if pinned_is_muse == (job.video_provider == VideoProvider.MUSE):
            return None

        return (
            f"This scene is set to the {profile.provider_name} account "
            f"'{profile.display_name}', so it uses {profile.provider_name} although the project "
            f"uses {self._provider_label(job)}. Choose Auto in the list to follow the project."
        )

    def _populate_account_combo(
        self, combo: QComboBox, *, selected_profile_id: str | None
    ) -> None:
        """
        Fill an account-picker combo with "Auto" plus every ENABLED
        EXTERNAL_UI_VIDEO account across both providers (Google Flow
        and Muse) - enabled_only, not usable_only, so a temporarily
        unhealthy/cooldown account still appears and is selectable,
        surfacing a clear error at Generate time (SceneGenerationDispatchService
        -> the account router's own preferred_profile_id validation)
        rather than silently disappearing from the list.

        Each item's data is the real profile_id (or None for "Auto") -
        read back via currentData()/itemData(), never the display
        text, so renaming a provider's own display_name can never
        silently change which account gets selected.
        """

        combo.clear()
        combo.addItem("Auto", None)

        if self._provider_registry is None:
            return

        for profile in self._provider_registry.list_by_category(
            ProviderCategory.EXTERNAL_UI_VIDEO, enabled_only=True
        ):
            combo.addItem(
                f"{profile.provider_name} — {profile.display_name}",
                profile.profile_id,
            )

        if selected_profile_id is not None:
            index = combo.findData(selected_profile_id)

            if index < 0:
                # The scene is pinned to an account the list no longer has (deleted, or switched off). It
                # used to show "Auto" while the scene still held the pin, so Generate failed with "preferred
                # account ... is not registered" and nothing on screen said why (live, 2026-12-08). The pin is
                # shown as it is; choosing "Auto" clears it.
                combo.addItem(
                    f"{selected_profile_id} - not available (removed or switched off)",
                    selected_profile_id,
                )
                index = combo.count() - 1

            combo.setCurrentIndex(index)

    def _add_graphic_treatment_row(
        self, row_layout: QVBoxLayout, job: VideoJob, scene: Scene
    ) -> None:
        """For a scene the plan draws as a graphic (an infographic, a text overlay):
        say so, and offer to show it as live footage instead.

        Live, 2026-10-07 (Remedy scene 13): the plan asked for an infographic and
        Muse made a flat cartoon card with a sentence the narration never said,
        between photographic kitchen scenes. Off by default - nothing changes unless
        the operator chooses it."""

        entry = (
            job.visual_continuity_bible.entry_for_scene(scene.scene_number)
            if job.visual_continuity_bible is not None
            else None
        )
        shot = (
            job.cinematic_shot_plan.shot_for_scene(scene.scene_number)
            if job.cinematic_shot_plan is not None
            else None
        )

        if not (
            scene.treat_as_live_footage or is_graphic_scene(entry=entry, shot=shot)
        ):
            return

        row_layout.addWidget(
            small_muted(
                "Shown as live footage in the project's main setting."
                if scene.treat_as_live_footage
                else "Graphic scene - the plan draws this as an infographic or text "
                "overlay, so its on-screen text is limited to the narration's own words."
            )
        )

        switch = QCheckBox("Show as live footage instead of a graphic")
        switch.setChecked(scene.treat_as_live_footage)
        switch.setEnabled(job.id not in self._generating_job_ids)
        switch.toggled.connect(
            lambda checked, number=scene.scene_number: self._handle_toggle_live_footage(
                number, checked
            )
        )
        row_layout.addWidget(switch)

    def _handle_toggle_live_footage(self, scene_number: int, checked: bool) -> None:
        job = self._current_job()

        if job is None:
            return

        scene = next((s for s in job.scenes if s.scene_number == scene_number), None)

        if scene is None or scene.treat_as_live_footage == checked:
            return

        scene.treat_as_live_footage = checked

        if (
            self._recompile_prompts is not None
            and job.cinematic_prompt_package is not None
        ):
            try:
                self._recompile_prompts(job)
            except (RuntimeError, ValueError) as error:
                self._record_error(
                    job, f"The prompts could not be rebuilt for this change: {error}"
                )

                return

        self._job_store.add(job)
        self._on_change()

    @staticmethod
    def _clip_length_text(job: VideoJob, scene: Scene) -> str:
        """How long this scene's clip is: the real length once a clip exists
        ("clip 7s", or "clips 7s + 7s = 14s" for a split scene), otherwise the
        length it is planned to be generated at, so the row says how long the
        picture will run before a credit is spent. The narration length is added
        once it is known - it is what the clip has to cover."""

        narration = scene.real_narration_duration_seconds
        narration_text = f"  \u00b7  narration {narration:.1f}s" if narration else ""
        clips = sorted(
            (c for c in job.video_clips if c.scene_number == scene.scene_number),
            key=lambda c: c.clip_sequence_index,
        )

        if clips:
            lengths = [clip.duration_seconds for clip in clips]

            if len(lengths) == 1:
                return f"clip {lengths[0]:g}s{narration_text}"

            return (
                f"clips {' + '.join(f'{n:g}s' for n in lengths)} = "
                f"{sum(lengths):g}s{narration_text}"
            )

        provider = resolve_scene_video_provider(job, scene)
        rules = rules_for(provider)
        sized = clip_sizing_seconds(job, scene, rules.plan_clips)
        seconds = (
            sized if sized is not None else float(scene.estimated_duration_seconds)
        )

        if rules.needs_split(seconds):
            parts = [
                muse_target_seconds(part) if provider == VideoProvider.MUSE else part
                for part in rules.plan_clips(seconds)
            ]
            planned = " + ".join(f"{part:.0f}s" for part in parts)

            return f"planned {planned}{narration_text}"

        return f"planned {rules.single_clip_seconds(seconds):.0f}s{narration_text}"

    @staticmethod
    def _short_clip_lengths(job: VideoJob, scene: Scene) -> tuple[float, float] | None:
        """(clip seconds, voice seconds) when this scene's clip(s) no longer cover its voice."""

        narration = scene.real_narration_duration_seconds

        if scene.silent or narration is None:
            return None

        lengths = [
            clip.duration_seconds
            for clip in job.video_clips
            if clip.scene_number == scene.scene_number
        ]

        total = sum(lengths, 0.0)

        if not lengths or total >= narration - 0.5:
            return None

        return total, narration

    @staticmethod
    def _too_short_text(job: VideoJob, scene: Scene) -> str | None:
        """A clip made before the voice was (re)generated keeps its old length. Say so when
        it no longer covers the voice, so it is clear which clips to regenerate."""

        found = ClipWorkspaceView._short_clip_lengths(job, scene)

        if found is None:
            return None

        clip_seconds, narration = found

        return (
            f"The clip ({clip_seconds}s) is shorter than the voice ({narration:.1f}s) - "
            "press Regenerate to make it fit. Until then the last picture is held."
        )

    @staticmethod
    def _planned_split_text(job: VideoJob, scene: Scene) -> str | None:
        """For a scene that has not started: say up front that it will be several
        clips. The Prompts tab already shows one prompt per part, while this row has
        one Generate button - which makes every part, in order, so without this line
        it looked as if the second prompt had no clip."""

        provider = resolve_scene_video_provider(job, scene)
        rules = rules_for(provider)
        sized = clip_sizing_seconds(job, scene, rules.plan_clips)
        seconds = (
            sized if sized is not None else float(scene.estimated_duration_seconds)
        )

        if not rules.needs_split(seconds):
            return None

        parts = [
            muse_target_seconds(part) if provider == VideoProvider.MUSE else part
            for part in rules.plan_clips(seconds)
        ]

        return (
            f"Will be generated as {len(parts)} clips "
            f"({' + '.join(f'{part:.0f}s' for part in parts)}) - one Generate makes "
            "all of them, in order."
        )

    def _handle_generate_scene_video(self, scene_number: int) -> None:
        job = self._current_job()

        if job is None:
            return

        # "Regenerate" on a scene that already has its clip(s): the generation step treats a finished
        # scene as done and returns at once, so the old clip(s) are cleared first - the same as pressing
        # Remove and then Generate. (A split scene is regenerated as a whole, every part.)
        if any(clip.scene_number == scene_number for clip in job.video_clips):
            self._bulk_ingestion_service.remove_scene_clip(
                job=job, scene_number=scene_number
            )
            self._job_store.add(job)

        self._execute_scene_generation(job, scene_number=scene_number)

    def _handle_retry_scene_after_auth(self, scene_number: int) -> None:
        job = self._current_job()

        if job is None:
            return

        self._execute_scene_generation(
            job, scene_number=scene_number, retry_after_auth=True
        )

    def _handle_abandon_stuck_attempt(
        self, scene_number: int, *, force: bool = False
    ) -> None:
        job = self._current_job()

        if job is None:
            return

        service = self._scene_video_generation_service

        if service is None:
            return

        try:
            service.abandon_stuck_attempt(job, scene_number, force=force)
        except (
            GoogleFlowAttemptCreditSensitiveError,
            MuseAttemptCreditSensitiveError,
        ) as error:
            confirmation = QMessageBox.question(
                self,
                "Abandon stuck generation attempt",
                f"{error}\n\nAbandon anyway?",
            )

            if confirmation == QMessageBox.StandardButton.Yes:
                self._handle_abandon_stuck_attempt(scene_number, force=True)

            return
        except ValueError as error:
            QMessageBox.warning(self, "Could not abandon attempt", str(error))

            return

        self._job_store.add(job)
        self._on_change()

    def _handle_scene_preferred_profile_changed(
        self, scene_number: int, profile_id: object
    ) -> None:
        job = self._current_job()

        if job is None:
            return

        scene = next((s for s in job.scenes if s.scene_number == scene_number), None)

        if scene is None:
            return

        # QComboBox.itemData() is typed Any at the Qt binding level -
        # this combo's own items only ever carry None or a str (see
        # _populate_account_combo), so this narrows it back for mypy
        # without changing behavior.
        scene.preferred_profile_id = profile_id if isinstance(profile_id, str) else None

        self._job_store.add(job)
        self._on_change()

    def _handle_refresh_clips_to_voiceover(self) -> None:
        """Only re-read: copy the voiceover's real lengths onto the scenes and redraw, so every row
        shows whether its clip still covers its voice. Nothing is generated - that stays with each
        row's Regenerate and with Generate all."""

        job = self._current_job()

        if job is None or job.id in self._generating_job_ids:
            return

        from src.services.narration_duration_sync_service import (
            sync_real_narration_durations,
        )

        sync_real_narration_durations(job, overwrite=True)
        self._job_store.add(job)
        self._on_change()
        notify_success("Clip lengths refreshed")

    def _handle_generate_all_scene_videos(self) -> None:
        job = self._current_job()

        if job is None:
            return

        forced_profile_id: str | None = None

        if self._generate_all_account_combo is not None:
            data = self._generate_all_account_combo.currentData()
            forced_profile_id = data if isinstance(data, str) else None

        self._execute_scene_generation(
            job, scene_number=None, forced_profile_id=forced_profile_id
        )

    def _execute_scene_generation(
        self,
        job: VideoJob,
        *,
        scene_number: int | None,
        retry_after_auth: bool = False,
        forced_profile_id: str | None = None,
    ) -> None:
        service = self._scene_video_generation_service

        if service is None:
            return

        if job.id in self._generating_job_ids:
            # Already generating for this job - defense in depth, the
            # UI already reflects this via disabled buttons.
            return

        # A sign-in Chrome left open on a provider profile would make the app lose its own window.
        if self._login_window_check is not None:
            windows = self._login_window_check()

            if windows:
                QMessageBox.warning(
                    self,
                    "Close the sign-in window first",
                    login_window_message(windows),
                )

                return

        thread = QThread()
        worker = _SceneVideoGenerationWorker(
            service=service,
            job=job,
            scene_number=scene_number,
            retry_after_auth=retry_after_auth,
            forced_profile_id=forced_profile_id,
            verifier=self._clip_verification_service,
        )
        worker.moveToThread(thread)

        job_id = job.id
        # QThread is a QObject too, so it can carry job_id for
        # thread.finished below (which has no signal argument to carry
        # it as a parameter) - same convention _RenderWorker/
        # RenderWorkspaceView already establish.
        thread.job_id = job_id  # type: ignore[attr-defined]

        # Bound methods, not lambdas: see _SceneVideoGenerationWorker's
        # own docstring for why - a lambda slot has no owning QObject
        # for Qt's AutoConnection to detect, and silently runs
        # cross-thread instead of being queued back to the GUI thread.
        thread.started.connect(worker.run)
        worker.scene_completed.connect(self._handle_scene_generation_progress)
        worker.finished.connect(self._handle_scene_generation_finished)
        worker.failed.connect(self._handle_scene_generation_failed)
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)

        # thread.finished only fires once the underlying OS thread has
        # actually stopped - dropping the (thread, worker) reference
        # any earlier risks garbage-collecting a QThread wrapper while
        # its C++ thread is still shutting down (a real crash, not
        # just a leak), so cleanup is kept separate from and later than
        # the UI-facing "is this job still generating" bookkeeping.
        thread.finished.connect(self._handle_scene_generation_thread_finished)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)

        self._generation_threads[job_id] = (thread, worker)
        self._generating_job_ids.add(job_id)
        self._busy_tokens[job_id] = begin_busy("Working: generating clips...")

        self._rebuild_card(job)

        thread.start()

    def _handle_scene_generation_progress(self, job: VideoJob) -> None:
        """
        Checkpoint one scene's real progress the moment it completes.

        Persisting here - not just once the whole batch finishes or
        fails - is what actually protects an already-completed
        scene's work against a later scene's failure, an unrelated
        crash, or the app closing mid-batch. Deliberately unconditional
        on which job is currently selected: only the UI refresh below
        depends on that, persistence must not.
        """

        self._job_store.add(job)

        if job.id == self._job_id:
            self._on_change()

    def _handle_scene_generation_finished(self) -> None:
        worker = self.sender()

        if not isinstance(worker, _SceneVideoGenerationWorker):
            return

        job_id = worker.job_id
        self._generating_job_ids.discard(job_id)
        end_busy(self._busy_tokens.pop(job_id, 0))
        notify_success("Clip generation finished")

        # Unconditional for the same reason as
        # _handle_scene_generation_progress - the worker's job holds
        # this run's real final state regardless of which job the
        # user happens to be looking at right now.
        self._job_store.add(worker.job)

        if job_id == self._job_id:
            self._on_change()

    def _handle_scene_generation_failed(self, message: str) -> None:
        worker = self.sender()

        if not isinstance(worker, _SceneVideoGenerationWorker):
            return

        job_id = worker.job_id
        scene_number = worker.scene_number
        self._generating_job_ids.discard(job_id)
        end_busy(self._busy_tokens.pop(job_id, 0))

        job = worker.job
        job.errors.append(f"Scene video generation failed: {message}")

        # Unconditional: this persists every scene the worker actually
        # completed before the failure, not just when the failed job
        # happens to still be the one on screen - see
        # _handle_scene_generation_progress.
        self._job_store.add(job)

        if job_id == self._job_id:

            def on_retry() -> None:
                self._execute_scene_generation(job, scene_number=scene_number)

            show_recoverable_error(
                self, "Scene generation failed", message, on_retry=on_retry
            )
            self._on_change()

    def _handle_scene_generation_thread_finished(self) -> None:
        """Drop the (thread, worker) bookkeeping entry once the QThread has stopped."""

        thread = self.sender()
        job_id = getattr(thread, "job_id", None)

        if job_id is not None:
            self._generation_threads.pop(job_id, None)

    def _rebuild_card(self, job: VideoJob) -> None:
        if job.id == self._job_id:
            self.refresh(job)

    def _build_clips_card(self, job: VideoJob) -> None:
        frame, layout = card(f"Scenes ({len(job.scenes)})", icon_name="clapper")

        if not job.scenes:
            layout.addWidget(small_muted("No scenes planned yet - see Content Studio."))
            self._layout.addWidget(frame)

            return

        valid_scene_numbers = {scene.scene_number for scene in job.scenes}
        self._selected_scene_numbers &= valid_scene_numbers

        layout.addWidget(
            small_muted(
                "Check scenes below, then bulk-assign stock footage to all of "
                "them at once - the top-ranked search result is auto-selected "
                "per scene, the same as picking the first result manually."
            )
        )

        bulk_assign_button = button(
            f"Assign stock footage to {len(self._selected_scene_numbers)} "
            "selected scene(s)",
            variant="primary",
            icon_name="clapper",
        )
        bulk_assign_button.setEnabled(bool(self._selected_scene_numbers))
        bulk_assign_button.clicked.connect(self._handle_bulk_assign_stock)
        layout.addWidget(bulk_assign_button, alignment=_LEFT)

        clips_by_scene = {clip.scene_number: clip for clip in job.video_clips}
        self._add_source_planning_controls(layout, job, clips_by_scene)
        scene_rows: list[QWidget] = []

        for scene in job.scenes:
            row = QFrame()
            row.setProperty("sceneRow", True)

            row_layout = QVBoxLayout(row)
            row_layout.setContentsMargins(12, 8, 12, 8)
            row_layout.setSpacing(4)

            select_checkbox = QCheckBox(
                f"#{scene.scene_number} {scene.title} "
                f"({scene.estimated_duration_seconds}s planned)"
            )
            select_checkbox.setChecked(
                scene.scene_number in self._selected_scene_numbers
            )
            select_checkbox.toggled.connect(
                lambda checked, number=scene.scene_number: (
                    self._handle_toggle_scene_selection(number, checked)
                )
            )
            row_layout.addWidget(select_checkbox)
            row_layout.addWidget(small_muted(scene.narration))

            clip = clips_by_scene.get(scene.scene_number)

            if clip is not None:
                row_layout.addLayout(self._clip_summary(clip))
            else:
                row_layout.addWidget(
                    small_muted("No resolved clip yet - see Render Workspace.")
                )

            self._add_scene_source_line(row_layout, job, scene.scene_number, clip)
            self._add_short_clip_fix_line(row_layout, job, scene, clip)
            scene_rows.append(row)

        layout.addWidget(
            ExpandableList(scene_rows, visible_count=_SCENE_ROWS_VISIBLE, noun="scenes")
        )

        self._layout.addWidget(frame)

    @staticmethod
    def _clip_summary(clip: VideoClip) -> QVBoxLayout:
        summary_layout = QVBoxLayout()
        summary_layout.setContentsMargins(0, 4, 0, 0)
        summary_layout.setSpacing(2)

        summary_layout.addWidget(
            badge(f"{clip.source_type.value} · {clip.status.value}")
        )
        summary_layout.addWidget(
            small_muted(
                f"{clip.duration_seconds:g}s"
                f" · {clip.local_file or clip.source_url or 'no file yet'}"
            )
        )

        return summary_layout

    def _build_bulk_generation_card(self, job: VideoJob) -> None:
        frame, layout = card("Bulk external generation", icon_name="clapper")

        layout.addWidget(
            small_muted(
                "Export every scene's prompt, generate the clips yourself in "
                "whatever AI video tool you use, then drop the downloaded "
                "files back in here in one batch. Nothing in this app talks "
                "to that tool directly - you drive the generation, this app "
                "only tracks which file goes with which scene."
            )
        )

        if not job.scenes:
            layout.addWidget(small_muted("No scenes planned yet - see Content Studio."))
            self._layout.addWidget(frame)

            return

        export_button = button(
            "Export prompts...", variant="primary", icon_name="script"
        )
        export_button.clicked.connect(self._handle_export_prompts)
        layout.addWidget(export_button, alignment=_LEFT)

        ingest_button = button(
            "Ingest clips from folder...", variant="primary", icon_name="upload"
        )
        ingest_button.clicked.connect(self._handle_ingest_clips)
        layout.addWidget(ingest_button, alignment=_LEFT)

        self._layout.addWidget(frame)

    def _handle_export_prompts(self) -> None:
        job = self._current_job()

        if job is None:
            return

        destination_path, _selected_filter = QFileDialog.getSaveFileName(
            self,
            "Export scene prompts",
            "scene_prompts.txt",
            "Text files (*.txt)",
        )

        if not destination_path:
            return

        try:
            self._prompt_export_service.write_file(
                job.scenes,
                Path(destination_path),
                cinematic_prompt_package=job.cinematic_prompt_package,
                edited_prompts={
                    edit.scene_number: edit.text
                    for edit in job.prompt_edits
                    if edit.clip_sequence_index == 0
                },
            )
        except OSError as error:
            self._record_error(
                job,
                f"Could not export scene prompts: {error}",
                on_retry=self._handle_export_prompts,
            )

            return

        QMessageBox.information(
            self,
            "Prompts exported",
            f"Exported {len(job.scenes)} scene prompt(s) to:\n{destination_path}",
        )

    def _handle_ingest_clips(self) -> None:
        job = self._current_job()

        if job is None:
            return

        source_directory = QFileDialog.getExistingDirectory(
            self, "Select folder with downloaded clips"
        )

        if not source_directory:
            return

        try:
            result = self._bulk_ingestion_service.ingest(
                job=job, source_directory=Path(source_directory)
            )
        except ValueError as error:
            self._record_error(
                job,
                f"Bulk clip ingestion failed: {error}",
                on_retry=self._handle_ingest_clips,
            )

            return

        summary_lines = [
            f"Assigned: {result.assigned_count}",
            f"Not assigned: {result.failed_count}",
        ]

        if result.scenes_still_missing_a_file:
            missing = ", ".join(str(n) for n in result.scenes_still_missing_a_file)
            summary_lines.append(f"Scenes still missing a file: {missing}")

        problem_entries = [
            f"- {entry.file_name}: {entry.detail}"
            for entry in result.entries
            if entry.status != BulkClipIngestionEntryStatus.ASSIGNED
        ]

        if problem_entries:
            summary_lines.append("")
            summary_lines.append("Issues:")
            summary_lines.extend(problem_entries)

        QMessageBox.information(
            self, "Bulk ingestion complete", "\n".join(summary_lines)
        )
        self._on_change()

    def _handle_upload_scene_clip(self, scene_number: int) -> None:
        job = self._current_job()

        if job is None:
            return

        file_path, _selected_filter = QFileDialog.getOpenFileName(
            self,
            f"Upload clip for scene {scene_number}",
            "",
            "Video files (*.mp4 *.mov *.mkv *.webm *.avi *.m4v)",
        )

        if not file_path:
            return

        entry = self._bulk_ingestion_service.ingest_one(
            job=job, scene_number=scene_number, file_path=Path(file_path)
        )

        if entry.status != BulkClipIngestionEntryStatus.ASSIGNED:
            self._record_error(
                job,
                f"Could not attach clip to scene {scene_number}: {entry.detail}",
                on_retry=lambda: self._handle_upload_scene_clip(scene_number),
            )

            return

        self._on_change()

    def _handle_upload_scene_part(
        self, scene_number: int, part_index: int, part_count: int
    ) -> None:
        job = self._current_job()

        if job is None:
            return

        file_path, _selected_filter = QFileDialog.getOpenFileName(
            self,
            f"Upload part {part_index + 1} of {part_count} for scene {scene_number}",
            "",
            "Video files (*.mp4 *.mov *.mkv *.webm *.avi *.m4v)",
        )

        if not file_path:
            return

        entry = self._bulk_ingestion_service.ingest_part(
            job=job,
            scene_number=scene_number,
            part_index=part_index,
            part_count=part_count,
            file_path=Path(file_path),
        )

        if entry.status != BulkClipIngestionEntryStatus.ASSIGNED:
            self._record_error(
                job,
                f"Could not attach the clip to scene {scene_number}: {entry.detail}",
                on_retry=lambda: self._handle_upload_scene_part(
                    scene_number, part_index, part_count
                ),
            )

            return

        notify_success(entry.detail)
        self._on_change()

    def _handle_use_generated_parts(self, scene_number: int) -> None:
        job = self._current_job()

        if job is None:
            return

        service = self._scene_video_generation_service

        if service is not None and service.attach_generated_parts(job, scene_number):
            notify_success(
                f"Scene {scene_number}: the clips already generated are attached."
            )

        self._on_change()

    def _handle_remove_scene_clip(self, scene_number: int) -> None:
        job = self._current_job()

        if job is None:
            return

        self._bulk_ingestion_service.remove_scene_clip(
            job=job, scene_number=scene_number
        )
        self._on_change()

    def _handle_toggle_scene_selection(self, scene_number: int, checked: bool) -> None:
        if checked:
            self._selected_scene_numbers.add(scene_number)
        else:
            self._selected_scene_numbers.discard(scene_number)

        job = self._current_job()

        if job is not None:
            self.refresh(job)

    def _handle_bulk_assign_stock(self) -> None:
        job = self._current_job()

        if job is None or not self._selected_scene_numbers:
            return

        self._assign_stock(job, sorted(self._selected_scene_numbers))

    def _assign_stock(self, job: VideoJob, scene_numbers: list[int]) -> None:
        self._apply_planned_queries(job, scene_numbers)

        try:
            result = self._bulk_stock_assignment_service.assign(
                job=job, scene_numbers=scene_numbers
            )
        except ValueError as error:
            self._record_error(
                job,
                f"Bulk stock assignment failed: {error}",
                on_retry=lambda: self._assign_stock(job, scene_numbers),
            )

            return

        summary_lines = [
            f"Assigned: {result.assigned_count}",
            f"Not assigned: {result.failed_count}",
        ]

        problem_entries = [
            f"- Scene {entry.scene_number}: {entry.detail}"
            for entry in result.entries
            if entry.status != BulkStockAssignmentEntryStatus.ASSIGNED
        ]

        if problem_entries:
            summary_lines.append("")
            summary_lines.append("Issues:")
            summary_lines.extend(problem_entries)

        review_entries = [
            f"- Scene {entry.scene_number}: {entry.review_note}"
            for entry in result.review_entries
        ]

        if review_entries:
            summary_lines.append("")
            summary_lines.append(
                "Assigned, but worth a look (use Choose stock... on the scene to pick another):"
            )
            summary_lines.extend(review_entries)

        QMessageBox.information(
            self, "Bulk stock assignment complete", "\n".join(summary_lines)
        )

        self._selected_scene_numbers -= set(scene_numbers)
        self._on_change()

    # ------------------------------------------------------------------------- source planner

    def _current_suggestion(
        self, job: VideoJob, scene_number: int
    ) -> SceneSourceSuggestion | None:
        return job.source_plan.current_for(
            scene_number, scene_source_hash(job, scene_number)
        )

    def _stock_suggested_scene_numbers(
        self, job: VideoJob, clips_by_scene: Mapping[int, object]
    ) -> list[int]:
        """Scenes advised as stock that have no clip yet (a scene that already has one is never offered for
        replacement here)."""

        found: list[int] = []

        for scene in job.scenes:
            suggestion = self._current_suggestion(job, scene.scene_number)

            if (
                suggestion is not None
                and suggestion.source == SuggestedSource.STOCK
                and scene.scene_number not in clips_by_scene
            ):
                found.append(scene.scene_number)

        return found

    def _add_source_planning_controls(
        self, layout: QVBoxLayout, job: VideoJob, clips_by_scene: Mapping[int, object]
    ) -> None:
        planning = job.id in self._planning_job_ids
        suggest_all = button(
            "Suggesting sources..." if planning else "Suggest sources for all scenes",
            icon_name="clapper",
        )
        suggest_all.setEnabled(
            not planning and self._source_planning_service_factory is not None
        )
        suggest_all.clicked.connect(
            lambda checked=False: self._handle_suggest_sources(None)
        )

        stock_scenes = self._stock_suggested_scene_numbers(job, clips_by_scene)
        select_stock = button(
            f"Select the {len(stock_scenes)} scene(s) suggested as stock"
        )
        select_stock.setEnabled(bool(stock_scenes) and not planning)
        select_stock.clicked.connect(
            lambda checked=False: self._handle_select_stock_suggested()
        )
        selected = sorted(self._selected_scene_numbers)
        suggest_selected = button(
            f"Suggest sources for {len(selected)} selected scene(s)",
            icon_name="clapper",
        )
        suggest_selected.setEnabled(
            bool(selected)
            and not planning
            and self._source_planning_service_factory is not None
        )
        suggest_selected.clicked.connect(
            lambda checked=False: self._handle_suggest_sources(
                sorted(self._selected_scene_numbers)
            )
        )
        layout.addLayout(row(suggest_all, suggest_selected, select_stock))

        counts = {source: 0 for source in SuggestedSource}

        for scene in job.scenes:
            suggestion = self._current_suggestion(job, scene.scene_number)

            if suggestion is not None:
                counts[suggestion.source] += 1

        if any(counts.values()):
            layout.addWidget(
                small_muted(
                    f"Suggested: {counts[SuggestedSource.STOCK]} can use stock, "
                    f"{counts[SuggestedSource.AI]} need an AI clip, "
                    f"{counts[SuggestedSource.EITHER]} could be either. "
                    "Advice only - nothing is assigned until you choose."
                )
            )

        if self._source_planning_service_factory is None:
            layout.addWidget(
                small_muted("Source suggestions are not available in this install.")
            )

        notice = self._planning_notices.get(job.id)

        if notice is not None:
            layout.addWidget(status_label(notice[0], role=notice[1]))

    def _add_scene_source_line(
        self, row_layout: QVBoxLayout, job: VideoJob, scene_number: int, clip: object
    ) -> None:
        planning = job.id in self._planning_job_ids
        suggestion = self._current_suggestion(job, scene_number)
        stale = suggestion is None and job.source_plan.suggestion_for(scene_number)
        buttons: list[QWidget] = []

        if suggestion is None:
            text = (
                "Source suggestion is out of date - this scene changed."
                if stale
                else "No source suggestion yet."
            )
            role = "warning" if stale else "muted"
        else:
            text, role = self._source_line_text(suggestion)

        label = status_label(text, role=role) if role != "muted" else small_muted(text)
        label.setWordWrap(True)

        suggest_button = button(
            (
                "Suggest again"
                if job.source_plan.suggestion_for(scene_number)
                else "Suggest source"
            ),
            variant="ghost",
        )
        suggest_button.setEnabled(
            not planning and self._source_planning_service_factory is not None
        )
        suggest_button.clicked.connect(
            lambda checked=False, number=scene_number: self._handle_suggest_sources(
                [number]
            )
        )
        buttons.append(suggest_button)

        choose_stock = button("Choose stock...", variant="ghost")
        choose_stock.setEnabled(not planning)
        choose_stock.clicked.connect(
            lambda checked=False, number=scene_number: self._handle_choose_stock(number)
        )
        buttons.append(choose_stock)

        if (
            suggestion is not None
            and suggestion.source != SuggestedSource.AI
            and clip is None
        ):
            use_stock = button("Use stock", variant="ghost")
            use_stock.setEnabled(not planning)
            use_stock.clicked.connect(
                lambda checked=False, number=scene_number: self._assign_stock(
                    job, [number]
                )
            )
            buttons.append(use_stock)

        row_layout.addWidget(label)
        row_layout.addLayout(row(*buttons))

    @staticmethod
    def _source_line_text(suggestion: SceneSourceSuggestion) -> tuple[str, str]:
        if suggestion.source == SuggestedSource.AI:
            return (
                f"Suggested: AI clip. {suggestion.reason}",
                "warning" if suggestion.style_mismatch else "muted",
            )

        word = "stock" if suggestion.source == SuggestedSource.STOCK else "stock or AI"

        if suggestion.checked and suggestion.stock_match_count is not None:
            found = (
                f"{suggestion.stock_match_count} matches for '{suggestion.best_query}'"
            )
        elif suggestion.best_query:
            found = f"search '{suggestion.best_query}' - availability not checked"
        else:
            found = "availability not checked"

        return f"Suggested: {word} - {found}. {suggestion.reason}", "success"

    def _apply_planned_queries(self, job: VideoJob, scene_numbers: list[int]) -> None:
        """Search stock with the planner's short phrase instead of the long visual prompt. Never overwrites a
        search text the operator typed themselves (anything other than empty or the scene's own visual prompt).
        """

        for scene in job.scenes:
            if scene.scene_number not in scene_numbers:
                continue

            suggestion = self._current_suggestion(job, scene.scene_number)

            if (
                suggestion is None
                or suggestion.source == SuggestedSource.AI
                or not suggestion.best_query
            ):
                continue

            if not scene.stock_query or scene.stock_query == scene.visual_prompt:
                scene.stock_query = suggestion.best_query

        self._job_store.add(job)

    def _add_short_clip_fix_line(
        self, row_layout: QVBoxLayout, job: VideoJob, scene: Scene, clip: object
    ) -> None:
        """A stock/uploaded clip shorter than its scene's voice: say so and offer the two fixes. The app never
        stretches a clip by itself; the choice is the operator's and is made on a copy at render.
        """

        if not isinstance(clip, VideoClip) or clip.source_type not in _FIXABLE_SOURCES:
            return

        needed = needed_clip_seconds(job, scene)

        if needed is None:
            return

        options = fix_options(float(clip.duration_seconds), needed)
        chosen = job.clip_length_fixes.get(scene.scene_number)

        voice = scene.real_narration_duration_seconds or 0.0
        flagged = float(clip.duration_seconds) < voice - SHORT_TOLERANCE_SECONDS

        # The same rule the render's own length check uses: a clip is short only when it is clearly shorter
        # than the voice. A fix already chosen stays visible so it can be removed.
        if not flagged and chosen is None:
            return

        buttons: list[QWidget] = []

        if chosen is not None:
            what = (
                f"slow down to {options.slow_speed_percent}% speed"
                if chosen == ClipLengthFix.SLOW
                else f"hold the last frame for {options.hold_seconds:.1f}s"
            )
            text = f"Fix chosen for this short clip: {what}. Applied when the video is made."
            role = "success"
            remove = button("Remove fix", variant="ghost")
            remove.clicked.connect(
                lambda checked=False, n=scene.scene_number: self._set_clip_fix(n, None)
            )
            buttons.append(remove)
        else:
            text = (
                f"This clip is {options.clip_seconds:.1f}s and the scene needs "
                f"{options.needed_seconds:.1f}s."
            )
            role = "warning"

            if options.slow_possible:
                slow = button(
                    f"Slow down to {options.slow_speed_percent}%", variant="ghost"
                )
                slow.clicked.connect(
                    lambda checked=False, n=scene.scene_number: self._set_clip_fix(
                        n, ClipLengthFix.SLOW
                    )
                )
                buttons.append(slow)

            if options.hold_possible:
                hold = button(
                    f"Hold last frame {options.hold_seconds:.1f}s", variant="ghost"
                )
                hold.clicked.connect(
                    lambda checked=False, n=scene.scene_number: self._set_clip_fix(
                        n, ClipLengthFix.HOLD
                    )
                )
                buttons.append(hold)

            if not options.any_possible:
                text += (
                    " It is too short to fix naturally (more than 15% slower or a "
                    "hold over 2 s) - choose a longer clip."
                )

        row_layout.addWidget(status_label(text, role=role))

        if buttons:
            row_layout.addLayout(row(*buttons))

    def _set_clip_fix(self, scene_number: int, fix: ClipLengthFix | None) -> None:
        job = self._current_job()

        if job is None:
            return

        if fix is None:
            job.clip_length_fixes.pop(scene_number, None)
        else:
            job.clip_length_fixes[scene_number] = fix

        # The scene's picture will come out differently, so anything built from it is out of date.
        self._bulk_stock_assignment_service.invalidation_service.on_scene_replaced(
            job, scene_number=scene_number
        )
        self._job_store.add(job)
        self._on_change()

    def _open_stock_dialog(
        self,
        scene: Scene,
        candidates: list[AssetCandidate],
        needed_seconds: float | None,
    ) -> int | None:
        """Show the picker; the position of the clip the operator chose, or None when they cancelled."""

        dialog = StockCandidatesDialog(
            self,
            scene_label=f"scene {scene.scene_number} - {scene.title}",
            candidates=candidates,
            needed_seconds=needed_seconds,
        )
        picked: list[int] = []
        dialog.chosen.connect(picked.append)
        dialog.exec()

        return picked[0] if picked else None

    def _handle_choose_stock(self, scene_number: int) -> None:
        job = self._current_job()

        if job is None:
            return

        scene = next((s for s in job.scenes if s.scene_number == scene_number), None)

        if scene is None:
            return

        self._apply_planned_queries(job, [scene_number])
        found = self._bulk_stock_assignment_service.find_candidates(
            job=job, scene_number=scene_number
        )

        if isinstance(found, str):
            QMessageBox.information(self, "No stock footage to choose from", found)

            return

        needed = needed_clip_seconds(job, scene, estimate_ok=True)
        index = self._open_stock_dialog(scene, found.stock_candidates, needed)

        if index is None:
            return

        entry = self._bulk_stock_assignment_service.assign_choice(
            job=job,
            scene_number=scene_number,
            searched_state=found,
            candidate_index=index,
        )

        if entry.status != BulkStockAssignmentEntryStatus.ASSIGNED:
            QMessageBox.warning(self, "Stock footage not assigned", entry.detail)

        self._job_store.add(job)
        self._on_change()

    def _handle_select_stock_suggested(self) -> None:
        job = self._current_job()

        if job is None:
            return

        clips = {clip.scene_number: clip for clip in job.video_clips}
        self._selected_scene_numbers |= set(
            self._stock_suggested_scene_numbers(job, clips)
        )
        self._on_change()

    def _handle_suggest_sources(self, scene_numbers: list[int] | None) -> None:
        job = self._current_job()

        if (
            job is None
            or job.id in self._planning_job_ids
            or self._source_planning_service_factory is None
        ):
            return

        try:
            service = self._source_planning_service_factory()
        except Exception as error:  # noqa: BLE001 - shown to the operator
            self._planning_notices[job.id] = (
                f"Source suggestions could not start: {error}",
                "error",
            )
            self._on_change()

            return

        thread = QThread()
        worker = _SourcePlanWorker(
            service=service, job=job.model_copy(deep=True), scene_numbers=scene_numbers
        )
        worker.moveToThread(thread)
        thread.job_id = job.id  # type: ignore[attr-defined]

        thread.started.connect(worker.run)
        worker.finished.connect(self._handle_plan_finished)
        worker.failed.connect(self._handle_plan_failed)
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(self._handle_plan_thread_finished)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)

        self._planning_threads[job.id] = (thread, worker)
        self._planning_job_ids.add(job.id)
        self._planning_notices.pop(job.id, None)

        self._rebuild_card(job)

        thread.start()

    def _handle_plan_finished(self, result: object) -> None:
        worker = self.sender()

        if not isinstance(worker, _SourcePlanWorker):
            return

        job_id = worker.job_id
        self._planning_job_ids.discard(job_id)
        job = self._job_store.get(job_id)

        if job is not None and isinstance(result, list):
            job.source_plan.upsert(
                [item for item in result if isinstance(item, SceneSourceSuggestion)]
            )
            self._job_store.add(job)
            stock = sum(1 for s in result if s.source == SuggestedSource.STOCK)
            self._planning_notices[job_id] = (
                f"Suggested sources for {len(result)} scene(s): {stock} can use stock.",
                "success" if result else "warning",
            )

        if job_id == self._job_id:
            self._on_change()

    def _handle_plan_failed(self, message: str) -> None:
        worker = self.sender()

        if not isinstance(worker, _SourcePlanWorker):
            return

        job_id = worker.job_id
        self._planning_job_ids.discard(job_id)
        self._planning_notices[job_id] = (
            f"Source suggestions failed: {message}",
            "error",
        )

        if job_id == self._job_id:
            self._on_change()

    def _handle_plan_thread_finished(self) -> None:
        thread = self.sender()
        job_id = getattr(thread, "job_id", None)

        if job_id is not None:
            self._planning_threads.pop(job_id, None)

    def _current_job(self) -> VideoJob | None:
        if self._job_id is None:
            return None

        return self._job_store.get(self._job_id)

    def _record_error(
        self,
        job: VideoJob,
        message: str,
        *,
        on_retry: Callable[[], None] | None = None,
    ) -> None:
        job.errors.append(message)
        show_recoverable_error(self, "Step failed", message, on_retry=on_retry)
        self._on_change()
