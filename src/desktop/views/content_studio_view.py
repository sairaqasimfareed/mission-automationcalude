from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from uuid import UUID

from PySide6.QtCore import QObject, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from src.desktop.approval_mode_labels import (
    APPROVAL_MODE_PRESETS as _APPROVAL_MODE_PRESETS,
)
from src.desktop.approval_mode_labels import (
    approval_mode_label as _approval_mode_label,
)
from src.desktop.error_log_text import format_error_log
from src.desktop.job_store import JobStore
from src.desktop.notifications import begin_busy, end_busy, notify_success
from src.desktop.recovery_dialog import show_recoverable_error
from src.desktop.scroll_preservation import ScrollKeeper
from src.desktop.views.reference_candidates_dialog import ReferenceCandidatesDialog
from src.desktop.widgets import (
    badge,
    button,
    card,
    muted,
    separator,
    small_muted,
    status_label,
)
from src.models.approval import HumanApprovalAction
from src.models.artifact_lifecycle import ArtifactType
from src.models.cinematic_prompt import CinematicPromptPackage
from src.models.content_decision_record import ContentDecisionRecord, DecisionCategory
from src.models.creative_direction import CreativeDirection
from src.models.dialogue import NARRATOR_NAME
from src.models.enums import Platform, ProductionMode, ScriptOrigin, WorkflowStage
from src.models.hook import HookCandidate, HookEvaluation
from src.models.music_mode import MusicMode
from src.models.production_handoff import ProductionHandoffState
from src.models.project_look import ProjectLook
from src.models.project_pace import ProjectPace
from src.models.reference_mode import ReferenceMode
from src.models.research import ResearchResult, ResearchSource, SourceStatus
from src.models.research_evidence import (
    EvidenceRecord,
    EvidenceSupportType,
    ManualResearchEdit,
    ResearchFact,
)
from src.models.research_plan import ResearchQuestion
from src.models.reviewer_result import ReviewerResult
from src.models.scene_visual import (
    MAX_VISUAL_CHARACTERS,
    SceneVisual,
    SceneVisualPlan,
    narration_key,
)
from src.models.script_intake import ScriptIntakeMode
from src.models.script_selection_edit import (
    SelectionEditOperation,
    SelectionEditRequest,
)
from src.models.script_version import ScriptVersionComparison
from src.models.specification_enums import AspectRatio
from src.models.story_angle import StoryAngle, StoryAngleStyle
from src.models.suggestions import IdentitySuggestion, SuggestionStatus
from src.models.topic_candidate import TopicCandidate
from src.models.video_job import VideoJob
from src.models.video_provider import VideoProvider
from src.models.visual_continuity import (
    CanonicalEntityIdentity,
    CanonicalEntityType,
    VisualContinuityBible,
)
from src.models.voice_directives import VoiceDeliveryMode
from src.models.voice_tuning import VoiceTuning
from src.services.approval_gate_service import ApprovalGateService
from src.services.content_intelligence_pipeline import ContentIntelligencePipeline
from src.services.content_pipeline import ContentPipeline
from src.services.content_studio_journey_service import (
    JOURNEY_STATUS_LABEL,
    JOURNEY_STATUS_ROLE,
    ContentStudioJourneyService,
)
from src.services.enriched_scene_prompt_service import EnrichedScenePromptService
from src.services.fact_check_service import FactCheckService
from src.services.genre_change_service import apply_genre_change
from src.services.genre_profile_registry_service import (
    GenreProfileRegistryService,
)
from src.services.identity_use import bible_in_use, identity_scope
from src.services.project_look_suggestion_service import (
    ProjectLookSuggestionService,
)
from src.services.recurring_identity_service import (
    RecurringIdentityService,
    ReferenceCandidate,
    format_scene_numbers,
    parse_scene_numbers,
)
from src.services.reference_frame_selection_service import (
    ReferenceFrameSelectionService,
)
from src.services.reference_picture_service import (
    clear_picture,
    missing_pictures,
    reference_image_prompt,
    set_scenes_of,
)
from src.services.reference_status import reference_status
from src.services.reviewer_service import ReviewerService
from src.services.scene_hold import HOLD_CHOICES
from src.services.scene_visual_matching_service import (
    MatchResult,
    RowStatus,
    SceneVisualMatchingService,
)
from src.services.scene_visual_writer_service import (
    VisualRange,
    default_range_for,
)
from src.services.show_cues import WARNING_PREFIX as SHOW_WARNING_PREFIX
from src.services.style_line_store import MAX_STYLE_LINE_CHARACTERS, clean_style_line
from src.services.topic_candidate_generation_service import (
    TopicCandidateGenerationService,
)
from src.services.video_provider_rules import rules_for
from src.services.video_shape_service import change_video_shape
from src.services.voice_cast_service import (
    cast_key,
    cast_speakers,
    speaker_profile_id,
    unassigned_speakers,
)
from src.services.voice_profile_registry_service import VoiceProfileRegistryService

_LEFT = Qt.AlignmentFlag.AlignLeft

_GENRE_IDS = [
    profile.genre_id
    for profile in GenreProfileRegistryService.with_default_profiles().list_all()
]

# (stage key, display label) in pipeline order. Each stage gets its
# own dedicated panel - selecting one shows only that stage's content
# at full width instead of every artifact competing for space in one
# long scroll.
_CI_STAGES: list[tuple[str, str]] = [
    ("audience_promise", "Audience promise"),
    ("research_plan", "Research plan"),
    ("research", "Research"),
    ("story_angles", "Story angles"),
    ("narrative_architecture", "Narrative architecture"),
    ("retention_audit", "Retention audit"),
    ("hooks", "Hooks"),
    ("writing_directives", "Directives"),
    ("script", "Script"),
    ("continuity_bible", "Continuity bible"),
    ("editorial_critique", "Editorial critique"),
    ("quality_gate", "Quality gate"),
    ("revision", "Revision"),
    ("packaging_hypothesis", "Packaging hypothesis"),
    ("scene_planning", "Scene planning"),
    ("scene_visuals", "Scene visuals"),
    ("references", "Characters and places"),
    ("production_readiness", "Production readiness"),
]

# Manual/auto content mode, locked plan part D, 2026-09-24: the exact
# stage_keys ContentIntelligencePipeline.run_all() skips entirely for a
# script-intake job (see its own docstring, parts A-C) - these "Run X"
# buttons stay DISABLED (not hidden) whenever Manual Content mode is
# selected, matching the explicit user decision, so the layout stays
# stable and the reason is visible rather than a button vanishing.
_UPSTREAM_CI_STAGE_KEYS = frozenset(
    {
        "audience_promise",
        "research_plan",
        "research",
        "story_angles",
        "narrative_architecture",
        "retention_audit",
        "hooks",
        "writing_directives",
    }
)


# Manual Content mode: the tab row hides the stages a pasted script does not use (everything before the
# script, and the generated-script checks), so the row fits the window. "Show all stages" brings them back.
_MANUAL_HIDDEN_CI_STAGE_KEYS = _UPSTREAM_CI_STAGE_KEYS | frozenset(
    {"editorial_critique", "quality_gate", "revision", "packaging_hypothesis"}
)

# Stages whose panel has its own buttons: no generic Run / Review row under them.
_PANEL_ONLY_STAGES = frozenset({"scene_visuals", "references"})


def _done_text(label: str) -> str:
    """ "visual continuity bible" -> "Visual continuity bible - done"."""

    return f"{label[:1].upper()}{label[1:]} - done"


def _is_manual_content_mode(job: VideoJob) -> bool:
    """
    True when this project's Content mode (see _build_settings_card's
    own "Content mode" dropdown) is Manual - the user intends to
    paste/import a finished script rather than generate one, whether
    or not they have actually done so yet (job.script_intake_result is
    the separate "has it actually happened" signal - see
    ContentIntelligencePipeline.run_all()'s own is_intake_job).
    """

    return job.script_origin == ScriptOrigin.EXTERNAL


# Maps each of the 14 granular CI stages onto the nearest of the 9
# canonical ArtifactType values (Content Studio Redesign, Phase 4) and
# the VideoJob field holding that stage's current artifact - lets one
# generic "Review this stage" action work across every stage rather
# than needing its own reviewer wiring per stage.
_CI_STAGE_REVIEW_TARGET: dict[str, tuple[ArtifactType, str]] = {
    "audience_promise": (ArtifactType.AUDIENCE_STRATEGY, "audience_promise"),
    "research_plan": (ArtifactType.RESEARCH_BRIEF, "research_plan"),
    "research": (ArtifactType.RESEARCH, "research"),
    "story_angles": (ArtifactType.CREATIVE_DIRECTION, "selected_story_angle"),
    "narrative_architecture": (ArtifactType.STORY_ARCHITECTURE, "story_blueprint"),
    "retention_audit": (ArtifactType.STORY_ARCHITECTURE, "retention_audit"),
    "hooks": (ArtifactType.HOOK, "selected_hook"),
    "writing_directives": (ArtifactType.DIRECTIVES, "writing_directives"),
    "script": (ArtifactType.SCRIPT, "generated_script"),
    "continuity_bible": (ArtifactType.STORY_ARCHITECTURE, "continuity_bible"),
    "editorial_critique": (ArtifactType.SCRIPT, "editorial_critique"),
    "quality_gate": (ArtifactType.QUALITY_GATE, "script_quality_report"),
    "revision": (ArtifactType.SCRIPT, "generated_script"),
    "packaging_hypothesis": (ArtifactType.SCRIPT, "packaging_hypothesis"),
    "scene_planning": (ArtifactType.SCRIPT, "scenes"),
    "scene_visuals": (ArtifactType.SCRIPT, "scenes"),
    "production_readiness": (ArtifactType.SCRIPT, "generated_script"),
}

# Content Studio Redesign, Phase 12: the fixed selection-edit action
# buttons every segment editor gets. CUSTOM is deliberately excluded -
# it has its own instruction-input row rather than a bare button.
_SELECTION_EDIT_OPERATIONS: list[tuple[SelectionEditOperation, str]] = [
    (SelectionEditOperation.REWRITE, "Rewrite"),
    (SelectionEditOperation.SHORTEN, "Shorten"),
    (SelectionEditOperation.EXPAND, "Expand"),
    (SelectionEditOperation.MORE_SUSPENSEFUL, "More suspenseful"),
    (SelectionEditOperation.MORE_NATURAL, "More natural"),
    (SelectionEditOperation.IMPROVE_TRANSITION, "Improve transition"),
]


_STAGE_WORDS = {
    "audience_promise": "audience promise",
    "research_plan": "research plan",
    "story_angles": "story angles",
    "narrative_architecture": "story structure",
    "retention_audit": "retention audit",
    "writing_directives": "writing directives",
    "continuity_bible": "continuity bible",
    "editorial_critique": "editorial critique",
    "quality_gate": "quality gate",
    "packaging_hypothesis": "packaging",
    "script_lock": "script lock",
    "scene_planning": "scene planning",
    "scene_visuals": "scene visuals",
    "sound_design": "sound design plan",
    "top10_rank_assignment": "list ranking",
    "visual_continuity": "visual continuity bible",
    "shot_planning": "cinematic shot plan",
    "cinematic_prompt_compilation": "cinematic prompts",
}


def _stage_words(stage: str) -> str:
    return _STAGE_WORDS.get(stage, stage.replace("_", " "))


class _AutomationWorker(QObject):
    """
    Runs Resume/Run automation off the Qt main thread, on its OWN COPY of the job,
    and reports every finished stage so it can be saved straight away.

    Live, 2026-10-06: run_all() used to run on the window's own thread. A manual-
    script project's Resume automation made four paid Claude calls (one took 80s),
    the window froze ("Not responding"), was closed, and every result was lost -
    the job was only saved once the WHOLE run had finished. Mirrors the other
    workers' bound-method signal convention; the snapshot emitted per stage is a
    deep copy taken at a consistent moment, so the GUI never reads a job this
    thread is still mutating.
    """

    stage_completed = Signal(object, str)
    finished = Signal()
    failed = Signal(str)

    def __init__(self, *, pipeline: ContentIntelligencePipeline, job: VideoJob) -> None:
        super().__init__()

        self._pipeline = pipeline
        self.job = job
        self.job_id = job.id

    def run(self) -> None:
        try:
            self._pipeline.run_all(self.job, on_stage_complete=self._emit_stage)
        except Exception as error:  # noqa: BLE001 - reported to the UI thread
            self.failed.emit(f"{type(error).__name__}: {error}")

            return

        self.finished.emit()

    def _emit_stage(self, job: VideoJob, stage: str) -> None:
        self.stage_completed.emit(job.model_copy(deep=True), stage)


class _StageWorker(QObject):
    """
    Runs ONE pipeline stage (a Claude call that can take a minute or two - the
    visual continuity bible took 117s on a 32-scene script) off the Qt main
    thread, on its own copy of the job. Before this, every stage button blocked the
    window until Claude replied: it showed "Not responding" and invited a forced
    close that discarded a paid result (live, 2026-10-06).
    """

    finished = Signal()
    failed = Signal(str)

    def __init__(
        self,
        *,
        runner: Callable[[VideoJob], object],
        job: VideoJob,
        failure: str,
        retry: Callable[[], None] | None,
    ) -> None:
        super().__init__()

        self._runner = runner
        self.job = job
        self.job_id = job.id
        self.failure = failure
        self.retry = retry

    def run(self) -> None:
        try:
            self._runner(self.job)
        except (RuntimeError, ValueError) as error:
            self.failed.emit(str(error))

            return
        except Exception as error:  # noqa: BLE001 - reported to the UI thread
            self.failed.emit(f"{type(error).__name__}: {error}")

            return

        self.finished.emit()


class ContentStudioView(QWidget):
    """
    Content Studio: research, script, originality review, scene
    planning.

    Each step runs as a separate, explicitly triggered action rather
    than one atomic call, so current stage and progress stay genuinely
    observable instead of hidden inside ContentPipeline.run(). Each
    step delegates to the same ContentPipeline sub-components
    ContentPipeline.run() itself sequences, so no business logic is
    duplicated here - only the UI-facing sequencing.
    """

    def __init__(
        self,
        *,
        job_store: JobStore,
        content_pipeline: ContentPipeline,
        content_intelligence_pipeline: ContentIntelligencePipeline,
        reviewer_service: ReviewerService,
        topic_candidate_generation_service: TopicCandidateGenerationService,
        fact_check_service: FactCheckService,
        on_change: Callable[[], None],
        enriched_scene_prompt_service: EnrichedScenePromptService | None = None,
        run_stages_in_background: bool = False,
        recurring_identity_service: RecurringIdentityService | None = None,
    ) -> None:
        super().__init__()

        # Characters and places the operator names by hand (see
        # RecurringIdentityService).
        self._recurring_identity_service = (
            recurring_identity_service
            or RecurringIdentityService(
                selection_service=ReferenceFrameSelectionService()
            )
        )
        # The add/edit form's text lives here (not only in its widgets) because every
        # refresh rebuilds the card and would otherwise wipe what was typed.
        self._recurring_form: dict[str, str] = {
            "name": "",
            "kind": "person",
            "description": "",
            "scenes": "",
            "outfit": "",
            "voice": "",
        }
        self._editing_identity_name: str | None = None
        # The suggestion the form was filled from, so saving marks it accepted.
        self._form_suggestion_id: UUID | None = None
        self._candidate_dialog: ReferenceCandidatesDialog | None = None
        self._look_suggestion_service = ProjectLookSuggestionService()

        # True in the real app: a stage button runs its Claude call on a worker
        # thread and the window stays usable. False runs it inline - how the
        # many existing tests drive these handlers synchronously.
        self._run_stages_in_background = run_stages_in_background
        self._stage_threads: dict[UUID, tuple[QThread, _StageWorker]] = {}
        self._stage_done_callbacks: dict[UUID, Callable[[], None]] = {}
        self._stage_labels: dict[UUID, str] = {}
        # Scenes typed for a character or place while a stage was running, applied when it ends
        # (a second stage is refused, which used to drop the edit and redraw the old numbers).
        self._pending_identity_scenes: dict[UUID, dict[str, str]] = {}
        # The window-wide working bar's entries for the stages / automation running here.
        self._busy_tokens: dict[UUID, int] = {}
        self._automation_busy_tokens: dict[UUID, int] = {}

        # When supplied, the cinematic prompt section shows each scene as it
        # would actually be generated (split into clips, sized and worded
        # for the project's video provider) instead of the raw one-prompt-
        # per-scene package compiled before the voice existed.
        self._enriched_scene_prompt_service = enriched_scene_prompt_service
        self._job_store = job_store
        self._content_pipeline = content_pipeline
        self._content_intelligence_pipeline = content_intelligence_pipeline
        self._reviewer_service = reviewer_service
        self._topic_candidate_generation_service = topic_candidate_generation_service
        self._fact_check_service = fact_check_service
        self._journey_service = ContentStudioJourneyService()
        self._on_change = on_change
        self._job_id: UUID | None = None
        self._selected_ci_stage_index = 0
        # View preference only (not a fact about the video): show every stage tab in Manual Content mode.
        self._show_all_ci_stages = False
        # Tracked separately from _job_id (which set_job() already
        # updates before refresh() runs) - see refresh()'s own
        # docstring for why this distinction is what makes scroll-
        # position preservation possible.
        self._last_refreshed_job_id: UUID | None = None

        # Fifth-pass fix state (see refresh()'s own docstring): during
        # a rapid burst, the scroll area's own range/value can be
        # transiently zeroed by Qt itself while old cards are torn down
        # and new ones haven't been measured yet - independent of
        # anything this view's own restore code does. The NEXT
        # refresh() call in the same burst would otherwise read that
        # transient 0 as "the current position" and propagate it
        # forward, permanently losing the real value. This holds the
        # last value known to be trustworthy (captured only when the
        # scroll area's range was genuinely settled) as a fallback.
        self._last_known_scroll_value = 0

        # Transient - a review is a read-only critique, never persisted
        # to VideoJob (the Reviewer never becomes the author). Keyed by
        # stage_key so switching stages doesn't lose a prior result,
        # cleared only when set_job() moves to a different project.
        self._last_review_by_stage: dict[str, ReviewerResult] = {}

        # Transient - rebuilt fresh every refresh() so a segment's
        # editable text survives redraws only via job.generated_script
        # itself (Save/AI-edit actions persist to the job before the
        # next refresh), matching this view's rebuild-from-job-state
        # convention everywhere else.
        self._script_segment_editors: dict[int, QTextEdit] = {}
        self._script_compare_from: QComboBox | None = None
        self._script_compare_to: QComboBox | None = None
        self._last_script_comparison: ScriptVersionComparison | None = None
        self._quality_finding_checkboxes: dict[UUID, QCheckBox] = {}
        self._script_intake_editor: QTextEdit | None = None
        # Scene visuals tab: what was pasted, the match preview, what was typed per scene and
        # the row-assignment dropdowns. Screen state only - the visuals themselves live on the
        # job (VideoJob.scene_visual_plan) once applied.
        self._visual_paste_text = ""
        self._visual_paste_editor: QTextEdit | None = None
        self._visual_match: MatchResult | None = None
        self._visual_match_plan: SceneVisualPlan | None = None
        self._visual_message = ""
        self._visual_info = ""
        self._visual_before_improve: dict[int, str] = {}
        self._visual_range: VisualRange | None = None
        self._visual_range_select: QComboBox | None = None
        self._merge_short_scenes_box: QCheckBox | None = None
        self._voice_cast_box: QCheckBox | None = None
        self._style_brief_editor: QTextEdit | None = None
        self._reference_mode_select: QComboBox | None = None
        self._reference_message = ""
        self._style_brief_message = ""
        self._keep_beat_lines_box: QCheckBox | None = None
        self._visual_drafts: dict[int, str] = {}
        self._visual_editors: dict[int, QTextEdit] = {}
        self._visual_assign_selects: dict[int, QComboBox] = {}
        self._scene_visual_matcher = SceneVisualMatchingService()
        self._script_intake_mode_select: QComboBox | None = None
        # Real bug found and fixed 2026-09-24, live-testing manual
        # content mode: refresh() tears down and rebuilds every card
        # from scratch on ANY change, including a plain CI-stage tab
        # switch (_handle_select_ci_stage calls refresh() directly) -
        # a brand-new, empty QTextEdit replaced the old one every
        # time, silently discarding whatever the user had pasted
        # before they got a chance to click "Import script". Persisted
        # here (kept live via the editor's own textChanged signal,
        # restored into each newly-built editor) so the draft survives
        # navigation - cleared only once the script is actually
        # imported.
        self._script_intake_draft_text: str = ""

        # Resume/Run automation runs in the background (see _AutomationWorker).
        self._automation_job_ids: set[UUID] = set()
        self._automation_threads: dict[UUID, tuple[QThread, _AutomationWorker]] = {}
        self._automation_progress: dict[UUID, str] = {}
        self._automation_progress_label: QLabel | None = None
        self._project_look_inputs: dict[str, QLineEdit] = {}

        # Content Studio Redesign, Phase 18: Activity History filters -
        # plain strings persisted across refresh() (not live QComboBox
        # references), matching how _selected_ci_stage_index already
        # survives a rebuild without holding onto a widget.
        self._activity_history_category_filter: str = "all"
        self._activity_history_stage_filter: str = "all"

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

        # Kept so refresh() can preserve scroll position across a
        # rebuild - every action on this screen (selecting a topic,
        # running a stage, saving an edit) calls refresh(), which tears
        # down and rebuilds every card from scratch; without this the
        # view silently snapped back to the top after every single
        # click, a real, reported usability problem.
        self._scroll_area = scroll_area
        self._scroll_restorer = ScrollKeeper(scroll_area)

    def set_job(self, job_id: UUID) -> None:
        self._job_id = job_id
        self._last_review_by_stage = {}
        self._last_script_comparison = None
        self._activity_history_category_filter = "all"
        self._activity_history_stage_filter = "all"

    def refresh(self, job: VideoJob, *, manage_scroll: bool = True) -> None:
        """
        Real-world finding: every action on this screen (selecting a
        topic, running a stage, saving an edit) calls this method,
        which tears down and rebuilds every card from scratch - with
        no scroll-position handling, the view silently snapped back to
        the top after every single click, a real, reported usability
        problem. Fixed by capturing the scrollbar's value before the
        rebuild and restoring it after, UNLESS this refresh is for a
        genuinely different job (switching projects correctly starts
        at the top, not wherever the previous project's scroll
        happened to be) - _last_refreshed_job_id, tracked only here,
        is what distinguishes "just switched projects" from "same
        project, something happened" (job.id itself is already updated
        by set_job() before refresh() ever runs, so it can't be used
        for that comparison).

        A single user action can trigger this method several times in
        quick succession (confirmed via a real runtime log showing
        around 6 calls for one click). The fourth pass fixed which
        cycle's restore ends up "winning" that race (see
        `_schedule_scroll_restore()`'s own docstring) but assumed each
        call's OWN fresh capture (`scroll_bar.value()` at ITS OWN
        start) was always accurate. Fifth pass, confirmed via a direct,
        instrumented reproduction of a real multi-stage "Run
        automation" burst: it is not. Tearing down the old cards can
        transiently collapse the scroll area's own range to zero
        before the new cards are measured - independent of anything
        this view's own restore code does - and Qt clamps the
        scrollbar's value along with it. The NEXT call in the same
        burst then captures that transient 0 as "the current
        position," permanently losing the real value for the rest of
        the burst even though the winning cycle's own restore logic is
        otherwise correct. Trusting a live read only when the range is
        genuinely settled (`maximum() > 0`) - falling back to the last
        value known to be trustworthy otherwise - propagates the real
        value through the whole burst instead.

        Sixth pass, real-world finding, 2026-09-26: none of the above
        actually covers every caller. `_handle_select_ci_stage()` calls
        this method directly, on its own - the scenario every pass
        above was built and tested against, and it works. But most
        actions (Save settings, Run stage, ...) instead call
        `self._on_change()`, which is `ProjectWorkspaceView.refresh()`
        - a completely different path that tears down and rebuilds
        *every* workspace tab (Content, Clips, Prompts, Audio,
        Timeline, Render, Quality, Packaging) in one synchronous burst,
        this view's own rebuild being only one of eight. That burst
        reintroduces the exact class of interference the fifth pass
        fixed within a single view's own repeated calls, except now
        from *sibling* views' own layout work disturbing this one's
        scroll-restore cycle - something no prior pass could have
        caught, since none of them exercised more than this view
        refreshing itself.

        manage_scroll=False is how `ProjectWorkspaceView._refresh_all()`
        opts this view out of managing its own restore during that
        multi-workspace burst, taking over capture-before/restore-
        after itself across the *whole* burst instead (see
        `capture_scroll_position()`/`restore_scroll_position()` below)
        - exactly one authority manages the scrollbar at a time,
        instead of two independent mechanisms racing each other over
        it. Capture (and this view's own bookkeeping) still always
        happens regardless of the flag - only the restore is skipped -
        so a later *direct* call (e.g. the next stage-tab click) still
        sees accurate `_last_known_scroll_value`/`_last_refreshed_job_id`
        state.
        """

        scroll_value = self.capture_scroll_position(job.id)

        while self._layout.count():
            item = self._layout.takeAt(0)

            if item is None:
                continue

            widget = item.widget()

            if widget is not None:
                widget.deleteLater()

        self._build_busy_banner(job)
        self._build_journey_card(job)
        self._build_topic_card(job)
        self._build_settings_card(job)
        self._build_content_intelligence_card(job)
        self._build_production_handoff_card(job)
        self._build_activity_history_card(job)
        self._build_legacy_pipeline_notice(job)
        self._build_workflow_card(job)
        self._build_research_card(job)
        self._build_script_card(job)
        self._build_originality_card(job)
        self._build_scenes_card(job)

        if manage_scroll:
            self.restore_scroll_position(scroll_value)

    def capture_scroll_position(self, job_id: UUID) -> int:
        """
        The scroll position to preserve across the next rebuild for
        this same job - 0 for a genuinely different job (switching
        projects correctly starts at the top). Always updates this
        view's own bookkeeping (`_last_known_scroll_value`/
        `_last_refreshed_job_id`) regardless of who ends up calling
        `restore_scroll_position()` with the result - see refresh()'s
        own docstring for why capture and restore are split into two
        public methods (`ProjectWorkspaceView`'s multi-workspace
        refresh burst captures this view's position before the burst
        and restores it only after every sibling workspace has
        finished rebuilding too).
        """

        is_same_job = job_id == self._last_refreshed_job_id

        if is_same_job:
            scroll_bar = self._scroll_area.verticalScrollBar()
            scroll_value = (
                scroll_bar.value()
                if scroll_bar.maximum() > 0
                else self._last_known_scroll_value
            )
        else:
            scroll_value = 0

        self._last_known_scroll_value = scroll_value
        self._last_refreshed_job_id = job_id

        return scroll_value

    def restore_scroll_position(self, value: int) -> None:
        """Public wrapper - see capture_scroll_position()'s own docstring."""

        self._schedule_scroll_restore(value)

    def _schedule_scroll_restore(self, value: int) -> None:
        """
        Real-world finding, confirmed via runtime diagnostic logging
        (not guessed): connecting the scrollbar's `rangeChanged` signal
        and disconnecting after its FIRST firing (an earlier version of
        this method) assumed that first firing always reflects the
        final, settled range. A real log proved that false: during a
        rebuild, `rangeChanged` can fire more than once, sometimes
        first with `maximum() == 0` (an intermediate, still-collapsing
        state, mid-rebuild) before growing to its true final size on a
        LATER firing. `setValue()` clamps to `[0, maximum()]`, so
        applying on that first, still-zero firing silently clamped the
        restore to 0 - exactly the reported "still resets to top"
        symptom, even though the captured value itself was always
        correct. Fixed (second pass): reapply `setValue(value)` on
        EVERY `rangeChanged` firing while the connection is alive, not
        just the first.

        That fix alone still didn't hold up against a real, more
        complex project (third pass -> fourth pass, this method): a
        single user action triggers refresh() several times in quick
        succession (confirmed via a real runtime log showing around 6
        calls for one click), so several of these listen-and-restore
        cycles were starting while an EARLIER one from the same action
        was still alive - each with its own `rangeChanged` connection
        and its own 50ms timer, all racing to be the one that "wins"
        and sets the scrollbar's final value. Each cycle's OWN captured
        value is accurate for the moment its own refresh() call
        started (`refresh()` captures it before touching any widget),
        but whichever cycle's timer or signal fired LAST determined the
        actual outcome regardless of which call was the most recent -
        an unpredictable race, not a guarantee the latest, most
        relevant call's value would be the one that stuck.

        Fixed: `_active_scroll_restore_cleanup` tracks the one
        currently-alive cycle's own cancellation function. Starting a
        new cycle immediately cancels whatever cycle was still active
        for this view - there is only ever at most one live
        `rangeChanged` connection at a time, so the most recently
        *started* cycle is unambiguously the one that ends up applying
        its value, instead of an unpredictable race between several.

        A cancelled cycle's own 50ms `QTimer.singleShot` callback is
        still going to fire later regardless (Qt gives no way to
        cancel an already-scheduled `singleShot` from here) - a `bool`
        flag closed over by that cycle's own callbacks is what makes
        that later firing a genuine no-op instead of a stale,
        out-of-order `setValue()` call clobbering whatever a newer
        cycle already correctly restored.
        """

        # 2026-10-09: the listener that used to be here lived for 50 ms. On a slow machine the
        # rebuilt tab is measured seconds later (the range collapsed to zero and came back
        # 2.6 s after the rebuild on the real window), so every restore had already given up
        # and the tab stayed at the top. The shared keeper keeps trying until the rebuilt
        # content is tall enough to hold the position, and stops the moment the operator
        # scrolls (see src/desktop/scroll_preservation.py).
        self._scroll_restorer.restore(value)

    def _build_journey_card(self, job: VideoJob) -> None:
        """
        Content Studio Redesign, Phase 3: a condensed, at-a-glance
        strip over ContentIntelligencePipeline's 14 granular stages -
        Audience/Research/Angle/Story/Hook/Script/Quality/Script Lock,
        in the order they actually run (not the redesign document's
        own listed order - research runs before angle selection here,
        so showing Angle first would misrepresent the real pipeline).
        Purely a read-only overview; every checkpoint's underlying
        artifact is still edited through its own stage panel below.
        """

        frame, layout = card("Production journey", icon_name="dashboard")

        strip = QHBoxLayout()
        strip.setSpacing(10)

        for checkpoint in self._journey_service.compute(job):
            role = JOURNEY_STATUS_ROLE[checkpoint.status]
            text = f"{checkpoint.label}: {JOURNEY_STATUS_LABEL[checkpoint.status]}"

            if role is None:
                strip.addWidget(small_muted(text))
            else:
                strip.addWidget(status_label(text, role=role))

        strip.addStretch()
        layout.addLayout(strip)

        self._layout.addWidget(frame)

    def _build_topic_card(self, job: VideoJob) -> None:
        """
        Content Studio Redesign, Phase 5: Topic Intelligence Workspace.

        Deliberately a standalone panel, not one of the _CI_STAGES
        rotation - Topic precedes AudienceProfile/ChannelStyleProfile
        (nothing to compose an EditorialProfile from yet at this
        point), and selecting a candidate here does not change
        `job.topic` itself or feed ContentIntelligencePipeline.run_all()
        - that full pipeline-sequencing change is out of scope for this
        phase (see the honest-scoping note on VideoJob.topic_candidates).
        This panel only lets a project explore and record scored topic
        alternatives to the seed idea already typed at project creation.
        """

        frame, layout = card("Topic intelligence", icon_name="research")

        layout.addWidget(
            small_muted(
                f"Seed idea: {job.topic}\n"
                "Generate scored topic alternatives, or enter your own."
            )
        )

        if job.selected_topic_candidate is not None:
            selected = job.selected_topic_candidate
            label = "Custom topic" if selected.is_custom else "Selected topic"
            layout.addWidget(status_label(f"{label}: {selected.title}", role="success"))

        for candidate in job.topic_candidates:
            layout.addWidget(separator())
            is_selected = job.selected_topic_candidate is candidate
            title_text = candidate.title + (" (selected)" if is_selected else "")
            layout.addWidget(badge(title_text))

            if candidate.overall_score is not None:
                layout.addWidget(
                    small_muted(
                        f"Overall: {candidate.overall_score:.0f} · "
                        f"Audience: {candidate.audience_potential} · "
                        f"Specificity: {candidate.specificity} · "
                        f"Novelty: {candidate.novelty} · "
                        f"Story potential: {candidate.story_potential} · "
                        f"Researchability: {candidate.researchability} · "
                        f"Platform fit: {candidate.platform_fit}"
                    )
                )

            if candidate.ai_recommendation is not None:
                layout.addWidget(small_muted(candidate.ai_recommendation))

            if not is_selected:
                select_button = button("Select this topic", variant="ghost")
                select_button.clicked.connect(
                    lambda _checked=False, c=candidate: self._handle_select_topic_candidate(
                        c
                    )
                )
                layout.addWidget(select_button, alignment=_LEFT)

        layout.addWidget(separator())

        generation_row = QHBoxLayout()
        generation_row.setSpacing(8)

        generate_more_button = button(
            "Generate more", variant="primary", icon_name="research"
        )
        generate_more_button.clicked.connect(
            lambda: self._handle_generate_topic_candidates(replace_existing=False)
        )
        generation_row.addWidget(generate_more_button)

        regenerate_button = button("Regenerate all", variant="ghost")
        regenerate_button.clicked.connect(
            lambda: self._handle_generate_topic_candidates(replace_existing=True)
        )
        generation_row.addWidget(regenerate_button)
        generation_row.addStretch()

        layout.addLayout(generation_row)

        custom_topic_input = QLineEdit()
        custom_topic_input.setPlaceholderText("Enter your own topic")

        custom_row = QHBoxLayout()
        custom_row.setSpacing(8)
        custom_row.addWidget(custom_topic_input)

        use_custom_button = button("Use my own topic", variant="ghost")
        use_custom_button.clicked.connect(
            lambda: self._handle_use_custom_topic(custom_topic_input)
        )
        custom_row.addWidget(use_custom_button)

        layout.addLayout(custom_row)

        self._layout.addWidget(frame)

    def _handle_generate_topic_candidates(self, *, replace_existing: bool) -> None:
        job = self._current_job()

        if job is None:
            return

        try:
            candidates = self._topic_candidate_generation_service.generate(
                seed_idea=job.topic,
                genre_id=job.genre_id,
                platform=job.platform,
            )
        except (RuntimeError, ValueError) as error:
            self._record_error(
                job,
                f"Topic candidate generation failed: {error}",
                on_retry=lambda: self._handle_generate_topic_candidates(
                    replace_existing=replace_existing
                ),
            )

            return

        if replace_existing:
            job.topic_candidates = candidates
        else:
            job.topic_candidates = job.topic_candidates + candidates

        self._on_change()

    def _handle_select_topic_candidate(self, candidate: TopicCandidate) -> None:
        job = self._current_job()

        if job is None:
            return

        job.selected_topic_candidate = candidate
        self._on_change()

    def _handle_use_custom_topic(self, text_input: QLineEdit) -> None:
        job = self._current_job()

        if job is None:
            return

        title = text_input.text().strip()

        if not title:
            return

        try:
            candidate = TopicCandidate.custom(title)
        except ValueError as error:
            self._record_error(job, f"Could not use custom topic: {error}")

            return

        job.topic_candidates = job.topic_candidates + [candidate]
        job.selected_topic_candidate = candidate
        self._on_change()

    def _handle_add_research_question(self, text_input: QLineEdit) -> None:
        job = self._current_job()

        if job is None or job.research_plan is None:
            return

        text = text_input.text().strip()

        if not text:
            return

        try:
            question = ResearchQuestion(text=text)
        except ValueError as error:
            self._record_error(job, f"Could not add research question: {error}")

            return

        job.research_plan.structured_questions = (
            job.research_plan.structured_questions + [question]
        )
        job.research_plan.research_questions = job.research_plan.research_questions + [
            text
        ]
        self._on_change()

    def _handle_edit_research_question(
        self, question_id: UUID, text_input: QLineEdit
    ) -> None:
        job = self._current_job()

        if job is None or job.research_plan is None:
            return

        new_text = text_input.text().strip()

        if not new_text:
            return

        updated_questions: list[ResearchQuestion] = []

        for question in job.research_plan.structured_questions:
            if question.id != question_id:
                updated_questions.append(question)

                continue

            try:
                updated_questions.append(
                    ResearchQuestion(id=question.id, text=new_text)
                )
            except ValueError as error:
                self._record_error(job, f"Could not edit research question: {error}")

                return

        job.research_plan.structured_questions = updated_questions
        job.research_plan.research_questions = [q.text for q in updated_questions]
        self._on_change()

    def _handle_remove_research_question(self, question_id: UUID) -> None:
        job = self._current_job()

        if job is None or job.research_plan is None:
            return

        remaining = [
            question
            for question in job.research_plan.structured_questions
            if question.id != question_id
        ]

        if not remaining:
            self._record_error(job, "A research brief requires at least one question.")

            return

        job.research_plan.structured_questions = remaining
        job.research_plan.research_questions = [q.text for q in remaining]
        self._on_change()

    def _handle_approve_research_brief(self) -> None:
        job = self._current_job()

        if job is None:
            return

        try:
            self._content_intelligence_pipeline.resolve_approval(
                job, "research_plan", HumanApprovalAction.APPROVE
            )
        except ValueError as error:
            self._record_error(job, f"Could not approve research brief: {error}")

            return

        self._on_change()

    def _handle_add_research_source(
        self, *, title_input: QLineEdit, url_input: QLineEdit
    ) -> None:
        job = self._current_job()

        if job is None or job.research is None:
            return

        title = title_input.text().strip()

        if not title:
            return

        url = url_input.text().strip() or None

        try:
            source = ResearchSource(title=title, url=url)
        except ValueError as error:
            self._record_error(job, f"Could not add research source: {error}")

            return

        job.research.sources = job.research.sources + [source]
        self._on_change()

    def _handle_toggle_source_status(self, source_id: UUID) -> None:
        job = self._current_job()

        if job is None or job.research is None:
            return

        for source in job.research.sources:
            if source.id == source_id:
                source.status = (
                    SourceStatus.REJECTED
                    if source.status == SourceStatus.ACCEPTED
                    else SourceStatus.ACCEPTED
                )

                break

        self._on_change()

    def _handle_add_manual_research_edit(self, text_input: QLineEdit) -> None:
        job = self._current_job()

        if job is None or job.research is None:
            return

        text = text_input.text().strip()

        if not text:
            return

        try:
            edit = ManualResearchEdit(text=text)
        except ValueError as error:
            self._record_error(job, f"Could not add manual research note: {error}")

            return

        job.research.manual_edits = job.research.manual_edits + [edit]
        self._on_change()

    def _handle_fact_check_again(self, edit_id: UUID) -> None:
        job = self._current_job()

        if job is None or job.research is None:
            return

        target = next(
            (edit for edit in job.research.manual_edits if edit.id == edit_id), None
        )

        if target is None:
            return

        try:
            result = self._fact_check_service.check(
                claim_text=target.text, sources=job.research.sources
            )
        except (RuntimeError, ValueError) as error:
            self._record_error(
                job,
                f"Fact check failed: {error}",
                on_retry=lambda: self._handle_fact_check_again(edit_id),
            )

            return

        # Regression fix (found via external audit): is_verified must
        # agree with whether the resulting ResearchFact actually shows
        # as supported (ResearchFact.is_supported checks len(evidence)
        # > 0) - a result.is_supported=True with no parseable
        # matched_source_ids used to mark the note "verified" (green)
        # while the fact it created showed "unsupported" (amber), a
        # visible contradiction from one click. Treat that ambiguous
        # case as not verified, honestly, rather than trusting an
        # is_supported flag the evidence itself doesn't back up.
        has_matched_evidence = bool(result.matched_source_ids)
        is_actually_verified = result.is_supported and has_matched_evidence
        verification_notes = (
            result.reasoning
            if is_actually_verified
            else (
                f"{result.reasoning} (Reviewer marked this supported but "
                "named no specific source - treated as unverified.)"
                if result.is_supported and not has_matched_evidence
                else result.reasoning
            )
        )

        updated_edits: list[ManualResearchEdit] = []

        for edit in job.research.manual_edits:
            if edit.id != edit_id:
                updated_edits.append(edit)

                continue

            updated_edits.append(
                ManualResearchEdit(
                    id=edit.id,
                    text=edit.text,
                    is_verified=is_actually_verified,
                    verification_notes=verification_notes,
                )
            )

        job.research.manual_edits = updated_edits

        if is_actually_verified:
            job.research.structured_facts = job.research.structured_facts + [
                ResearchFact(
                    text=target.text,
                    evidence=[
                        EvidenceRecord(
                            source_id=source_id,
                            confidence=result.confidence,
                            support_type=EvidenceSupportType.DIRECT,
                        )
                        for source_id in result.matched_source_ids
                    ],
                )
            ]

        self._on_change()

    def _handle_add_research_gap(self, text_input: QLineEdit) -> None:
        job = self._current_job()

        if job is None or job.research is None:
            return

        text = text_input.text().strip()

        if not text:
            return

        job.research.research_gaps = job.research.research_gaps + [text]
        self._on_change()

    def _handle_remove_research_gap(self, gap: str) -> None:
        job = self._current_job()

        if job is None or job.research is None:
            return

        job.research.research_gaps = [
            existing for existing in job.research.research_gaps if existing != gap
        ]
        self._on_change()

    def _handle_regenerate_narrative_architecture(
        self, instruction_input: QLineEdit
    ) -> None:
        """
        Content Studio Redesign, Phase 9: a targeted regeneration
        outside the generic _handle_run_ci_stage dispatch, since that
        dispatch has no way to pass stage-specific keyword arguments -
        this is the "AI instruction example: compress slow middle
        section" GUI action.
        """

        job = self._current_job()

        if job is None:
            return

        instructions = instruction_input.text().strip() or None

        try:
            self._content_intelligence_pipeline.run_narrative_architecture(
                job, additional_instructions=instructions
            )
        except (RuntimeError, ValueError) as error:
            self._record_error(
                job,
                f"Narrative architecture regeneration failed: {error}",
                on_retry=lambda: self._handle_regenerate_narrative_architecture(
                    instruction_input
                ),
            )

            return

        self._on_change()

    def _handle_select_hook(self, hook: HookCandidate) -> None:
        job = self._current_job()

        if job is None:
            return

        evaluation = next(
            (e for e in job.hook_evaluations if e.hook_text == hook.text), None
        )

        if evaluation is None:
            return

        job.selected_hook = evaluation
        self._on_change()

    def _handle_write_custom_hook(self, text_input: QLineEdit) -> None:
        job = self._current_job()

        if job is None:
            return

        text = text_input.text().strip()

        if not text:
            return

        try:
            candidate = HookCandidate(text=text)
            evaluation = HookEvaluation.custom(text)
        except ValueError as error:
            self._record_error(job, f"Could not save custom hook: {error}")

            return

        job.hook_candidates = job.hook_candidates + [candidate]
        job.hook_evaluations = job.hook_evaluations + [evaluation]
        job.selected_hook = evaluation
        self._on_change()

    def _handle_generate_more_hooks(self) -> None:
        job = self._current_job()

        if job is None:
            return

        if (
            job.selected_story_angle is None
            or job.audience_promise is None
            or job.research is None
        ):
            return

        pipeline = self._content_intelligence_pipeline
        editorial_profile = job.editorial_profile_snapshot or (
            pipeline.resolve_editorial_profile(job)
        )

        try:
            new_hooks = pipeline.hook_generation_service.generate(
                topic=job.topic,
                story_angle=job.selected_story_angle,
                audience_promise=job.audience_promise,
                research=job.research,
                editorial_profile=editorial_profile,
            )
            combined_hooks = job.hook_candidates + new_hooks
            evaluations = pipeline.hook_evaluation_service.evaluate(
                topic=job.topic,
                hooks=combined_hooks,
                research=job.research,
                editorial_profile=editorial_profile,
            )
        except (RuntimeError, ValueError) as error:
            self._record_error(
                job,
                f"Generating more hooks failed: {error}",
                on_retry=self._handle_generate_more_hooks,
            )

            return

        job.hook_candidates = combined_hooks
        job.hook_evaluations = evaluations
        self._on_change()

    def _handle_rewrite_hooks_with_instructions(
        self, instruction_input: QLineEdit
    ) -> None:
        job = self._current_job()

        if job is None:
            return

        instructions = instruction_input.text().strip() or None

        try:
            self._content_intelligence_pipeline.run_hooks(
                job, additional_instructions=instructions
            )
        except (RuntimeError, ValueError) as error:
            self._record_error(
                job,
                f"Hook rewrite failed: {error}",
                on_retry=lambda: self._handle_rewrite_hooks_with_instructions(
                    instruction_input
                ),
            )

            return

        self._on_change()

    def _handle_add_project_writing_rule(self, text_input: QLineEdit) -> None:
        job = self._current_job()

        if job is None:
            return

        text = text_input.text().strip()

        if not text:
            return

        job.project_writing_rules = job.project_writing_rules + [text]
        self._on_change()

    def _handle_remove_project_writing_rule(self, rule: str) -> None:
        job = self._current_job()

        if job is None:
            return

        job.project_writing_rules = [
            existing for existing in job.project_writing_rules if existing != rule
        ]
        self._on_change()

    def _handle_add_user_writing_directive(self, text_input: QLineEdit) -> None:
        job = self._current_job()

        if job is None:
            return

        text = text_input.text().strip()

        if not text:
            return

        job.user_writing_directives = job.user_writing_directives + [text]
        self._on_change()

    def _handle_remove_user_writing_directive(self, directive_text: str) -> None:
        job = self._current_job()

        if job is None:
            return

        job.user_writing_directives = [
            existing
            for existing in job.user_writing_directives
            if existing != directive_text
        ]
        self._on_change()

    def _handle_select_story_angle(self, angle: StoryAngle) -> None:
        job = self._current_job()

        if job is None:
            return

        job.selected_story_angle = angle
        self._on_change()

    def _handle_write_custom_angle(
        self,
        *,
        style_select: QComboBox,
        title_input: QLineEdit,
        description_input: QLineEdit,
    ) -> None:
        job = self._current_job()

        if job is None:
            return

        try:
            angle = StoryAngle(
                style=StoryAngleStyle(style_select.currentText()),
                title=title_input.text(),
                description=description_input.text(),
            )
        except ValueError as error:
            self._record_error(job, f"Could not save custom story angle: {error}")

            return

        job.story_angles = job.story_angles + [angle]
        job.selected_story_angle = angle
        self._on_change()

    def _handle_combine_story_angles(self, other_angle: StoryAngle) -> None:
        job = self._current_job()

        if job is None or job.selected_story_angle is None:
            return

        base_angle = job.selected_story_angle

        if other_angle.title == base_angle.title:
            return

        note = (
            f"Combines '{base_angle.title}' ({base_angle.style.value}) with "
            f"'{other_angle.title}' ({other_angle.style.value}): "
            f"{other_angle.description}"
        )
        existing = job.creative_direction

        try:
            job.creative_direction = CreativeDirection(
                selected_angle=base_angle,
                combined_angle_note=note,
                narrative_thesis=(
                    existing.narrative_thesis if existing else base_angle.description
                ),
                constraints=existing.constraints if existing else [],
            )
        except ValueError as error:
            self._record_error(job, f"Could not combine story angles: {error}")

            return

        self._on_change()

    def _handle_save_creative_direction(
        self, *, thesis_input: QLineEdit, constraints_input: QLineEdit
    ) -> None:
        job = self._current_job()

        if job is None or job.selected_story_angle is None:
            return

        constraints = [
            item.strip() for item in constraints_input.text().split(",") if item.strip()
        ]
        existing = job.creative_direction

        try:
            job.creative_direction = CreativeDirection(
                selected_angle=job.selected_story_angle,
                combined_angle_note=(
                    existing.combined_angle_note if existing else None
                ),
                narrative_thesis=thesis_input.text(),
                constraints=constraints,
            )
        except ValueError as error:
            self._record_error(job, f"Could not save creative direction: {error}")

            return

        self._on_change()

    def _build_settings_card(self, job: VideoJob) -> None:
        frame, layout = card("Project settings", icon_name="settings")

        form = QFormLayout()
        form.setSpacing(8)

        genre_select = QComboBox()
        genre_select.addItems(_GENRE_IDS)

        if job.genre_id in _GENRE_IDS:
            genre_select.setCurrentIndex(_GENRE_IDS.index(job.genre_id))

        form.addRow("Genre", genre_select)

        # Real feature request, 2026-09-24, live-testing manual content
        # mode: target_duration_seconds was only ever settable once, on
        # the "New Project" form (project_form_view.py) - there was no
        # way to see or change it again afterward anywhere in the app.
        # Matches that form's own QSpinBox range/label exactly.
        duration_seconds_input = QSpinBox()
        duration_seconds_input.setRange(5, 36000)
        duration_seconds_input.setValue(job.target_duration_seconds)
        form.addRow("Target duration (seconds)", duration_seconds_input)

        platform_select = QComboBox()
        platform_select.addItems([platform.value for platform in Platform])
        platform_select.setCurrentText(job.platform.value)
        form.addRow("Platform", platform_select)

        production_mode_select = QComboBox()
        production_mode_select.addItems([mode.value for mode in ProductionMode])
        production_mode_select.setCurrentText(job.production_mode.value)
        form.addRow("Production mode", production_mode_select)

        # Which external generator makes this project's clips (2026-10-03).
        # Drives how scenes are split into clips and how prompts are
        # worded - Google Flow: 4/6/8s clips; Muse: a fixed 10s clip
        # trimmed to length - and which service "Generate" routes to
        # (a scene's own explicit account choice still wins).
        video_provider_select = QComboBox()

        for provider in VideoProvider:
            video_provider_select.addItem(rules_for(provider).summary, provider)

        video_provider_select.setCurrentIndex(
            video_provider_select.findData(job.video_provider)
        )
        form.addRow("Video provider", video_provider_select)

        # The shape was only ever chosen on the New Project form; a project made on the default and
        # then fed vertical clips (Muse makes them) had no way to be corrected (Radium, 2026-10-24).
        video_shape_select = QComboBox()
        video_shape_select.addItem("16:9 - landscape", AspectRatio.LANDSCAPE)
        video_shape_select.addItem("9:16 - vertical", AspectRatio.PORTRAIT)

        if job.aspect_ratio not in (AspectRatio.LANDSCAPE, AspectRatio.PORTRAIT):
            video_shape_select.addItem(
                f"{job.aspect_ratio.value} (as created)", job.aspect_ratio
            )

        video_shape_select.setCurrentIndex(
            max(0, video_shape_select.findData(job.aspect_ratio))
        )
        video_shape_select.setToolTip(
            "The shape of the finished video and of the clips asked for. Changing it turns the "
            "output size to match and marks the timeline and render as out of date. Clips "
            "already generated keep their own shape - regenerate the ones that do not fit."
        )
        form.addRow("Video shape", video_shape_select)

        # How long the picture stays after each narrated line (src/services/
        # scene_hold.py): clips are sized to the narration, so without this a video is
        # the narration back to back. The genre's own value unless chosen here.
        hold_select = QComboBox()

        for label, value in HOLD_CHOICES:
            hold_select.addItem(label, value)

        hold_select.setCurrentIndex(
            max(0, hold_select.findData(job.scene_hold_seconds))
        )
        hold_select.setToolTip(
            "A short pause after each line before the next scene. It only changes clips "
            "generated afterwards."
        )
        form.addRow("Pause after each line", hold_select)

        # Scene length: Short writes the script in short sentences and plans scenes of about 6 s of
        # narration (more, shorter clips - more to generate; merging is ignored).
        scene_length_select = QComboBox()
        scene_length_select.addItem("Normal (default)", False)
        scene_length_select.addItem("Short - about 6 s, one idea per sentence", True)
        scene_length_select.setCurrentIndex(1 if job.short_scenes else 0)
        scene_length_select.setToolTip(
            "Short: the script is written in short sentences and scenes are cut at about 6 s "
            "of narration, so the voice gets natural rests and the picture changes at sentence "
            "ends. It means more clips to generate. Applies the next time the script is written "
            "or scenes are planned - scenes already planned are not changed."
        )
        form.addRow("Scene length", scene_length_select)

        smart_editing_box = QCheckBox("Smart editing")
        smart_editing_box.setChecked(job.smart_editing_enabled)
        smart_editing_box.setToolTip(
            "On: before rendering, the app picks a transition, a colour filter and an effect for each "
            "scene from what happens in it (one Claude call). Off: the genre's usual look on every "
            "scene. Either way you can change any scene on the Timeline tab."
        )
        form.addRow("Editing", smart_editing_box)

        # This project's own style line, added as the first words of every clip prompt. Empty = the
        # default saved in Settings.
        style_line_input = QLineEdit()
        style_line_input.setMaxLength(MAX_STYLE_LINE_CHARACTERS)
        style_line_input.setText(job.style_line)
        style_line_input.setPlaceholderText(
            "e.g. Hand-drawn 2D animation, heavy black ink outlines, never photorealistic"
        )
        style_line_input.setToolTip(
            "One line added as the very first words of every clip prompt in THIS project. "
            "Leave it empty to use the default style line from Settings. It applies to prompts "
            "built from now on: press Save project look (below) to rebuild this project's prompts. "
            "Clips already generated do not change."
        )
        form.addRow("Style line", style_line_input)

        # How much room the video gives the viewer: lengthens the genre's pause after each line and
        # slows the voice a little (Relaxed), or tightens both (Fast). Applied when "Save settings" is pressed.
        pace_select = QComboBox()
        pace_select.addItem("Relaxed - more room, slower voice", ProjectPace.RELAXED)
        pace_select.addItem("Normal (default)", ProjectPace.NORMAL)
        pace_select.addItem("Fast - tighter, quicker voice", ProjectPace.FAST)
        pace_select.setCurrentIndex(max(0, pace_select.findData(job.pace)))
        pace_select.setToolTip(
            "Relaxed adds a longer pause after each line (for clips made afterwards and when the "
            "video is rendered) and slows the voice slightly (for a voiceover made afterwards). "
            "A pause you set above is never changed by this."
        )

        # This project's own ElevenLabs voice settings: each one left on "Genre default" keeps the genre's.
        voice_tuning_inputs = self._build_voice_tuning_rows(form, job)
        form.addRow("Pace", pace_select)

        # One composed track for the whole video, or one piece per planned mood.
        music_mode_select = QComboBox()
        music_mode_select.addItem(
            "Separate pieces, one per mood (default)", MusicMode.PIECES
        )
        music_mode_select.addItem(
            "One continuous track for the whole video", MusicMode.CONTINUOUS
        )
        music_mode_select.setCurrentIndex(
            max(0, music_mode_select.findData(job.music_mode))
        )
        music_mode_select.setToolTip(
            "One continuous track flows from start to finish instead of several "
            "pieces joined together. It is composed by ElevenLabs' music model; if "
            "that is not available the separate pieces are made instead."
        )
        form.addRow("Background music", music_mode_select)
        approval_mode_select = QComboBox()
        approval_mode_select.addItems(list(_APPROVAL_MODE_PRESETS))
        approval_mode_select.setCurrentText(_approval_mode_label(job.approval_policy))
        form.addRow("Approval mode", approval_mode_select)

        # Manual/auto content mode, locked plan part D, 2026-09-24:
        # reuses job.script_origin (Content Studio Redesign, Phase 2 -
        # previously modeled but never actually wired to anything real)
        # rather than a new, parallel field - EXTERNAL means "Manual
        # Content" (bring your own script, everything before it is
        # optional), INTERNAL means "Auto Content" (today's default
        # topic -> research -> story angle -> hook -> script pipeline).
        # Deliberately independent of job.script_intake_result - a
        # user can switch to Manual before pasting anything at all;
        # see _is_manual_content_mode()'s own docstring for how this
        # drives auto-stage button disabling.
        content_mode_select = QComboBox()
        content_mode_select.addItem("Auto Content", ScriptOrigin.INTERNAL)
        content_mode_select.addItem("Manual Content", ScriptOrigin.EXTERNAL)
        content_mode_select.setCurrentIndex(
            0 if job.script_origin == ScriptOrigin.INTERNAL else 1
        )
        self._content_mode_select = content_mode_select
        form.addRow("Content mode", content_mode_select)

        # Characters and places: Automatic / Manual / None. The same setting as the combo on the
        # Characters and Places tab (job.reference_mode); None stops their descriptions going into prompts
        # and their pictures being attached, for a project that uploads a picture to each clip by hand.
        reference_mode_select = QComboBox()
        reference_mode_select.addItem(
            "Automatic - the app picks reference frames from generated clips",
            ReferenceMode.AUTO,
        )
        reference_mode_select.addItem(
            "Manual - only pictures you upload to characters and places",
            ReferenceMode.MANUAL,
        )
        reference_mode_select.addItem(
            "Characters only - places are not used", ReferenceMode.CHARACTERS_ONLY
        )
        reference_mode_select.addItem(
            "None - characters and places are not used", ReferenceMode.NONE
        )
        reference_mode_select.setCurrentIndex(
            max(reference_mode_select.findData(job.reference_mode), 0)
        )
        form.addRow("Characters and places", reference_mode_select)

        language_input = QLineEdit(job.language)
        form.addRow("Language", language_input)

        target_country_input = QLineEdit(job.target_country)
        form.addRow("Target country", target_country_input)

        layout.addLayout(form)

        save_button = button("Save settings", variant="primary", icon_name="check")
        save_button.clicked.connect(
            lambda: self._handle_save_settings(
                reference_mode_select=reference_mode_select,
                genre_select=genre_select,
                duration_seconds_input=duration_seconds_input,
                platform_select=platform_select,
                production_mode_select=production_mode_select,
                video_provider_select=video_provider_select,
                approval_mode_select=approval_mode_select,
                content_mode_select=content_mode_select,
                language_input=language_input,
                target_country_input=target_country_input,
                hold_select=hold_select,
                scene_length_select=scene_length_select,
                smart_editing_box=smart_editing_box,
                style_line_input=style_line_input,
                music_mode_select=music_mode_select,
                pace_select=pace_select,
                video_shape_select=video_shape_select,
                voice_tuning_inputs=voice_tuning_inputs,
            )
        )
        layout.addWidget(save_button, alignment=_LEFT)

        self._layout.addWidget(frame)

    def _build_content_intelligence_card(self, job: VideoJob) -> None:
        frame, layout = card("Content Intelligence Engine", icon_name="dashboard")

        layout.addWidget(
            small_muted(
                "Genre-aware research, story, and script planning - runs "
                "alongside the workflow below, not in place of it."
            )
        )

        self._render_automation_status(layout, job)

        hide_stages = _is_manual_content_mode(job) and not self._show_all_ci_stages

        if hide_stages and _CI_STAGES[self._selected_ci_stage_index][0] in (
            _MANUAL_HIDDEN_CI_STAGE_KEYS
        ):
            self._selected_ci_stage_index = next(
                i for i, (key, _label) in enumerate(_CI_STAGES) if key == "script"
            )

        if _is_manual_content_mode(job):
            show_all_box = QCheckBox("Show all stages")
            show_all_box.setChecked(self._show_all_ci_stages)
            show_all_box.setToolTip(
                "Manual Content mode hides the stages a pasted script does not use."
            )
            show_all_box.toggled.connect(self._handle_show_all_stages_toggled)
            layout.addWidget(show_all_box)

        stage_row = QHBoxLayout()
        stage_row.setSpacing(6)

        for index, (key, label) in enumerate(_CI_STAGES):
            if hide_stages and key in _MANUAL_HIDDEN_CI_STAGE_KEYS:
                continue

            is_selected = index == self._selected_ci_stage_index
            stage_button = button(label, variant="primary" if is_selected else "ghost")
            stage_button.clicked.connect(
                lambda _checked=False, i=index: self._handle_select_ci_stage(i)
            )
            stage_row.addWidget(stage_button)

        stage_row.addStretch()
        layout.addLayout(stage_row)
        layout.addWidget(separator())

        stage_key, stage_label = _CI_STAGES[self._selected_ci_stage_index]
        self._build_ci_stage_panel(layout, job, stage_key, stage_label)

        self._layout.addWidget(frame)

    def _render_automation_status(self, layout: QVBoxLayout, job: VideoJob) -> None:
        """
        Content Studio Redesign, Phase 17: "Run/Resume Automation,"
        "Pause reason and next required user action," "Visible current
        operation and completed stages." Fully Automatic, Custom
        Approvals, and Approve Every Major Stage are all just
        ApprovalPolicyConfig configuration consumed by this same
        run_all()/compute_automation_status() pair - one engine, not
        three separate implementations.
        """

        status = self._content_intelligence_pipeline.compute_automation_status(job)

        run_row = QHBoxLayout()
        running = job.id in self._automation_job_ids
        run_button = button(
            (
                "Automation running..."
                if running
                else (
                    "Resume automation" if status.completed_stages else "Run automation"
                )
            ),
            variant="primary",
        )
        # Manual/auto content mode, locked plan part D, 2026-09-24:
        # disabled (not hidden) while Manual Content mode is selected
        # and no script has been imported yet - nothing useful for
        # automation to do (it would only run the upstream chain a
        # manually-authored script doesn't need), and clicking it
        # would be a dead end. Re-enabled the moment a script IS
        # imported - run_all() then correctly skips straight to
        # continuity/scenes/etc. (see run_all()'s own is_intake_job).
        run_button.setEnabled(
            not running
            and not (_is_manual_content_mode(job) and job.script_intake_result is None)
        )
        run_button.clicked.connect(self._handle_run_automation)
        self._automation_run_button = run_button
        run_row.addWidget(run_button)
        run_row.addWidget(badge(f"{len(status.completed_stages)} stage(s) completed"))
        layout.addLayout(run_row)

        self._automation_progress_label = None

        if running:
            self._automation_progress_label = status_label(
                self._automation_progress.get(job.id, "Starting..."),
                role="warning",
            )
            layout.addWidget(self._automation_progress_label)

        if status.is_paused:
            layout.addWidget(
                status_label(
                    f"Paused at '{status.pending_stage}' - "
                    f"'{status.pending_decision_point}' needs your decision "
                    f"below. {status.pending_summary or ''}".strip(),
                    role="warning",
                )
            )
        elif status.is_complete:
            layout.addWidget(
                status_label("Automation has completed every stage.", role="success")
            )

        layout.addWidget(separator())

    def _is_busy(self, job: VideoJob) -> bool:
        return job.id in self._automation_job_ids or job.id in self._stage_labels

    def _run_stage(
        self,
        job: VideoJob,
        runner: Callable[[VideoJob], object],
        *,
        label: str,
        failure: str,
        retry: Callable[[], None] | None = None,
        on_done: Callable[[], None] | None = None,
    ) -> None:
        """
        Run one stage. `on_done` runs on the GUI thread after the stage succeeded and
        its result was saved (not after a failure) - used to show something the runner
        worked out, such as the candidate reference frames. In the real app the stage
        happens on a worker thread (the
        window stays usable and shows what is running); with
        run_stages_in_background=False it runs inline, exactly as before. One
        stage at a time per project, so a second click while one is running is
        ignored rather than started twice (each Claude call is paid for).
        """

        if self._is_busy(job):
            return

        if not self._run_stages_in_background:
            try:
                runner(job)
            except (RuntimeError, ValueError) as error:
                self._record_error(job, f"{failure}: {error}", on_retry=retry)

                return

            self._on_change()
            notify_success(_done_text(label))

            if on_done is not None:
                on_done()

            return

        if on_done is not None:
            self._stage_done_callbacks[job.id] = on_done

        thread = QThread()
        worker = _StageWorker(
            runner=runner,
            job=job.model_copy(deep=True),
            failure=failure,
            retry=retry,
        )
        worker.moveToThread(thread)
        thread.job_id = job.id  # type: ignore[attr-defined]

        thread.started.connect(worker.run)
        worker.finished.connect(self._handle_stage_finished)
        worker.failed.connect(self._handle_stage_failed)
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(self._handle_stage_thread_finished)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)

        self._stage_threads[job.id] = (thread, worker)
        self._stage_labels[job.id] = label
        self._busy_tokens[job.id] = begin_busy(f"Working: {label}...")

        self._on_change()

        thread.start()

    def _handle_stage_finished(self) -> None:
        worker = self.sender()

        if not isinstance(worker, _StageWorker):
            return

        job_id = worker.job_id
        label = self._stage_labels.pop(job_id, None)
        end_busy(self._busy_tokens.pop(job_id, 0))
        self._job_store.add(worker.job)
        on_done = self._stage_done_callbacks.pop(job_id, None)

        if label:
            notify_success(_done_text(label))

        if job_id == self._job_id:
            self._on_change()

            if on_done is not None:
                on_done()

        self._apply_pending_identity_scenes(job_id)

    def _apply_pending_identity_scenes(self, job_id: UUID) -> None:
        pending = self._pending_identity_scenes.pop(job_id, None)
        job = self._current_job()

        if not pending or job is None or job.id != job_id:
            return

        valid_numbers = {scene.scene_number for scene in job.scenes}

        for name, text in pending.items():
            self._handle_identity_scenes(name, text, valid_numbers)

    def _handle_stage_failed(self, message: str) -> None:
        worker = self.sender()

        if not isinstance(worker, _StageWorker):
            return

        job_id = worker.job_id
        self._stage_labels.pop(job_id, None)
        end_busy(self._busy_tokens.pop(job_id, 0))
        self._stage_done_callbacks.pop(job_id, None)
        # Whatever the stage changed before failing is kept, as when it ran inline.
        self._job_store.add(worker.job)

        if job_id == self._job_id:
            self._record_error(
                worker.job, f"{worker.failure}: {message}", on_retry=worker.retry
            )

    def _handle_stage_thread_finished(self) -> None:
        thread = self.sender()
        job_id = getattr(thread, "job_id", None)

        if job_id is not None:
            self._stage_threads.pop(job_id, None)

    def _build_busy_banner(self, job: VideoJob) -> None:
        """What is running right now, at the very top, so a Claude call that takes
        a minute or two does not look like a hang."""

        if job.id in self._stage_labels:
            text = (
                f"Working: {self._stage_labels[job.id]}. This can take a minute or "
                "two - the window stays usable, and the result is saved when it "
                "finishes."
            )
        elif job.id in self._automation_job_ids:
            text = self._automation_progress.get(job.id, "Automation running...")
        else:
            return

        self._layout.addWidget(status_label(text, role="warning"))

    def _handle_run_automation(self) -> None:
        job = self._current_job()

        if job is None or self._is_busy(job):
            return

        if not self._run_stages_in_background:
            # Inline, exactly as before - how the many existing tests drive it.
            try:
                self._content_intelligence_pipeline.run_all(job)
            except (RuntimeError, ValueError) as error:
                self._record_error(job, f"Automation stopped: {error}")

                return

            self._on_change()

            return

        thread = QThread()
        # Its own copy: the window keeps working on the stored job while this runs.
        worker = _AutomationWorker(
            pipeline=self._content_intelligence_pipeline,
            job=job.model_copy(deep=True),
        )
        worker.moveToThread(thread)
        thread.job_id = job.id  # type: ignore[attr-defined]

        thread.started.connect(worker.run)
        worker.stage_completed.connect(self._handle_automation_stage_completed)
        worker.finished.connect(self._handle_automation_finished)
        worker.failed.connect(self._handle_automation_failed)
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(self._handle_automation_thread_finished)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)

        self._automation_threads[job.id] = (thread, worker)
        self._automation_job_ids.add(job.id)
        self._automation_busy_tokens[job.id] = begin_busy(
            "Working: running the content stages..."
        )
        self._automation_progress[job.id] = (
            "Running - each stage is saved as soon as it finishes."
        )

        self._on_change()

        thread.start()

    def _handle_automation_stage_completed(self, snapshot: object, stage: str) -> None:
        worker = self.sender()

        if not isinstance(worker, _AutomationWorker) or not isinstance(
            snapshot, VideoJob
        ):
            return

        # Saved NOW, not at the end: a stage that finished and was paid for
        # must survive the window freezing, closing or crashing before the run
        # completes.
        self._job_store.add(snapshot)

        self._automation_progress[worker.job_id] = (
            f"Finished {_stage_words(stage)} - saved. Running..."
        )

        label = self._automation_progress_label

        if label is not None and worker.job_id == self._job_id:
            try:
                label.setText(self._automation_progress[worker.job_id])
            except RuntimeError:  # the card was rebuilt and the label deleted
                self._automation_progress_label = None

    def _handle_automation_finished(self) -> None:
        worker = self.sender()

        if not isinstance(worker, _AutomationWorker):
            return

        job_id = worker.job_id
        self._automation_job_ids.discard(job_id)
        end_busy(self._automation_busy_tokens.pop(job_id, 0))
        self._automation_progress.pop(job_id, None)
        self._job_store.add(worker.job)
        notify_success("Content stages finished")

        if job_id == self._job_id:
            self._on_change()

    def _handle_automation_failed(self, message: str) -> None:
        worker = self.sender()

        if not isinstance(worker, _AutomationWorker):
            return

        job_id = worker.job_id
        self._automation_job_ids.discard(job_id)
        end_busy(self._automation_busy_tokens.pop(job_id, 0))
        self._automation_progress.pop(job_id, None)

        # Whatever the run finished before failing is kept: the failed job is the
        # worker's own copy, which already holds every completed stage.
        job = worker.job
        job.errors.append(f"Automation stopped: {message}")
        self._job_store.add(job)

        if job_id == self._job_id:
            show_recoverable_error(
                self,
                "Automation stopped",
                f"{message}\n\nEvery stage that finished before this was saved.",
                on_retry=self._handle_run_automation,
            )
            self._on_change()

    def _handle_automation_thread_finished(self) -> None:
        thread = self.sender()
        job_id = getattr(thread, "job_id", None)

        if job_id is not None:
            self._automation_threads.pop(job_id, None)

    def has_pending_automation(self) -> bool:
        return any(
            not thread.isFinished()
            for thread, _ in [
                *self._automation_threads.values(),
                *self._stage_threads.values(),
            ]
        )

    def wait_for_pending_automation(self, *, timeout_ms: int) -> bool:
        """Wait (keeping the window responsive) for a running automation to end -
        used when the window is closing, so a still-running QThread is never torn
        down underneath Qt (the same crash the render guard prevents)."""

        from PySide6.QtCore import QCoreApplication

        waited = 0

        while self.has_pending_automation() and waited < timeout_ms:
            QCoreApplication.processEvents()
            QThread.msleep(50)
            waited += 50

        return not self.has_pending_automation()

    def _build_production_handoff_card(self, job: VideoJob) -> None:
        """
        Post-Script-Approval Production Plan, Phase 0: "After final
        approval, show 'Script locked for production' rather than a
        separate manual Plan Clips requirement" / "If downstream build
        fails, show Retry Production Handoff without forcing another
        script approval." Only shown once locking is even possible
        (i.e. a script exists) - a brand-new project with nothing
        produced yet has nothing to hand off.
        """

        if job.generated_script is None:
            return

        frame, layout = card("Production handoff", icon_name="clapper")

        status = self._content_intelligence_pipeline.compute_production_handoff_status(
            job
        )

        state_role = {
            ProductionHandoffState.BLOCKED: "warning",
            ProductionHandoffState.LOCKED: None,
            ProductionHandoffState.BUILDING_PACKAGE: "warning",
            ProductionHandoffState.PACKAGE_READY: "success",
        }[status.state]

        state_text = {
            ProductionHandoffState.BLOCKED: status.blocked_reason
            or "Blocked - no script lock exists yet.",
            ProductionHandoffState.LOCKED: (
                "Script locked for production. Scenes have not been " "planned yet."
            ),
            ProductionHandoffState.BUILDING_PACKAGE: (
                "The script changed since scenes were last planned - "
                "the production package needs rebuilding."
            ),
            ProductionHandoffState.PACKAGE_READY: (
                "Production package is ready - scenes are planned and "
                "match the current script lock."
            ),
        }[status.state]

        if state_role is None:
            layout.addWidget(small_muted(state_text))
        else:
            layout.addWidget(status_label(state_text, role=state_role))

        if status.state in (
            ProductionHandoffState.LOCKED,
            ProductionHandoffState.BUILDING_PACKAGE,
        ):
            retry_button = button(
                (
                    "Retry production handoff"
                    if job.scenes
                    else "Build production package"
                ),
                variant="primary",
            )
            retry_button.clicked.connect(
                lambda: self._handle_run_ci_stage("scene_planning")
            )
            layout.addWidget(retry_button, alignment=_LEFT)

        if job.script_lock is not None:
            layout.addWidget(separator())
            self._render_project_look_section(layout, job)

            layout.addWidget(separator())
            self._render_production_semantic_brief_section(layout, job)

        if job.script_lock is not None and job.scenes and job.continuity_bible:
            layout.addWidget(separator())
            self._render_visual_continuity_section(layout, job)

        if job.script_lock is not None and job.visual_continuity_bible is not None:
            layout.addWidget(separator())
            self._render_shot_planning_section(layout, job)

        if job.script_lock is not None and job.cinematic_shot_plan is not None:
            layout.addWidget(separator())
            self._render_cinematic_prompt_section(layout, job)

        if job.scenes:
            layout.addWidget(separator())
            self._render_clip_materialization_section(layout, job)

        self._layout.addWidget(frame)

    def _render_style_brief_box(self, layout: QVBoxLayout, job: VideoJob) -> None:
        """The series style brief: pasted once, told to every visual step as binding."""

        layout.addWidget(badge("Style brief"))
        layout.addWidget(
            small_muted(
                "Paste the series' visual style here once: the look, locked sets, a recurring "
                "character, colour rules, how flashbacks differ. Every step that writes visuals "
                "(look guide, shot plan, scene text, Claude-written visuals) is told it as binding. "
                "It is not part of the script and is never spoken. Rebuild the steps after changing it."
            )
        )
        editor = QTextEdit()
        editor.setAcceptRichText(False)
        editor.setPlainText(job.style_brief)
        editor.setPlaceholderText("VISUAL STYLE ... (up to 6,000 characters)")
        editor.setFixedHeight(150)
        self._style_brief_editor = editor
        layout.addWidget(editor)
        save = button("Save style brief", variant="primary")
        save.clicked.connect(self._handle_save_style_brief)
        layout.addWidget(save)

        if self._style_brief_message:
            layout.addWidget(small_muted(self._style_brief_message))

    def _handle_save_style_brief(self) -> None:
        job = self._current_job()
        editor = self._style_brief_editor

        if job is None or editor is None:
            return

        text = editor.toPlainText()
        pipeline = self._content_intelligence_pipeline

        def done() -> None:
            self._style_brief_message = (
                "Saved. Rebuild the look guide and the scene visuals to apply it."
                if text.strip()
                else "Style brief cleared."
            )

        self._run_stage(
            job,
            lambda target: pipeline.set_style_brief(target, text),
            label="saving the style brief",
            failure="Could not save the style brief",
            on_done=done,
        )

    def _render_project_look_section(self, layout: QVBoxLayout, job: VideoJob) -> None:
        """
        The video-wide style and world - setting, buildings, climate, lighting, colour
        palette, camera feel, background sound - written once and repeated word for word
        in every scene's prompt. Without it each scene
        is lit by its own vague phrase ("Soft, natural daylight" / "Natural daylight")
        and the clips drift apart (live, 2026-10-06: overcast, muted scene 1 next to a
        sunny, saturated scene 2).
        """

        look = job.project_look or ProjectLook()

        self._ensure_look_suggestions(job)

        self._render_style_brief_box(layout, job)

        layout.addWidget(badge("Project look"))
        layout.addWidget(
            small_muted(
                "The style of the whole video, repeated word for word in every "
                "scene's prompt so the clips match. Leave a field empty to leave "
                "that to each scene. A scene that is truly at night keeps its own "
                "lighting line - this is the look the video is graded in."
            )
        )

        form = QFormLayout()
        form.setSpacing(6)
        inputs: dict[str, QLineEdit] = {}

        for key, label, placeholder, value in (
            (
                "art_style",
                "Art style",
                "e.g. hand-inked anime illustration, heavy linework, never photorealistic",
                look.art_style,
            ),
            (
                "setting",
                "Setting",
                "where and when it is set - only if your script says (optional)",
                look.setting,
            ),
            (
                "architecture",
                "Buildings and materials",
                "e.g. thatched mud-brick huts, red earth walls (optional)",
                look.architecture,
            ),
            (
                "climate",
                "Climate and plants",
                "e.g. humid highland, banana trees, mist (optional)",
                look.climate,
            ),
            (
                "lighting",
                "Lighting",
                "e.g. overcast soft daylight, no harsh shadows",
                look.lighting,
            ),
            (
                "color_palette",
                "Colour palette",
                "e.g. muted, desaturated documentary colours",
                look.color_palette,
            ),
            (
                "camera_feel",
                "Camera feel",
                "e.g. handheld documentary realism, shallow depth of field",
                look.camera_feel,
            ),
            (
                "sound",
                "Background sound",
                "e.g. wind and distant birds, no music (optional)",
                look.sound,
            ),
        ):
            field = QLineEdit()
            field.setText(value)
            field.setPlaceholderText(placeholder)
            field.setMaxLength(
                300 if key in ("setting", "architecture", "climate", "sound") else 200
            )
            inputs[key] = field
            form.addRow(label, field)

        self._project_look_inputs = inputs
        self._render_look_suggestions(layout, job)
        layout.addLayout(form)

        save_button = button("Save project look", variant="primary")
        save_button.clicked.connect(self._handle_save_project_look)
        layout.addWidget(save_button, alignment=_LEFT)

        # New projects get this drafted by themselves while the continuity bible is made;
        # the button is for a project whose bible predates that, or to fill what is empty.
        draft_button = button("Draft the empty fields from my script", variant="ghost")
        draft_button.clicked.connect(self._handle_draft_style_sheet)
        layout.addWidget(draft_button, alignment=_LEFT)

    def _handle_draft_style_sheet(self) -> None:
        job = self._current_job()

        if job is None:
            return

        def runner(target: VideoJob) -> VideoJob:
            self._content_intelligence_pipeline.run_style_sheet(target)
            # The look is repeated in every compiled prompt.
            self._recompile_prompts_if_present(target)

            return target

        self._run_stage(
            job,
            runner,
            label="project style sheet",
            failure="Could not draft the project style sheet",
            retry=self._handle_draft_style_sheet,
        )

    def _handle_save_project_look(self) -> None:
        job = self._current_job()

        if job is None or not self._project_look_inputs:
            return

        self._apply_project_look(
            job,
            {key: field.text() for key, field in self._project_look_inputs.items()},
        )

    def _apply_project_look(self, job: VideoJob, values: dict[str, str]) -> None:
        """Save the look on the project, then rebuild the compiled prompts so every
        scene carries it. Recompiling is deterministic (no Claude call), so it is
        quick and free."""

        # A key the caller does not give keeps what the project already has (a suggested
        # look carries only lighting, colour and camera; it must not blank the setting).
        current = job.project_look or ProjectLook()

        try:
            look = ProjectLook(
                **{
                    key: values.get(key, getattr(current, key))
                    for key in (
                        "art_style",
                        "lighting",
                        "color_palette",
                        "camera_feel",
                        "setting",
                        "architecture",
                        "climate",
                        "sound",
                    )
                }
            )
        except ValueError as error:
            self._record_error(job, f"The project look could not be saved: {error}")

            return

        job.project_look = None if look.is_empty else look

        if job.cinematic_prompt_package is None:
            # Nothing compiled yet - the look is picked up when prompts are compiled.
            self._on_change()

            return

        self._run_stage(
            job,
            self._content_intelligence_pipeline.run_cinematic_prompt_compilation,
            label="cinematic prompts",
            failure="Could not recompile the prompts with the new look",
            retry=lambda: self._apply_project_look(job, values),
        )

    def _render_production_semantic_brief_section(
        self, layout: QVBoxLayout, job: VideoJob
    ) -> None:
        """
        Post-Script-Approval Production Plan, Phase 1: "Production
        Directives tab/inspector" - time range, beat, and visual/
        voice/music/SFX/edit/transition intent per segment. Lives
        inside the Production Handoff card rather than a separate one
        (this plan's own wording calls it a "tab/inspector," not a
        standalone screen), gated on a script lock existing since the
        brief's own primary input is the lock, not just the script.
        """

        brief = job.production_semantic_brief

        if brief is None:
            layout.addWidget(small_muted("No production directives generated yet."))
            generate_button = button(
                "Generate production directives", variant="primary"
            )
            generate_button.clicked.connect(
                self._handle_generate_production_semantic_brief
            )
            layout.addWidget(generate_button, alignment=_LEFT)

            return

        is_stale = job.script_lock is not None and (
            brief.script_lock_hash != job.script_lock.script_content_hash
        )

        layout.addWidget(
            badge(f"Production directives · {len(brief.segments)} segment(s)")
        )

        if is_stale:
            layout.addWidget(
                status_label(
                    "Stale - the script was re-locked since these directives "
                    "were generated.",
                    role="warning",
                )
            )

        for segment in brief.segments:
            layout.addWidget(
                small_muted(
                    f"{segment.start_seconds:.0f}s-{segment.end_seconds:.0f}s "
                    f"({segment.beat_type}): {segment.visual_intent} "
                    f"{segment.voice_intent} {segment.music_intent}"
                )
            )

        regenerate_button = button("Regenerate production directives", variant="ghost")
        regenerate_button.clicked.connect(
            self._handle_generate_production_semantic_brief
        )
        layout.addWidget(regenerate_button, alignment=_LEFT)

    def _handle_generate_production_semantic_brief(self) -> None:
        job = self._current_job()

        if job is None:
            return

        self._run_stage(
            job,
            self._content_intelligence_pipeline.run_production_semantic_brief,
            label="production directives",
            failure="Could not generate production directives",
            retry=self._handle_generate_production_semantic_brief,
        )

    def _render_visual_continuity_section(
        self, layout: QVBoxLayout, job: VideoJob
    ) -> None:
        """
        Post-Script-Approval Production Plan, Phase 2: "Optional Bible
        view lists identities, canonical descriptions and references"
        / "Highlight state changes and blocked contradictions." Lives
        alongside the Production Directives section in the same
        Production Handoff card - both are read-only inspectors over
        post-lock production artifacts, not separate workflow stages.
        """

        bible = job.visual_continuity_bible

        if bible is None:
            layout.addWidget(small_muted("No visual continuity bible generated yet."))
            generate_button = button(
                "Generate visual continuity bible", variant="primary"
            )
            generate_button.clicked.connect(self._handle_generate_visual_continuity)
            layout.addWidget(generate_button, alignment=_LEFT)

            return

        layout.addWidget(
            badge(
                f"Visual continuity · {len(bible.identities)} identit(ies) · "
                f"{len(bible.clip_entries)} clip entr(ies)"
            )
        )

        validation = (
            self._content_intelligence_pipeline.compute_visual_continuity_validation(
                job
            )
        )

        if validation is not None and not validation.is_consistent:
            layout.addWidget(
                status_label(
                    f"{len(validation.conflicts)} continuity conflict(s) found - "
                    "see below.",
                    role="warning",
                )
            )
            for conflict in validation.conflicts:
                layout.addWidget(
                    small_muted(f"Scene {conflict.scene_number}: {conflict.detail}")
                )
        elif validation is not None:
            layout.addWidget(
                status_label("No continuity conflicts detected.", role="success")
            )

        pictured = sum(
            1 for identity in bible.identities if identity.reference_asset_ids
        )
        layout.addWidget(
            small_muted(
                f"{len(bible.identities)} characters and places, {pictured} with a reference "
                "picture. Their descriptions, scenes, pictures, suggestions and the form to add "
                "more are in the Characters and places tab."
            )
        )
        open_button = button("Open Characters and places", variant="ghost")
        open_button.clicked.connect(self._handle_open_characters_and_places)
        layout.addWidget(open_button, alignment=_LEFT)

        regenerate_button = button(
            "Regenerate visual continuity bible", variant="ghost"
        )
        regenerate_button.clicked.connect(self._handle_generate_visual_continuity)
        layout.addWidget(regenerate_button, alignment=_LEFT)

    def _handle_open_characters_and_places(self) -> None:
        index = next(
            i for i, (key, _label) in enumerate(_CI_STAGES) if key == "references"
        )
        self._handle_select_ci_stage(index)

    def _render_generated_identities(
        self, layout: QVBoxLayout, job: VideoJob, bible: VisualContinuityBible
    ) -> None:
        """The characters and places the generated bible found: description, scenes, reference."""

        for identity in bible.identities:
            if identity.is_manual:
                continue

            layout.addWidget(
                small_muted(
                    f"{identity.entity_type.value.title()}: {identity.name} - "
                    f"{identity.canonical_description}"
                )
            )
            scene_numbers = self._recurring_identity_service.scenes_of(
                job, identity.name
            )
            layout.addLayout(self._reference_status_row(job, identity, scene_numbers))

            if len(scene_numbers) < 2 or job.reference_mode == ReferenceMode.MANUAL:
                # A reference keeps a look the same ACROSS scenes; with one scene
                # there is nothing for it to help. In manual mode pictures are managed
                # in the References tab instead.
                continue

            frame_row = QHBoxLayout()
            frame_button = button("Choose a reference frame", variant="ghost")
            self._gate_frame_button(frame_button, job, identity.name)
            frame_button.clicked.connect(
                lambda _checked=False, n=identity.name: self._handle_choose_frame(n)
            )
            frame_row.addWidget(frame_button)
            frame_row.addStretch()
            layout.addLayout(frame_row)

    def _render_recurring_identities_section(
        self,
        layout: QVBoxLayout,
        job: VideoJob,
        *,
        show_identity_list: bool = True,
    ) -> None:
        """
        Characters and places the operator names by hand: the generated bible can
        miss someone (live, 2026-10-07: Lake Nyos found one identity, so scenes 1-11
        had no reference and drifted). Each one's description goes into the prompts
        of the scenes it is marked in, and its reference picture is taken from the
        generated footage by the same selection code as every other reference.
        """

        bible = bible_in_use(job)
        assert bible is not None
        service = self._recurring_identity_service

        layout.addWidget(badge("Your characters and places"))
        layout.addWidget(
            small_muted(
                "Add a recurring character or place the generated bible missed. Its "
                "description is repeated in every scene you mark, and its reference "
                "picture is taken from the generated clips of those scenes. "
                "Regenerating the bible keeps what you add here."
            )
        )

        for identity in bible.identities if show_identity_list else []:
            if not identity.is_manual:
                continue

            scene_numbers = service.scenes_of(job, identity.name)
            extras = "".join(
                f"  |  {label}: {value}"
                for label, value in (
                    ("Outfit", identity.outfit),
                    ("Voice", identity.voice),
                )
                if value
            )
            layout.addWidget(
                small_muted(
                    f"{identity.entity_type.value.title()}: {identity.name} - "
                    f"{identity.canonical_description}{extras}"
                )
            )
            layout.addLayout(self._reference_status_row(job, identity, scene_numbers))

            row = QHBoxLayout()
            edit_button = button("Edit", variant="ghost")
            edit_button.clicked.connect(
                lambda _checked=False, n=identity.name: self._handle_edit_identity(n)
            )
            repick_button = button("Pick reference again", variant="ghost")
            repick_button.clicked.connect(
                lambda _checked=False, n=identity.name: self._handle_repick_reference(n)
            )
            choose_button = button("Choose another frame", variant="ghost")
            self._gate_frame_button(choose_button, job, identity.name)
            choose_button.clicked.connect(
                lambda _checked=False, n=identity.name: self._handle_choose_frame(n)
            )
            # One scene only: a reference has nothing to keep consistent.
            choose_button.setVisible(
                len(scene_numbers) >= 2 and job.reference_mode != ReferenceMode.MANUAL
            )
            remove_button = button("Remove", variant="ghost")
            remove_button.clicked.connect(
                lambda _checked=False, n=identity.name: self._handle_remove_identity(n)
            )
            row.addWidget(edit_button)
            repick_button.setVisible(job.reference_mode != ReferenceMode.MANUAL)
            row.addWidget(repick_button)
            upload_button = button("Upload a picture", variant="ghost")
            upload_button.clicked.connect(
                lambda _checked=False, n=identity.name: (
                    self._handle_upload_identity_picture(n)
                )
            )
            row.addWidget(choose_button)
            row.addWidget(upload_button)
            row.addWidget(remove_button)
            row.addStretch()
            layout.addLayout(row)

        self._render_identity_suggestions(layout, job)
        self._render_story_treatment(layout, job)

        editing = self._editing_identity_name

        layout.addWidget(
            small_muted(f"Editing {editing}." if editing else "Or add one yourself:")
        )

        form = QFormLayout()
        form.setSpacing(6)

        name_field = QLineEdit(self._recurring_form["name"])
        name_field.setPlaceholderText("e.g. Grandmother, or The kitchen")
        name_field.setMaxLength(60)
        name_field.textChanged.connect(
            lambda text: self._recurring_form.__setitem__("name", text)
        )
        form.addRow("Name", name_field)

        kind_field = QComboBox()
        kind_field.addItem("Character (a person)", "person")
        kind_field.addItem("Place", "location")
        kind_field.setCurrentIndex(0 if self._recurring_form["kind"] == "person" else 1)
        kind_field.setEnabled(editing is None)
        kind_field.currentIndexChanged.connect(
            lambda _index, box=kind_field: self._recurring_form.__setitem__(
                "kind", str(box.currentData())
            )
        )
        form.addRow("Kind", kind_field)

        description_field = QLineEdit(self._recurring_form["description"])
        description_field.setPlaceholderText(
            "What it looks like - repeated word for word in each scene"
        )
        description_field.setMaxLength(1200)
        description_field.textChanged.connect(
            lambda text: self._recurring_form.__setitem__("description", text)
        )
        form.addRow("Description", description_field)

        outfit_field = QLineEdit(self._recurring_form.get("outfit", ""))
        outfit_field.setPlaceholderText(
            "A character's clothes - repeated word for word (optional)"
        )
        outfit_field.setMaxLength(400)
        outfit_field.textChanged.connect(
            lambda text: self._recurring_form.__setitem__("outfit", text)
        )
        form.addRow("Outfit", outfit_field)

        voice_field = QLineEdit(self._recurring_form.get("voice", ""))
        voice_field.setPlaceholderText(
            "A character's voice in words: age, pitch, tone, accent (optional)"
        )
        voice_field.setMaxLength(500)
        voice_field.textChanged.connect(
            lambda text: self._recurring_form.__setitem__("voice", text)
        )
        form.addRow("Voice", voice_field)

        scenes_field = QLineEdit(self._recurring_form["scenes"])
        scenes_field.setPlaceholderText("Scenes it appears in, e.g. 1-11, 14")
        scenes_field.textChanged.connect(
            lambda text: self._recurring_form.__setitem__("scenes", text)
        )
        form.addRow("Scenes", scenes_field)

        layout.addLayout(form)

        row = QHBoxLayout()
        save_button = button(
            "Save changes" if editing else "Add to the video", variant="primary"
        )
        save_button.clicked.connect(self._handle_save_identity)
        row.addWidget(save_button)

        if editing:
            cancel_button = button("Cancel", variant="ghost")
            cancel_button.clicked.connect(self._handle_cancel_identity_edit)
            row.addWidget(cancel_button)

        row.addStretch()
        layout.addLayout(row)

    # ---------------------------------------------------- suggestions (look)

    def _ensure_look_suggestions(self, job: VideoJob) -> None:
        """The genre's ready-made looks are proposed the first time the section is
        shown (free, no Claude call), so the operator never faces blank fields."""

        if job.look_suggestions:
            return

        job.look_suggestions = self._look_suggestion_service.genre_suggestions(job)
        self._job_store.add(job)

    def _render_look_suggestions(self, layout: QVBoxLayout, job: VideoJob) -> None:
        pending = [
            s for s in job.look_suggestions if s.status == SuggestionStatus.PENDING
        ]

        layout.addWidget(
            small_muted(
                "Suggested looks - press Use to fill and save one, or Discard the ones "
                "you do not want."
                if pending
                else "No more suggested looks."
            )
        )

        for suggestion in pending:
            layout.addWidget(badge(suggestion.label))
            layout.addWidget(
                small_muted(
                    f"Lighting: {suggestion.lighting}  |  Colour palette: "
                    f"{suggestion.color_palette}  |  Camera feel: {suggestion.camera_feel}"
                )
            )
            row = QHBoxLayout()
            use_button = button("Use this look", variant="primary")
            use_button.clicked.connect(
                lambda _checked=False, i=suggestion.id: self._handle_use_look(i)
            )
            discard_button = button("Discard", variant="ghost")
            discard_button.clicked.connect(
                lambda _checked=False, i=suggestion.id: self._handle_discard_look(i)
            )
            row.addWidget(use_button)
            row.addWidget(discard_button)
            row.addStretch()
            layout.addLayout(row)

        measure_button = button("Suggest a look from my clips", variant="ghost")
        measure_button.clicked.connect(self._handle_suggest_look_from_clips)
        layout.addWidget(measure_button, alignment=_LEFT)

    def _handle_use_look(self, suggestion_id: UUID) -> None:
        job = self._current_job()

        if job is None:
            return

        suggestion = next(
            (s for s in job.look_suggestions if s.id == suggestion_id), None
        )

        if suggestion is None:
            return

        suggestion.status = SuggestionStatus.ACCEPTED
        self._apply_project_look(
            job,
            {
                "lighting": suggestion.lighting,
                "color_palette": suggestion.color_palette,
                "camera_feel": suggestion.camera_feel,
            },
        )

    def _handle_discard_look(self, suggestion_id: UUID) -> None:
        job = self._current_job()

        if job is None:
            return

        for suggestion in job.look_suggestions:
            if suggestion.id == suggestion_id:
                suggestion.status = SuggestionStatus.DISCARDED

        self._job_store.add(job)
        self._on_change()

    def _handle_suggest_look_from_clips(self) -> None:
        job = self._current_job()

        if job is None:
            return

        service = self._look_suggestion_service

        def runner(target: VideoJob) -> VideoJob:
            fresh = service.clips_suggestion(target)

            if fresh is None:
                raise ValueError(
                    "There are no generated clips to measure yet - generate a few "
                    "clips first."
                )

            if fresh.key in {s.key for s in target.look_suggestions}:
                raise ValueError("The look of your clips is already in the list.")

            target.look_suggestions.insert(0, fresh)

            return target

        self._run_stage(
            job,
            runner,
            label="looks from your clips",
            failure="Could not suggest a look from your clips",
        )

    # ------------------------------------------- suggestions (characters, places)

    def _render_identity_suggestions(self, layout: QVBoxLayout, job: VideoJob) -> None:
        pending = [
            s for s in job.identity_suggestions if s.status == SuggestionStatus.PENDING
        ]

        layout.addWidget(
            small_muted(
                "Suggested characters and places found in your script - Accept to add "
                "one, Edit to change it first, or Discard."
                if pending
                else "No suggested characters or places right now."
            )
        )

        for suggestion in pending:
            scenes = format_scene_numbers(suggestion.scene_numbers)
            layout.addWidget(
                small_muted(
                    f"{suggestion.kind.value.title()}: {suggestion.name} - "
                    f"{suggestion.description}  |  Scenes: {scenes}"
                )
            )
            row = QHBoxLayout()
            accept_button = button("Accept", variant="primary")
            accept_button.clicked.connect(
                lambda _checked=False, i=suggestion.id: (
                    self._handle_accept_identity_suggestion(i)
                )
            )
            edit_button = button("Edit first", variant="ghost")
            edit_button.clicked.connect(
                lambda _checked=False, i=suggestion.id: (
                    self._handle_edit_identity_suggestion(i)
                )
            )
            discard_button = button("Discard", variant="ghost")
            discard_button.clicked.connect(
                lambda _checked=False, i=suggestion.id: (
                    self._handle_discard_identity_suggestion(i)
                )
            )
            row.addWidget(accept_button)
            row.addWidget(edit_button)
            row.addWidget(discard_button)
            row.addStretch()
            layout.addLayout(row)

        suggest_button = button("Suggest characters and places", variant="ghost")
        suggest_button.clicked.connect(self._handle_suggest_identities)
        layout.addWidget(suggest_button, alignment=_LEFT)

        if job.character_oriented:
            sheets_button = button(
                "Draft appearance, outfit and voice from my script", variant="ghost"
            )
            sheets_button.clicked.connect(self._handle_draft_character_sheets)
            layout.addWidget(sheets_button, alignment=_LEFT)

    # ------------------------------------------------ story treatment (opening image)

    def _render_story_treatment(self, layout: QVBoxLayout, job: VideoJob) -> None:
        """How the video opens, proposed for the operator to accept. The recurring presence
        it proposes appears above as an ordinary suggested character."""

        treatment = job.story_treatment

        if treatment is not None and treatment.hook_status == SuggestionStatus.ACCEPTED:
            layout.addWidget(
                small_muted(f"Opening image (accepted): {treatment.hook_visual}")
            )

            return

        if treatment is not None and treatment.hook_status == SuggestionStatus.PENDING:
            layout.addWidget(
                small_muted(f"Proposed opening image: {treatment.hook_visual}")
            )
            row = QHBoxLayout()
            accept_button = button("Accept opening image", variant="primary")
            accept_button.clicked.connect(self._handle_accept_story_hook)
            discard_button = button("Discard", variant="ghost")
            discard_button.clicked.connect(self._handle_discard_story_hook)
            row.addWidget(accept_button)
            row.addWidget(discard_button)
            row.addStretch()
            layout.addLayout(row)

            return

        layout.addWidget(
            small_muted(
                "Optional: let Claude propose what the video opens on and one person or "
                "place that recurs as a brief glimpse. Nothing is applied until you accept."
            )
        )
        propose_button = button(
            "Suggest an opening and a recurring presence", variant="ghost"
        )
        propose_button.clicked.connect(self._handle_suggest_story_treatment)
        layout.addWidget(propose_button, alignment=_LEFT)

    def _handle_suggest_story_treatment(self) -> None:
        job = self._current_job()

        if job is None:
            return

        self._run_stage(
            job,
            self._content_intelligence_pipeline.run_story_treatment,
            label="proposing an opening and a recurring presence",
            failure="Could not propose a treatment",
            retry=self._handle_suggest_story_treatment,
        )

    def _handle_accept_story_hook(self) -> None:
        job = self._current_job()

        if job is None:
            return

        self._run_stage(
            job,
            self._content_intelligence_pipeline.accept_story_hook,
            label="writing the opening scene around the accepted image",
            failure="Could not apply the opening image",
            retry=self._handle_accept_story_hook,
        )

    def _handle_discard_story_hook(self) -> None:
        job = self._current_job()

        if job is None or job.story_treatment is None:
            return

        job.story_treatment.hook_status = SuggestionStatus.DISCARDED
        self._job_store.add(job)
        self._on_change()

    def _identity_suggestion(self, suggestion_id: UUID) -> IdentitySuggestion | None:
        job = self._current_job()

        if job is None:
            return None

        return next(
            (s for s in job.identity_suggestions if s.id == suggestion_id), None
        )

    def _fill_form_from_suggestion(self, suggestion_id: UUID) -> bool:
        suggestion = self._identity_suggestion(suggestion_id)

        if suggestion is None:
            return False

        self._editing_identity_name = None
        self._form_suggestion_id = suggestion_id
        self._recurring_form = {
            "name": suggestion.name,
            "kind": (
                "person"
                if suggestion.kind == CanonicalEntityType.PERSON
                else "location"
            ),
            "description": suggestion.description,
            "scenes": format_scene_numbers(suggestion.scene_numbers),
            "outfit": "",
            "voice": "",
        }

        return True

    def _handle_accept_identity_suggestion(self, suggestion_id: UUID) -> None:
        if self._fill_form_from_suggestion(suggestion_id):
            self._handle_save_identity()

    def _handle_edit_identity_suggestion(self, suggestion_id: UUID) -> None:
        job = self._current_job()

        if job is not None and self._fill_form_from_suggestion(suggestion_id):
            self.refresh(job)

    def _handle_discard_identity_suggestion(self, suggestion_id: UUID) -> None:
        job = self._current_job()

        if job is None:
            return

        for suggestion in job.identity_suggestions:
            if suggestion.id == suggestion_id:
                suggestion.status = SuggestionStatus.DISCARDED

        self._job_store.add(job)
        self._on_change()

    def _handle_suggest_identities(self) -> None:
        job = self._current_job()

        if job is None:
            return

        def runner(target: VideoJob) -> VideoJob:
            self._content_intelligence_pipeline.run_identity_suggestions(target)
            # Places the step adds by itself change the compiled prompts.
            self._recompile_prompts_if_present(target)

            return target

        self._run_stage(
            job,
            runner,
            label="suggesting characters and places",
            failure="Could not suggest characters and places",
            retry=self._handle_suggest_identities,
        )

    def _handle_draft_character_sheets(self) -> None:
        """Draft appearance, outfit and voice for every speaking character (one call), filling
        only what is still empty. New projects get this inside the visual-continuity step;
        this is for older ones or to fill what was left empty."""

        job = self._current_job()

        if job is None:
            return

        def runner(target: VideoJob) -> VideoJob:
            self._content_intelligence_pipeline.run_character_sheets(target)
            self._recompile_prompts_if_present(target)

            return target

        self._run_stage(
            job,
            runner,
            label="character sheets",
            failure="Could not draft the character sheets",
            retry=self._handle_draft_character_sheets,
        )

    def _handle_upload_identity_picture(self, name: str) -> None:
        """Use a picture the operator chooses (a cast photo, an illustration) as this
        character's or place's reference instead of a frame from a generated clip."""

        job = self._current_job()

        if job is None:
            return

        file_path, _filter = QFileDialog.getOpenFileName(
            self,
            f"Choose a picture of {name}",
            "",
            "Pictures (*.png *.jpg *.jpeg *.webp)",
        )

        if not file_path:
            return

        service = self._recurring_identity_service

        def runner(target: VideoJob) -> VideoJob:
            service.set_reference_from_file(target, name, file_path)
            self._recompile_prompts_if_present(target)

            return target

        self._run_stage(
            job,
            runner,
            label=f"picture for {name}",
            failure=f"Could not use that picture for {name}",
        )

    def _reset_recurring_form(self) -> None:
        self._recurring_form = {
            "name": "",
            "kind": "person",
            "description": "",
            "scenes": "",
            "outfit": "",
            "voice": "",
        }
        self._editing_identity_name = None
        self._form_suggestion_id = None

    def _handle_edit_identity(self, name: str) -> None:
        job = self._current_job()

        if job is None or job.visual_continuity_bible is None:
            return

        identity = next(
            (i for i in job.visual_continuity_bible.identities if i.name == name),
            None,
        )

        if identity is None or not identity.is_manual:
            return

        self._editing_identity_name = name
        self._recurring_form = {
            "name": identity.name,
            "kind": (
                "person"
                if identity.entity_type == CanonicalEntityType.PERSON
                else "location"
            ),
            "description": identity.canonical_description,
            "scenes": format_scene_numbers(
                self._recurring_identity_service.scenes_of(job, name)
            ),
            "outfit": identity.outfit,
            "voice": identity.voice,
        }
        self.refresh(job)

    def _handle_cancel_identity_edit(self) -> None:
        job = self._current_job()
        self._reset_recurring_form()

        if job is not None:
            self.refresh(job)

    def _handle_save_identity(self) -> None:
        job = self._current_job()

        if job is None:
            return

        form = dict(self._recurring_form)
        editing = self._editing_identity_name
        suggestion_id = self._form_suggestion_id
        service = self._recurring_identity_service

        try:
            cleaned_name, _description, _scenes = service.validate(
                job,
                name=form["name"],
                description=form["description"],
                scene_text=form["scenes"],
                existing_name=editing,
            )
        except ValueError as error:
            self._record_error(job, f"Could not save: {error}")

            return

        kind = (
            CanonicalEntityType.PERSON
            if form["kind"] == "person"
            else CanonicalEntityType.LOCATION
        )

        def runner(target: VideoJob) -> VideoJob:
            if editing is None:
                service.add(
                    target,
                    name=form["name"],
                    kind=kind,
                    description=form["description"],
                    scene_text=form["scenes"],
                    outfit=form.get("outfit", ""),
                    voice=form.get("voice", ""),
                )
            else:
                service.update(
                    target,
                    editing,
                    new_name=form["name"],
                    description=form["description"],
                    scene_text=form["scenes"],
                    outfit=form.get("outfit", ""),
                    voice=form.get("voice", ""),
                )

            for suggestion in target.identity_suggestions:
                if (
                    suggestion.id == suggestion_id
                    or suggestion.key == cleaned_name.lower()
                ):
                    suggestion.status = SuggestionStatus.ACCEPTED

            service.fill_reference(target, cleaned_name)
            self._recompile_prompts_if_present(target)

            return target

        self._reset_recurring_form()
        self._run_stage(
            job,
            runner,
            label="characters and places",
            failure="Could not save the character or place",
            retry=self._handle_save_identity,
        )

    def _handle_remove_identity(self, name: str) -> None:
        job = self._current_job()

        if job is None:
            return

        service = self._recurring_identity_service

        def runner(target: VideoJob) -> VideoJob:
            service.remove(target, name)
            self._recompile_prompts_if_present(target)

            return target

        if self._editing_identity_name == name:
            self._reset_recurring_form()

        self._run_stage(
            job,
            runner,
            label="characters and places",
            failure=f"Could not remove {name}",
        )

    def _handle_repick_reference(self, name: str) -> None:
        job = self._current_job()

        if job is None:
            return

        service = self._recurring_identity_service

        def runner(target: VideoJob) -> VideoJob:
            result = service.fill_reference(target, name, replace=True)

            if not result.attached:
                raise ValueError(result.detail)

            return target

        self._run_stage(
            job,
            runner,
            label="reference picture",
            failure=f"Could not pick a reference for {name}",
        )

    def _reference_status_row(
        self,
        job: VideoJob,
        identity: CanonicalEntityIdentity,
        scene_numbers: list[int],
    ) -> QHBoxLayout:
        """One line under a character or place: its scenes, whether it has a reference
        picture, where that came from and who chose it - with the picture itself."""

        status = reference_status(job, identity)
        scenes = format_scene_numbers(scene_numbers) or "none"
        lines = [f"Scenes: {scenes}", status.text]

        if len(scene_numbers) < 2:
            lines.append(
                "Appears in one scene only, so a reference picture cannot help."
                if scene_numbers
                else "Not in any scene yet."
            )

        row_layout = QHBoxLayout()

        if status.image_path is not None:
            picture = QLabel()
            pixmap = QPixmap(status.image_path)

            if not pixmap.isNull():
                picture.setPixmap(
                    pixmap.scaledToWidth(96, Qt.TransformationMode.SmoothTransformation)
                )
                row_layout.addWidget(picture)

        row_layout.addWidget(small_muted("  |  ".join(lines)), stretch=1)

        return row_layout

    def _gate_frame_button(
        self, frame_button: QPushButton, job: VideoJob, name: str
    ) -> None:
        """Frames can only be picked from clips that exist, so without one the button is
        off and says why, instead of failing with an error dialog when pressed."""

        try:
            has_clips = self._recurring_identity_service.has_generated_clips(job, name)
        except ValueError:
            has_clips = False

        if not has_clips:
            frame_button.setEnabled(False)
            frame_button.setToolTip(
                f"No clip has been generated yet for a scene {name} appears in - "
                "generate the clips first, then pick a frame."
            )

    def _handle_choose_frame(self, name: str) -> None:
        """Offer a few frames from the identity's generated clips and let the operator
        pick the one that becomes its reference. Finding them decodes video, so it runs
        off the GUI thread; the picker opens when it is done."""

        job = self._current_job()

        if job is None:
            return

        service = self._recurring_identity_service
        cache_directory = Path("data/reference_candidates") / str(job.id)
        found: list[ReferenceCandidate] = []

        def runner(target: VideoJob) -> VideoJob:
            found[:] = service.candidates(target, name, cache_directory=cache_directory)

            return target

        self._run_stage(
            job,
            runner,
            label=f"finding frames of {name}",
            failure=f"Could not find frames for {name}",
            on_done=lambda: self._show_reference_candidates(name, list(found)),
        )

    def _show_reference_candidates(
        self, name: str, candidates: list[ReferenceCandidate]
    ) -> None:
        if not candidates:
            return

        dialog = ReferenceCandidatesDialog(
            self, identity_name=name, candidates=candidates
        )
        dialog.chosen.connect(
            lambda index: self._handle_use_candidate(name, candidates[index])
        )
        self._candidate_dialog = dialog
        dialog.open()

    def _handle_use_candidate(self, name: str, candidate: ReferenceCandidate) -> None:
        job = self._current_job()

        if job is None:
            return

        service = self._recurring_identity_service

        def runner(target: VideoJob) -> VideoJob:
            service.use_candidate(target, name, candidate)

            return target

        self._run_stage(
            job,
            runner,
            label=f"setting the reference of {name}",
            failure=f"Could not set the reference of {name}",
        )

    def _recompile_prompts_if_present(self, job: VideoJob) -> None:
        """Rebuild the compiled prompts so the change reaches them. Deterministic -
        no Claude call."""

        if job.cinematic_prompt_package is not None:
            self._content_intelligence_pipeline.run_cinematic_prompt_compilation(job)

    def _handle_generate_visual_continuity(self) -> None:
        job = self._current_job()

        if job is None:
            return

        self._run_stage(
            job,
            self._content_intelligence_pipeline.run_visual_continuity,
            label="visual continuity bible",
            failure="Could not generate visual continuity bible",
            retry=self._handle_generate_visual_continuity,
        )

    def _render_shot_planning_section(self, layout: QVBoxLayout, job: VideoJob) -> None:
        """
        Post-Script-Approval Production Plan, Phase 3: "Clip card
        shows clip number/source/duration/shot summary" / "Clip
        inspector shows full shot details plus intra-shot timeline."
        Also lives inside the Production Handoff card alongside
        Production Directives and Visual Continuity - all three are
        read-only inspectors over the same post-lock production
        chain.
        """

        plan = job.cinematic_shot_plan

        if plan is None:
            layout.addWidget(small_muted("No cinematic shot plan generated yet."))
            generate_button = button("Generate cinematic shot plan", variant="primary")
            generate_button.clicked.connect(self._handle_generate_shot_plan)
            layout.addWidget(generate_button, alignment=_LEFT)

            return

        layout.addWidget(badge(f"Cinematic shot plan · {len(plan.shots)} shot(s)"))

        if not plan.has_exactly_one_shot_per_scene:
            layout.addWidget(
                status_label(
                    "Some scenes have more than one shot specification.",
                    role="warning",
                )
            )

        for shot in sorted(plan.shots, key=lambda s: s.scene_number):
            layout.addWidget(
                small_muted(
                    f"Scene {shot.scene_number} ({shot.duration_seconds:.0f}s): "
                    f"{shot.shot_size.value.replace('_', ' ')} · "
                    f"{shot.shot_angle.value.replace('_', ' ')} · "
                    f"{shot.movement.value} - {shot.action}"
                )
            )

        regenerate_button = button("Regenerate cinematic shot plan", variant="ghost")
        regenerate_button.clicked.connect(self._handle_generate_shot_plan)
        layout.addWidget(regenerate_button, alignment=_LEFT)

    def _handle_generate_shot_plan(self) -> None:
        job = self._current_job()

        if job is None:
            return

        self._run_stage(
            job,
            self._content_intelligence_pipeline.run_shot_planning,
            label="cinematic shot plan",
            failure="Could not generate cinematic shot plan",
            retry=self._handle_generate_shot_plan,
        )

    def _render_cinematic_prompt_section(
        self, layout: QVBoxLayout, job: VideoJob
    ) -> None:
        """
        Post-Script-Approval Production Plan, Phase 4: "Clip inspector
        shows the exact final Flow prompt. Expose negatives,
        references, quality scores and prompt version in collapsible
        sections. Copy Prompt remains a recovery aid, not the primary
        route." No dedicated "Copy Prompt" button is added here - this
        panel already reads directly from the persisted, validated
        prompt package, which is what makes copying unnecessary as
        the primary route in the first place.
        """

        package = job.cinematic_prompt_package

        if package is None:
            layout.addWidget(small_muted("No cinematic prompt package compiled yet."))
            empty_row = QHBoxLayout()
            empty_row.setSpacing(6)

            compile_button = button("Compile cinematic prompts", variant="primary")
            compile_button.clicked.connect(self._handle_compile_cinematic_prompts)
            empty_row.addWidget(compile_button)

            # Written first, the detail reaches the very first compile.
            first_detail_button = button("Write detailed scene text", variant="ghost")
            first_detail_button.clicked.connect(self._handle_write_scene_details)
            empty_row.addWidget(first_detail_button)

            empty_row.addStretch()
            layout.addLayout(empty_row)

            return

        layout.addWidget(
            badge(f"Cinematic prompt package · {len(package.prompts)} prompt(s)")
        )

        if package.is_ready:
            layout.addWidget(
                status_label("Every prompt is scored and ready.", role="success")
            )
        elif package.blocked_prompts:
            layout.addWidget(
                status_label(
                    f"{len(package.blocked_prompts)} prompt(s) blocked - "
                    "below the quality floor.",
                    role="warning",
                )
            )
        else:
            layout.addWidget(small_muted("Not yet scored."))

        if self._enriched_scene_prompt_service is not None:
            self._render_scene_prompt_entries(layout, job)
        else:
            self._render_raw_package_prompts(layout, package)

        button_row = QHBoxLayout()
        button_row.setSpacing(6)

        recompile_button = button("Recompile prompts", variant="ghost")
        recompile_button.clicked.connect(self._handle_compile_cinematic_prompts)
        button_row.addWidget(recompile_button)

        detail_button = button("Write detailed scene text", variant="ghost")
        detail_button.clicked.connect(self._handle_write_scene_details)
        button_row.addWidget(detail_button)

        score_button = button("Score prompt quality", variant="primary")
        score_button.clicked.connect(self._handle_score_cinematic_prompts)
        button_row.addWidget(score_button)

        button_row.addStretch()
        layout.addLayout(button_row)

    def _handle_write_scene_details(self) -> None:
        """Write the scene-specific paragraph of every live-action scene that has none or
        whose narration, shot or setting changed. New projects get this by themselves
        between shot planning and prompt compilation; this is for older ones. The prompts
        are recompiled so the text reaches them."""

        job = self._current_job()

        if job is None:
            return

        self._run_stage(
            job,
            self._content_intelligence_pipeline.run_scene_detail,
            label="detailed scene text",
            failure="Could not write the detailed scene text",
            retry=self._handle_write_scene_details,
        )

    def _render_scene_prompt_entries(self, layout: QVBoxLayout, job: VideoJob) -> None:
        """
        Each scene as it would actually be generated: split into clips
        when its narration is longer than one clip, sized and worded for
        the project's video provider (the same logic as the Prompts tab,
        which is what a real submission sends). The raw package was
        compiled once, before the voice existed, and still shows the
        single whole-scene clip.
        """

        service = self._enriched_scene_prompt_service
        package = job.cinematic_prompt_package

        assert service is not None and package is not None

        for scene in sorted(job.scenes, key=lambda item: item.scene_number):
            if package.prompt_for_scene(scene.scene_number) is None:
                continue

            entries = service.build_entries(job=job, scene=scene)

            for entry in entries:
                scores = [
                    value
                    for value in (
                        entry.specificity_score,
                        entry.continuity_score,
                        entry.action_score,
                        entry.camera_score,
                        entry.lighting_score,
                        entry.reveal_safety_score,
                    )
                    if value is not None
                ]
                score_text = f"lowest score {min(scores)}" if scores else "unscored"
                part_text = (
                    f" - part {entry.clip_sequence_index + 1} of {len(entries)}"
                    if len(entries) > 1
                    else ""
                )
                duration_text = (
                    f"{entry.execution_duration_seconds:g}s, "
                    if entry.execution_duration_seconds is not None
                    else ""
                )

                layout.addWidget(
                    small_muted(
                        f"Scene {scene.scene_number}{part_text} "
                        f"({duration_text}{score_text}): {entry.base_prompt_text}"
                    )
                )

                if entry.negative_constraints:
                    layout.addWidget(
                        small_muted(
                            "Negative: " + "; ".join(entry.negative_constraints)
                        )
                    )

    def _render_raw_package_prompts(
        self, layout: QVBoxLayout, package: CinematicPromptPackage
    ) -> None:
        for prompt in sorted(package.prompts, key=lambda p: p.scene_number):
            score_text = (
                f"lowest score {prompt.lowest_score}"
                if prompt.is_scored
                else "unscored"
            )
            layout.addWidget(
                small_muted(
                    f"Scene {prompt.scene_number} (v{prompt.prompt_version}, "
                    f"{score_text}): {prompt.prompt_text}"
                )
            )
            if prompt.negative_constraints:
                layout.addWidget(
                    small_muted("Negative: " + "; ".join(prompt.negative_constraints))
                )

    def _handle_compile_cinematic_prompts(self) -> None:
        job = self._current_job()

        if job is None:
            return

        self._run_stage(
            job,
            self._content_intelligence_pipeline.run_cinematic_prompt_compilation,
            label="cinematic prompts",
            failure="Could not compile cinematic prompts",
            retry=self._handle_compile_cinematic_prompts,
        )

    def _handle_score_cinematic_prompts(self) -> None:
        job = self._current_job()

        if job is None:
            return

        self._run_stage(
            job,
            self._content_intelligence_pipeline.run_cinematic_prompt_quality,
            label="prompt quality scores",
            failure="Could not score cinematic prompt quality",
            retry=self._handle_score_cinematic_prompts,
        )

    def _render_clip_materialization_section(
        self, layout: QVBoxLayout, job: VideoJob
    ) -> None:
        """
        Post-Script-Approval Production Plan, Phase 5: "Top summary
        includes total/ready/missing, route counts, duration
        integrity and estimated generation budget." Purely a read-only
        summary - Scene itself is already this codebase's real Clip
        Workspace (see Clip Workspace's own view for the per-clip
        detail/fulfillment actions); nothing here duplicates that.
        """

        status = (
            self._content_intelligence_pipeline.compute_clip_materialization_status(job)
        )

        layout.addWidget(
            badge(
                f"Clips · {status.ready_clips}/{status.total_clips} ready, "
                f"{status.missing_clips} missing"
            )
        )

        if status.stale_clips:
            layout.addWidget(
                status_label(
                    f"{status.stale_clips} clip(s) stale against the current "
                    "script lock.",
                    role="warning",
                )
            )

        route_summary = ", ".join(
            f"{route.replace('_', ' ')}: {count}"
            for route, count in sorted(status.route_counts.items())
        )
        layout.addWidget(small_muted(f"Routes: {route_summary or 'none'}"))

        delta = status.duration_delta_seconds
        delta_text = (
            f"+{delta:.0f}s over target"
            if delta > 0
            else (f"{delta:.0f}s under target" if delta < 0 else "matches target")
        )
        layout.addWidget(
            small_muted(
                f"Duration: {status.planned_duration_seconds:.0f}s planned "
                f"({delta_text})."
            )
        )
        if status.has_budget_cap:
            budget_text = (
                f"Estimated cost: ${status.total_estimated_cost:.2f} of "
                f"${status.maximum_visual_budget:.2f} budget "
                f"(${status.remaining_budget:.2f} remaining)."
            )
            if status.is_over_budget:
                layout.addWidget(status_label(budget_text, role="warning"))
            else:
                layout.addWidget(small_muted(budget_text))
        else:
            layout.addWidget(
                small_muted(
                    f"Estimated cost: ${status.total_estimated_cost:.2f} "
                    "(no budget cap configured)."
                )
            )

    def _build_ci_stage_panel(
        self,
        layout: QVBoxLayout,
        job: VideoJob,
        stage_key: str,
        stage_label: str,
    ) -> None:
        builders: dict[str, Callable[[QVBoxLayout, VideoJob], bool]] = {
            "audience_promise": self._render_audience_promise_panel,
            "research_plan": self._render_research_plan_panel,
            "research": self._render_ci_research_panel,
            "story_angles": self._render_story_angles_panel,
            "narrative_architecture": self._render_narrative_architecture_panel,
            "retention_audit": self._render_retention_audit_panel,
            "hooks": self._render_hooks_panel,
            "writing_directives": self._render_writing_directives_panel,
            "script": self._render_ci_script_panel,
            "continuity_bible": self._render_continuity_bible_panel,
            "editorial_critique": self._render_editorial_critique_panel,
            "quality_gate": self._render_quality_gate_panel,
            "revision": self._render_revision_panel,
            "packaging_hypothesis": self._render_packaging_hypothesis_panel,
            "scene_planning": self._render_scene_planning_panel,
            "scene_visuals": self._render_scene_visuals_panel,
            "references": self._render_references_panel,
            "production_readiness": self._render_production_readiness_panel,
        }

        can_run = builders[stage_key](layout, job)

        if stage_key in _PANEL_ONLY_STAGES:
            # Its own buttons do the work; there is nothing to "run" or to review.
            return

        # Manual/auto content mode, locked plan part D, 2026-09-24:
        # these 8 upstream stages have no natural precondition that
        # would otherwise disable them for a Manual-mode project (e.g.
        # "Run audience promise" needs nothing at all) - explicitly
        # disabled here instead. editorial_critique/quality_gate stay
        # enabled on purpose (part B: real, opt-in manual checks, not
        # automatic); packaging_hypothesis already disables itself
        # naturally (it requires job.selected_hook, which an intake
        # job never has).
        if stage_key in _UPSTREAM_CI_STAGE_KEYS and _is_manual_content_mode(job):
            can_run = False

        button_row = QHBoxLayout()
        button_row.setSpacing(8)

        run_button = button(
            f"Run {stage_label.lower()}", variant="primary", icon_name="research"
        )
        run_button.setEnabled(can_run)
        run_button.clicked.connect(lambda: self._handle_run_ci_stage(stage_key))
        self._ci_stage_run_button = run_button
        button_row.addWidget(run_button)

        artifact_type, field_name = _CI_STAGE_REVIEW_TARGET[stage_key]
        artifact = self._resolve_review_artifact(job, stage_key, field_name)
        reviewer_profile_id = job.provider_preferences.reviewer.reviewer_profile_id

        review_button = button("Review", variant="ghost", icon_name="shield")
        review_button.setEnabled(bool(artifact) and reviewer_profile_id is not None)
        review_button.clicked.connect(
            lambda: self._handle_review_ci_stage(
                stage_key=stage_key, artifact_type=artifact_type, field_name=field_name
            )
        )
        button_row.addWidget(review_button)
        button_row.addStretch()

        layout.addLayout(button_row)

        if reviewer_profile_id is None:
            layout.addWidget(
                small_muted(
                    "No Reviewer configured for this project - set one in "
                    "Project Setup to enable Review."
                )
            )

        self._render_review_result(layout, stage_key)

    def _render_review_result(self, layout: QVBoxLayout, stage_key: str) -> None:
        result = self._last_review_by_stage.get(stage_key)

        if result is None:
            return

        layout.addWidget(separator())
        layout.addWidget(small_muted("Reviewer feedback:"))

        for strength in result.strengths:
            layout.addWidget(status_label(f"+ {strength}", role="success"))

        for issue in result.issues:
            role = "error" if issue.severity.value == "blocking" else "warning"
            text = f"[{issue.severity.value}] {issue.description}"

            if issue.recommendation is not None:
                text += f" -> {issue.recommendation}"

            layout.addWidget(status_label(text, role=role))

        if result.suggested_revision_direction is not None:
            layout.addWidget(
                small_muted(
                    f"Suggested revision direction: "
                    f"{result.suggested_revision_direction}"
                )
            )

    def _handle_review_ci_stage(
        self,
        *,
        stage_key: str,
        artifact_type: ArtifactType,
        field_name: str,
    ) -> None:
        job = self._current_job()

        if job is None:
            return

        artifact = self._resolve_review_artifact(job, stage_key, field_name)

        if not artifact:
            return

        reviewer_profile_id = job.provider_preferences.reviewer.reviewer_profile_id

        if reviewer_profile_id is None:
            return

        content = self._serialize_artifact_for_review(artifact)
        context = (
            f"Topic: {job.topic}\n"
            f"Genre: {job.genre_id}\n"
            f"Target audience: {job.target_audience}"
        )

        try:
            result = self._reviewer_service.review(
                artifact_type=artifact_type,
                content=content,
                context=context,
                reviewer_profile_id=reviewer_profile_id,
            )
        except (RuntimeError, ValueError) as error:
            self._record_error(job, f"Review failed: {error}")

            return

        if result is not None:
            self._last_review_by_stage[stage_key] = result

        self._on_change()

    @staticmethod
    def _resolve_review_artifact(
        job: VideoJob, stage_key: str, field_name: str
    ) -> object | None:
        """
        Return what the Reviewer should actually see for one stage.

        Fixes an undisclosed Phase 6 gap (found via external audit):
        _CI_STAGE_REVIEW_TARGET maps "story_angles" to the field
        "selected_story_angle" so the generic per-stage wiring has one
        artifact to fetch, but Phase 6 added CreativeDirection
        (narrative thesis, constraints, combined-angle note) as a
        richer wrapper around that same selected angle - reviewing only
        the bare StoryAngle meant the Reviewer never saw any of it.
        When creative_direction exists, review that instead - it
        already embeds the selected angle via its own selected_angle
        field, so nothing is lost, only added.
        """

        if stage_key == "story_angles" and job.creative_direction is not None:
            return job.creative_direction

        return getattr(job, field_name, None)

    @staticmethod
    def _serialize_artifact_for_review(artifact: object) -> str:
        if isinstance(artifact, list):
            return "\n\n".join(
                (
                    item.model_dump_json()
                    if hasattr(item, "model_dump_json")
                    else str(item)
                )
                for item in artifact
            )

        if hasattr(artifact, "model_dump_json"):
            return str(artifact.model_dump_json())

        return str(artifact)

    def _build_activity_history_card(self, job: VideoJob) -> None:
        """
        Content Studio Redesign, Phase 18: "Project Activity/History
        panel" - a single chronological, filterable timeline over
        every ContentDecisionRecord, not only approval-gated ones.

        Reuses job.content_decisions as the sole ledger (the same one
        ApprovalGateService.gate()/resolve() already wrote to before
        this phase) rather than introducing a second history model;
        this phase's actual new work was widening which stages write
        to it (see ApprovalGateService.record_event and the pipeline's
        new record_event() calls) and this filtered timeline view.
        """

        frame, layout = card("Activity history", icon_name="shield")

        if not job.content_decisions:
            layout.addWidget(small_muted("No activity recorded yet."))
            self._layout.addWidget(frame)

            return

        filter_row = QHBoxLayout()
        filter_row.setSpacing(6)

        category_select = QComboBox()
        category_select.addItem("All categories", "all")
        for category in DecisionCategory:
            category_select.addItem(
                category.value.replace("_", " ").title(), category.value
            )
        category_select.setCurrentIndex(
            category_select.findData(self._activity_history_category_filter)
        )
        category_select.currentIndexChanged.connect(
            lambda: self._handle_activity_history_category_filter_changed(
                category_select.currentData()
            )
        )
        filter_row.addWidget(category_select)

        stages_present = sorted({record.stage for record in job.content_decisions})
        stage_select = QComboBox()
        stage_select.addItem("All stages", "all")
        for stage in stages_present:
            stage_select.addItem(stage.replace("_", " ").title(), stage)
        stage_index = stage_select.findData(self._activity_history_stage_filter)
        stage_select.setCurrentIndex(stage_index if stage_index >= 0 else 0)
        stage_select.currentIndexChanged.connect(
            lambda: self._handle_activity_history_stage_filter_changed(
                stage_select.currentData()
            )
        )
        filter_row.addWidget(stage_select)
        filter_row.addStretch()
        layout.addLayout(filter_row)

        visible_records = [
            record
            for record in reversed(job.content_decisions)
            if (
                self._activity_history_category_filter == "all"
                or record.effective_category.value
                == self._activity_history_category_filter
            )
            and (
                self._activity_history_stage_filter == "all"
                or record.stage == self._activity_history_stage_filter
            )
        ]

        if not visible_records:
            layout.addWidget(small_muted("No activity matches the current filters."))

        for record in visible_records:
            self._render_activity_history_entry(layout, record)

        pending = ApprovalGateService.latest_pending(job)

        if pending is not None:
            layout.addWidget(separator())
            layout.addWidget(
                small_muted(
                    f"'{pending.stage}' is waiting on a human decision "
                    f"('{pending.approval.decision_point}')."
                    if pending.approval is not None
                    else f"'{pending.stage}' is waiting on a human decision."
                )
            )

            button_row = QHBoxLayout()
            button_row.setSpacing(6)

            approve_button = button("Approve", variant="primary", icon_name="check")
            approve_button.clicked.connect(
                lambda: self._handle_resolve_approval(HumanApprovalAction.APPROVE)
            )
            button_row.addWidget(approve_button)

            reject_button = button("Reject", variant="ghost")
            reject_button.clicked.connect(
                lambda: self._handle_resolve_approval(HumanApprovalAction.REJECT)
            )
            button_row.addWidget(reject_button)

            button_row.addStretch()
            layout.addLayout(button_row)

        self._layout.addWidget(frame)

    @staticmethod
    def _render_activity_history_entry(
        layout: QVBoxLayout, record: ContentDecisionRecord
    ) -> None:
        approval = record.approval
        category_label = record.effective_category.value.replace("_", " ")
        state_text = approval.state.value if approval is not None else category_label

        timestamp = record.created_at.strftime("%Y-%m-%d %H:%M")
        layout.addWidget(badge(f"{record.stage} · {state_text} · {timestamp}"))
        layout.addWidget(small_muted(record.summary))

        if approval is not None and approval.confidence is not None:
            layout.addWidget(small_muted(f"Confidence: {approval.confidence:.2f}"))

    def _handle_activity_history_category_filter_changed(self, category: str) -> None:
        if not category:
            return

        self._activity_history_category_filter = category
        job = self._current_job()

        if job is not None:
            self.refresh(job)

    def _handle_activity_history_stage_filter_changed(self, stage: str) -> None:
        if not stage:
            return

        self._activity_history_stage_filter = stage
        job = self._current_job()

        if job is not None:
            self.refresh(job)

    def _handle_resolve_approval(self, action: HumanApprovalAction) -> None:
        job = self._current_job()

        if job is None:
            return

        pending = ApprovalGateService.latest_pending(job)

        if pending is None or pending.approval is None:
            return

        try:
            self._content_intelligence_pipeline.resolve_approval(
                job, pending.approval.decision_point, action
            )
        except ValueError as error:
            self._record_error(
                job,
                f"Could not resolve approval decision: {error}",
                on_retry=lambda: self._handle_resolve_approval(action),
            )

            return

        self._on_change()

    def _render_audience_promise_panel(
        self, layout: QVBoxLayout, job: VideoJob
    ) -> bool:
        promise = job.audience_promise

        if promise is None:
            layout.addWidget(small_muted("Not started."))

            return True

        layout.addWidget(badge(promise.promise_strength.value))
        layout.addWidget(muted(f"Central curiosity: {promise.central_curiosity}"))
        layout.addWidget(muted(f"Primary question: {promise.primary_question}"))
        layout.addWidget(muted(f"Expected payoff: {promise.expected_payoff}"))

        # Content Studio Redesign, Phase 6: Audience Strategy fields.
        # Display-only, matching every other CI stage panel's current
        # convention - none of these panels support inline field
        # editing yet (a pre-existing, repo-wide gap already flagged
        # in Phase 4's own documented deferrals, not specific to this
        # phase).
        strategy_fields = [
            ("Persona", promise.persona),
            ("Viewer intent", promise.viewer_intent),
            ("Viewer promise", promise.viewer_promise),
            ("Tone/treatment", promise.tone_treatment),
            ("Platform strategy", promise.platform_strategy),
            ("Audience pain/desire", promise.audience_pain_or_desire),
            ("Knowledge assumption", promise.knowledge_assumption),
        ]

        for label, value in strategy_fields:
            if value is not None:
                layout.addWidget(small_muted(f"{label}: {value}"))

        if promise.weakness_reasons:
            layout.addWidget(
                small_muted("Weaknesses: " + ", ".join(promise.weakness_reasons))
            )

        return True

    def _render_research_plan_panel(self, layout: QVBoxLayout, job: VideoJob) -> bool:
        """
        Content Studio Redesign, Phase 7 (Research Center): the
        Research Brief tab. Editable per-question Add/Edit/Remove
        (stable IDs via ResearchQuestion) and an explicit "Approve
        Brief & Start Research" action once the brief's approval
        policy requires one - see ApprovalPolicyConfig.research_plan.
        """

        plan = job.research_plan

        if plan is None:
            layout.addWidget(
                small_muted(
                    "Not started."
                    if job.audience_promise is not None
                    else "Requires an audience promise first."
                )
            )

            return job.audience_promise is not None

        # Lazily backfill stable-ID questions for a plan saved before
        # this phase existed - text stays identical, only
        # structured_questions goes from empty to populated.
        if not plan.structured_questions and plan.research_questions:
            plan.structured_questions = [
                ResearchQuestion(text=text) for text in plan.research_questions
            ]

        is_pending = ApprovalGateService.is_blocked(job, "research_plan")
        layout.addWidget(
            status_label(
                "Pending brief approval" if is_pending else "Brief approved",
                role="warning" if is_pending else "success",
            )
        )

        for question in plan.structured_questions:
            question_row = QHBoxLayout()
            question_row.setSpacing(6)

            question_input = QLineEdit(question.text)
            question_row.addWidget(question_input)

            save_button = button("Save", variant="ghost")
            save_button.clicked.connect(
                lambda _checked=False, qid=question.id, inp=question_input: (
                    self._handle_edit_research_question(qid, inp)
                )
            )
            question_row.addWidget(save_button)

            remove_button = button("Remove", variant="ghost")
            remove_button.clicked.connect(
                lambda _checked=False, qid=question.id: (
                    self._handle_remove_research_question(qid)
                )
            )
            question_row.addWidget(remove_button)

            layout.addLayout(question_row)

        layout.addWidget(separator())

        new_question_input = QLineEdit()
        new_question_input.setPlaceholderText("New research question")

        add_row = QHBoxLayout()
        add_row.setSpacing(6)
        add_row.addWidget(new_question_input)

        add_button = button("Add question", variant="ghost")
        add_button.clicked.connect(
            lambda: self._handle_add_research_question(new_question_input)
        )
        add_row.addWidget(add_button)
        layout.addLayout(add_row)

        if is_pending:
            layout.addWidget(separator())

            approve_button = button(
                "Approve Brief & Start Research", variant="primary", icon_name="check"
            )
            approve_button.clicked.connect(self._handle_approve_research_brief)
            layout.addWidget(approve_button, alignment=_LEFT)

        return True

    def _render_ci_research_panel(self, layout: QVBoxLayout, job: VideoJob) -> bool:
        research = job.research

        # Content Studio Redesign, Phase 7: "No retrieval job starts
        # until brief approval/start action" - blocks the Run button
        # (not just a soft warning) while the brief's approval is
        # still pending.
        if job.research_plan is not None and ApprovalGateService.is_blocked(
            job, "research_plan"
        ):
            layout.addWidget(small_muted("Waiting on Research Brief approval."))

            return False

        if research is None:
            layout.addWidget(small_muted("Not started."))

            return True

        layout.addWidget(badge(research.status.value))
        layout.addWidget(muted(research.research_summary))

        self._render_evidence_ledger_section(layout, job, research)

        return True

    def _render_evidence_ledger_section(
        self, layout: QVBoxLayout, job: VideoJob, research: ResearchResult
    ) -> None:
        """
        Content Studio Redesign, Phase 8 (Research Execution, Evidence
        Ledger and Fact Integrity): sources with accept/reject status,
        evidence-bound facts, manual research edits with fact-check-
        again, and research gaps - all as sections within the existing
        "Research" panel rather than separate tabs (see this phase's
        own honest-scoping note on why the multi-tab shell is deferred
        to Phase 8's own docs entry).
        """

        layout.addWidget(separator())
        layout.addWidget(small_muted("Sources:"))

        for source in research.sources:
            source_row = QHBoxLayout()
            source_row.setSpacing(6)

            label = source.title + (
                f" ({source.publisher})" if source.publisher else ""
            )
            role = "success" if source.status == SourceStatus.ACCEPTED else "warning"
            source_row.addWidget(
                status_label(f"{label} · {source.status.value}", role=role)
            )
            source_row.addStretch()

            toggle_button = button(
                "Reject" if source.status == SourceStatus.ACCEPTED else "Restore",
                variant="ghost",
            )
            toggle_button.clicked.connect(
                lambda _checked=False, sid=source.id: self._handle_toggle_source_status(
                    sid
                )
            )
            source_row.addWidget(toggle_button)

            layout.addLayout(source_row)

        source_title_input = QLineEdit()
        source_title_input.setPlaceholderText("Source title")
        source_url_input = QLineEdit()
        source_url_input.setPlaceholderText("Source URL (optional)")

        add_source_row = QHBoxLayout()
        add_source_row.setSpacing(6)
        add_source_row.addWidget(source_title_input)
        add_source_row.addWidget(source_url_input)

        add_source_button = button("Add source", variant="ghost")
        add_source_button.clicked.connect(
            lambda: self._handle_add_research_source(
                title_input=source_title_input, url_input=source_url_input
            )
        )
        add_source_row.addWidget(add_source_button)
        layout.addLayout(add_source_row)

        if research.structured_facts:
            layout.addWidget(separator())
            layout.addWidget(small_muted("Key facts (evidence-bound):"))

            for fact in research.structured_facts:
                role = "success" if fact.is_supported else "warning"
                layout.addWidget(status_label(fact.text, role=role))

                for record in fact.evidence:
                    layout.addWidget(
                        small_muted(
                            f"  - {record.support_type.value} · "
                            f"confidence {record.confidence} · "
                            f"{record.contradiction_status.value}"
                        )
                    )

        layout.addWidget(separator())
        layout.addWidget(small_muted("Manual research notes:"))

        for edit in research.manual_edits:
            edit_row_text = (
                f"{edit.text} · {'verified' if edit.is_verified else 'unverified'}"
            )
            layout.addWidget(
                status_label(
                    edit_row_text, role="success" if edit.is_verified else "warning"
                )
            )

            if edit.verification_notes is not None:
                layout.addWidget(small_muted(edit.verification_notes))

            if not edit.is_verified:
                fact_check_button = button("Fact Check Again", variant="ghost")
                fact_check_button.clicked.connect(
                    lambda _checked=False, eid=edit.id: self._handle_fact_check_again(
                        eid
                    )
                )
                layout.addWidget(fact_check_button, alignment=_LEFT)

        manual_edit_input = QLineEdit()
        manual_edit_input.setPlaceholderText("Add a manual research note")

        add_edit_row = QHBoxLayout()
        add_edit_row.setSpacing(6)
        add_edit_row.addWidget(manual_edit_input)

        add_edit_button = button("Add note", variant="ghost")
        add_edit_button.clicked.connect(
            lambda: self._handle_add_manual_research_edit(manual_edit_input)
        )
        add_edit_row.addWidget(add_edit_button)
        layout.addLayout(add_edit_row)

        layout.addWidget(separator())
        layout.addWidget(small_muted("Research gaps:"))

        for gap in research.research_gaps:
            gap_row = QHBoxLayout()
            gap_row.setSpacing(6)
            gap_row.addWidget(small_muted(f"- {gap}"))
            gap_row.addStretch()

            remove_gap_button = button("Remove", variant="ghost")
            remove_gap_button.clicked.connect(
                lambda _checked=False, g=gap: self._handle_remove_research_gap(g)
            )
            gap_row.addWidget(remove_gap_button)
            layout.addLayout(gap_row)

        gap_input = QLineEdit()
        gap_input.setPlaceholderText("Add a research gap")

        add_gap_row = QHBoxLayout()
        add_gap_row.setSpacing(6)
        add_gap_row.addWidget(gap_input)

        add_gap_button = button("Add gap", variant="ghost")
        add_gap_button.clicked.connect(lambda: self._handle_add_research_gap(gap_input))
        add_gap_row.addWidget(add_gap_button)
        layout.addLayout(add_gap_row)

    def _render_story_angles_panel(self, layout: QVBoxLayout, job: VideoJob) -> bool:
        if not job.story_angles:
            can_run = job.research is not None and job.audience_promise is not None
            layout.addWidget(
                small_muted(
                    "Not started."
                    if can_run
                    else "Requires research and an audience promise first."
                )
            )

            return can_run

        evaluations_by_title = {
            evaluation.angle_title: evaluation
            for evaluation in job.story_angle_evaluations
        }
        selected_title = (
            job.selected_story_angle.title if job.selected_story_angle else None
        )

        for angle in job.story_angles:
            is_selected = angle.title == selected_title
            evaluation = evaluations_by_title.get(angle.title)
            score_text = (
                f" · score {evaluation.overall_score:.0f}"
                if evaluation is not None
                else ""
            )

            layout.addWidget(
                badge(f"{angle.style.value}{' · selected' if is_selected else ''}")
            )
            layout.addWidget(muted(f"{angle.title}{score_text}"))
            layout.addWidget(small_muted(angle.description))

            angle_action_row = QHBoxLayout()
            angle_action_row.setSpacing(6)

            if not is_selected:
                select_button = button("Select", variant="ghost")
                select_button.clicked.connect(
                    lambda _checked=False, a=angle: self._handle_select_story_angle(a)
                )
                angle_action_row.addWidget(select_button)

            if job.selected_story_angle is not None and not is_selected:
                combine_button = button("Combine with selected", variant="ghost")
                combine_button.clicked.connect(
                    lambda _checked=False, a=angle: self._handle_combine_story_angles(a)
                )
                angle_action_row.addWidget(combine_button)

            angle_action_row.addStretch()
            layout.addLayout(angle_action_row)

        layout.addWidget(separator())
        layout.addWidget(small_muted("Write my own angle:"))

        custom_style_select = QComboBox()
        custom_style_select.addItems([style.value for style in StoryAngleStyle])

        custom_title_input = QLineEdit()
        custom_title_input.setPlaceholderText("Angle title")

        custom_description_input = QLineEdit()
        custom_description_input.setPlaceholderText("Angle description")

        custom_form = QFormLayout()
        custom_form.addRow("Style", custom_style_select)
        custom_form.addRow("Title", custom_title_input)
        custom_form.addRow("Description", custom_description_input)
        layout.addLayout(custom_form)

        write_own_button = button("Write my own angle", variant="ghost")
        write_own_button.clicked.connect(
            lambda: self._handle_write_custom_angle(
                style_select=custom_style_select,
                title_input=custom_title_input,
                description_input=custom_description_input,
            )
        )
        layout.addWidget(write_own_button, alignment=_LEFT)

        layout.addWidget(separator())
        self._render_creative_direction_section(layout, job)

        return True

    def _render_creative_direction_section(
        self, layout: QVBoxLayout, job: VideoJob
    ) -> None:
        """
        Content Studio Redesign, Phase 6: Creative Direction is a
        separate artifact from the selected StoryAngle above - see
        CreativeDirection's own docstring for why - versioned/approved
        independently even though it shares this GUI section.
        """

        layout.addWidget(small_muted("Creative direction:"))

        direction = job.creative_direction

        if direction is not None:
            layout.addWidget(status_label("Saved", role="success"))
            layout.addWidget(muted(f"Narrative thesis: {direction.narrative_thesis}"))

            if direction.combined_angle_note is not None:
                layout.addWidget(
                    small_muted(f"Combined: {direction.combined_angle_note}")
                )

            if direction.constraints:
                layout.addWidget(
                    small_muted("Constraints: " + ", ".join(direction.constraints))
                )

        if job.selected_story_angle is None:
            layout.addWidget(
                small_muted("Select or write an angle above to set a narrative thesis.")
            )

            return

        thesis_input = QLineEdit(direction.narrative_thesis if direction else "")
        thesis_input.setPlaceholderText("Narrative thesis")

        constraints_input = QLineEdit(
            ", ".join(direction.constraints) if direction else ""
        )
        constraints_input.setPlaceholderText("Constraints, comma-separated")

        thesis_form = QFormLayout()
        thesis_form.addRow("Narrative thesis", thesis_input)
        thesis_form.addRow("Constraints", constraints_input)
        layout.addLayout(thesis_form)

        save_button = button("Save creative direction", variant="primary")
        save_button.clicked.connect(
            lambda: self._handle_save_creative_direction(
                thesis_input=thesis_input, constraints_input=constraints_input
            )
        )
        layout.addWidget(save_button, alignment=_LEFT)

    def _render_narrative_architecture_panel(
        self, layout: QVBoxLayout, job: VideoJob
    ) -> bool:
        if job.story_blueprint is None:
            can_run = job.selected_story_angle is not None
            layout.addWidget(
                small_muted(
                    "Not started."
                    if can_run
                    else "Requires a selected story angle first."
                )
            )

            return can_run

        for beat in sorted(job.story_blueprint.beats, key=lambda b: b.start_seconds):
            layout.addWidget(
                small_muted(
                    f"[{beat.beat_type.value}] {beat.start_seconds:.0f}s-"
                    f"{beat.end_seconds:.0f}s · tension {beat.tension_level} · "
                    f"{beat.purpose}"
                )
            )

            beat_detail_parts = []

            if beat.evidence_fact_ids:
                beat_detail_parts.append(f"{len(beat.evidence_fact_ids)} fact(s) cited")

            if beat.curiosity_loop_question is not None:
                beat_detail_parts.append(f"advances: {beat.curiosity_loop_question}")

            if beat_detail_parts:
                layout.addWidget(small_muted("  " + " · ".join(beat_detail_parts)))

        if job.reveal_map is not None:
            layout.addWidget(
                small_muted(
                    f"{len(job.reveal_map.curiosity_loops)} curiosity loop(s), "
                    f"{len(job.reveal_map.reveals)} reveal(s) planned."
                )
            )

        if job.story_blueprint.research_id is not None:
            layout.addWidget(
                small_muted(f"Grounded in research {job.story_blueprint.research_id}")
            )

        layout.addWidget(separator())

        instruction_input = QLineEdit()
        instruction_input.setPlaceholderText(
            "AI instruction, e.g. 'compress the slow middle section'"
        )

        instruction_row = QHBoxLayout()
        instruction_row.setSpacing(6)
        instruction_row.addWidget(instruction_input)

        regenerate_button = button("Regenerate with instructions", variant="ghost")
        regenerate_button.clicked.connect(
            lambda: self._handle_regenerate_narrative_architecture(instruction_input)
        )
        instruction_row.addWidget(regenerate_button)
        layout.addLayout(instruction_row)

        return True

    def _render_retention_audit_panel(self, layout: QVBoxLayout, job: VideoJob) -> bool:
        report = job.retention_audit

        if report is None:
            can_run = job.story_blueprint is not None
            layout.addWidget(
                small_muted(
                    "Not started." if can_run else "Requires a story blueprint first."
                )
            )

            return can_run

        layout.addWidget(badge("passed" if report.passed else "findings"))
        layout.addWidget(
            small_muted(
                f"{report.reveal_count} reveal-type beat(s) "
                f"(genre expects at least {report.expected_minimum_reveal_count})."
            )
        )

        for finding in report.findings:
            layout.addWidget(
                small_muted(f"[{finding.issue_type.value}] {finding.description}")
            )

        return True

    def _render_hooks_panel(self, layout: QVBoxLayout, job: VideoJob) -> bool:
        if not job.hook_candidates:
            can_run = job.story_blueprint is not None
            layout.addWidget(
                small_muted(
                    "Not started." if can_run else "Requires a story blueprint first."
                )
            )

            return can_run

        evaluations_by_text = {
            evaluation.hook_text: evaluation for evaluation in job.hook_evaluations
        }
        selected_text = job.selected_hook.hook_text if job.selected_hook else None

        for hook in job.hook_candidates:
            evaluation = evaluations_by_text.get(hook.text)
            is_selected = hook.text == selected_text
            tag = (
                "selected"
                if is_selected
                else ("rejected" if evaluation and evaluation.rejected else None)
            )
            score_text = (
                f" · score {evaluation.overall_score:.0f}"
                if evaluation is not None
                else ""
            )

            if tag is not None:
                layout.addWidget(badge(tag))

            layout.addWidget(small_muted(f"{hook.text}{score_text}"))

            detail_parts = []

            if hook.type is not None:
                detail_parts.append(f"type: {hook.type.value}")

            if hook.fact_ids:
                detail_parts.append(f"{len(hook.fact_ids)} fact(s) cited")

            if evaluation is not None:
                detail_parts.append(f"reveal risk: {evaluation.spoiler_risk}")

            if detail_parts:
                layout.addWidget(small_muted("  " + " · ".join(detail_parts)))

            if not is_selected:
                select_button = button("Select", variant="ghost")
                select_button.clicked.connect(
                    lambda _checked=False, h=hook: self._handle_select_hook(h)
                )
                layout.addWidget(select_button, alignment=_LEFT)

        if job.re_hook_plan is not None:
            for re_hook in job.re_hook_plan.re_hooks:
                layout.addWidget(
                    small_muted(
                        f"Re-hook @ {re_hook.position_seconds:.0f}s "
                        f"[{re_hook.re_hook_type.value}]: {re_hook.text}"
                    )
                )

        layout.addWidget(separator())
        layout.addWidget(small_muted("Write my own hook:"))

        custom_hook_input = QLineEdit()
        custom_hook_input.setPlaceholderText("Hook text")

        custom_row = QHBoxLayout()
        custom_row.setSpacing(6)
        custom_row.addWidget(custom_hook_input)

        write_own_button = button("Write my own hook", variant="ghost")
        write_own_button.clicked.connect(
            lambda: self._handle_write_custom_hook(custom_hook_input)
        )
        custom_row.addWidget(write_own_button)
        layout.addLayout(custom_row)

        layout.addWidget(separator())

        instruction_input = QLineEdit()
        instruction_input.setPlaceholderText(
            "AI instruction, e.g. 'make it more suspenseful'"
        )

        instruction_row = QHBoxLayout()
        instruction_row.setSpacing(6)
        instruction_row.addWidget(instruction_input)

        generate_more_button = button("Generate more", variant="ghost")
        generate_more_button.clicked.connect(lambda: self._handle_generate_more_hooks())
        instruction_row.addWidget(generate_more_button)

        rewrite_button = button("Rewrite with instructions", variant="ghost")
        rewrite_button.clicked.connect(
            lambda: self._handle_rewrite_hooks_with_instructions(instruction_input)
        )
        instruction_row.addWidget(rewrite_button)
        layout.addLayout(instruction_row)

        return True

    def _render_writing_directives_panel(
        self, layout: QVBoxLayout, job: VideoJob
    ) -> bool:
        """
        Content Studio Redesign, Phase 11: Script Workspace - Writing
        Directives. Deliberately kept distinct from Story Architecture
        - this panel never touches job.story_blueprint/.reveal_map.
        """

        if job.writing_directives is None:
            can_run = job.selected_hook is not None
            layout.addWidget(
                small_muted(
                    "Not started." if can_run else "Requires a selected hook first."
                )
            )
            self._render_writing_directive_inputs(layout, job)

            return can_run

        for directive in job.writing_directives.directives:
            lock_note = "" if directive.overridable else " · non-overridable"
            layout.addWidget(badge(f"{directive.source.value}{lock_note}"))
            layout.addWidget(small_muted(directive.text))

        layout.addWidget(separator())
        self._render_writing_directive_inputs(layout, job)

        return True

    def _render_writing_directive_inputs(
        self, layout: QVBoxLayout, job: VideoJob
    ) -> None:
        layout.addWidget(small_muted("Project rules:"))

        for rule in job.project_writing_rules:
            rule_row = QHBoxLayout()
            rule_row.setSpacing(6)
            rule_row.addWidget(small_muted(f"- {rule}"))

            remove_rule_button = button("Remove", variant="ghost")
            remove_rule_button.clicked.connect(
                lambda _checked=False, r=rule: self._handle_remove_project_writing_rule(
                    r
                )
            )
            rule_row.addWidget(remove_rule_button)
            layout.addLayout(rule_row)

        new_rule_input = QLineEdit()
        new_rule_input.setPlaceholderText("New project rule")

        rule_add_row = QHBoxLayout()
        rule_add_row.setSpacing(6)
        rule_add_row.addWidget(new_rule_input)

        add_rule_button = button("Add project rule", variant="ghost")
        add_rule_button.clicked.connect(
            lambda: self._handle_add_project_writing_rule(new_rule_input)
        )
        rule_add_row.addWidget(add_rule_button)
        layout.addLayout(rule_add_row)

        layout.addWidget(small_muted("Your directives:"))

        for directive_text in job.user_writing_directives:
            directive_row = QHBoxLayout()
            directive_row.setSpacing(6)
            directive_row.addWidget(small_muted(f"- {directive_text}"))

            remove_directive_button = button("Remove", variant="ghost")
            remove_directive_button.clicked.connect(
                lambda _checked=False, d=directive_text: (
                    self._handle_remove_user_writing_directive(d)
                )
            )
            directive_row.addWidget(remove_directive_button)
            layout.addLayout(directive_row)

        new_directive_input = QLineEdit()
        new_directive_input.setPlaceholderText(
            "New directive, e.g. 'avoid rhetorical questions'"
        )

        directive_add_row = QHBoxLayout()
        directive_add_row.setSpacing(6)
        directive_add_row.addWidget(new_directive_input)

        add_directive_button = button("Add directive", variant="ghost")
        add_directive_button.clicked.connect(
            lambda: self._handle_add_user_writing_directive(new_directive_input)
        )
        directive_add_row.addWidget(add_directive_button)
        layout.addLayout(directive_add_row)

    def _render_ci_script_panel(self, layout: QVBoxLayout, job: VideoJob) -> bool:
        """
        Content Studio Redesign, Phase 12: a real editable Script
        Editor, not a static read-only card. Each segment gets its own
        editable text box plus a row of selection-scoped AI edit
        actions (Rewrite/Shorten/Expand/More Suspenseful/More
        Natural/Improve Transition/Custom Instruction) - an action
        applies to whatever text is currently selected in that
        segment's box, or the whole segment when nothing is selected.
        A separate "Save typed edit" button records a person's own
        direct rewrite as its own manual-edit version, with no AI call
        at all.
        """

        script = job.generated_script

        if script is None:
            can_run = job.selected_hook is not None

            # Real bug found and fixed 2026-09-24, live-testing manual
            # content mode: "Requires a selected hook first." is about
            # the "Run script" button just below (Auto Content's own
            # generation path) - in Manual mode that requirement never
            # applies at all (the whole point is bypassing it), so
            # showing it here read as a blocking error on the intake
            # box itself.
            if _is_manual_content_mode(job):
                layout.addWidget(
                    small_muted(
                        "Manual Content mode - paste or import your own "
                        "script below."
                    )
                )
            else:
                layout.addWidget(
                    small_muted(
                        "Not started." if can_run else "Requires a selected hook first."
                    )
                )

            self._render_script_intake_section(layout, job)

            return can_run

        layout.addWidget(
            badge(f"{len(script.segments)} segments · {script.word_count} words")
        )

        if job.script_intake_result is not None:
            self._render_script_intake_summary(layout, job)

        history = job.script_version_history
        locked = history is not None and history.is_locked

        if locked:
            layout.addWidget(
                small_muted(
                    "The current version is locked - unlock it in Versions "
                    "below before editing."
                )
            )

        self._script_segment_editors = {}
        ordered_segments = sorted(
            script.segments, key=lambda segment: segment.segment_number
        )

        for segment in ordered_segments:
            layout.addWidget(
                small_muted(
                    f"Segment {segment.segment_number} "
                    f"[{segment.narrative_function.value}, "
                    f"{segment.start_seconds:.0f}s-{segment.end_seconds:.0f}s]"
                    + (
                        f" - read by {', '.join(sorted({line.speaker for line in segment.voice_lines}))}"
                        if segment.voice_lines
                        else ""
                    )
                    + (" - visual only, no voice" if segment.is_silent else "")
                )
            )

            editor = QTextEdit()
            editor.setPlainText(segment.narration)
            editor.setReadOnly(locked)
            editor.setFixedHeight(90)
            self._script_segment_editors[segment.segment_number] = editor
            layout.addWidget(editor)

            if not locked:
                actions_row = QHBoxLayout()

                for operation, label in _SELECTION_EDIT_OPERATIONS:
                    action_button = button(label, variant="ghost")
                    action_button.clicked.connect(
                        lambda _checked=False, seg=segment.segment_number, op=operation: (
                            self._handle_script_selection_edit(seg, op)
                        )
                    )
                    actions_row.addWidget(action_button)

                layout.addLayout(actions_row)

                custom_row = QHBoxLayout()
                custom_input = QLineEdit()
                custom_input.setPlaceholderText("Custom instruction...")
                custom_row.addWidget(custom_input)
                custom_button = button("Apply custom edit", variant="ghost")
                custom_button.clicked.connect(
                    lambda _checked=False, seg=segment.segment_number, inp=custom_input: (
                        self._handle_script_custom_selection_edit(seg, inp)
                    )
                )
                custom_row.addWidget(custom_button)
                layout.addLayout(custom_row)

                save_button = button("Save typed edit", variant="ghost")
                save_button.clicked.connect(
                    lambda _checked=False, seg=segment.segment_number: (
                        self._handle_save_script_segment_edit(seg)
                    )
                )
                layout.addWidget(save_button, alignment=_LEFT)

            layout.addWidget(separator())

        self._render_script_version_history(layout, job)

        # Real feature request, 2026-09-24, live-testing manual content
        # mode: replacing an already-imported script had no path at
        # all short of starting a new project - the intake box only
        # ever rendered while job.generated_script was still None.
        # Stays available (as a distinct "replace it entirely" option,
        # below the per-segment editors) until the script is actually
        # locked - matches every other script edit, which stays
        # available until locked too.
        if not locked:
            self._render_script_intake_section(layout, job)
        elif job.voice_cast_enabled:
            # A locked script cannot be re-imported, but who reads each line can still be changed.
            layout.addWidget(separator())
            layout.addWidget(muted("Voices"))
            self._render_voice_cast_controls(layout, job, choices_only=True)

        return True

    def _render_script_intake_section(self, layout: QVBoxLayout, job: VideoJob) -> None:
        """
        Content Studio Redesign, Phase 15: "Allow users to bypass
        Content Production while still entering the same professional
        downstream pipeline." While no script exists yet, this IS the
        script panel's primary content. Once a script exists, callers
        also render this as a secondary "replace it entirely" option
        (available until the script is locked, real feature request
        found 2026-09-24 - there was previously no way back to intake
        short of starting a new project) - run_script_intake() itself
        already tolerates re-import fine (it only ever refuses on an
        already-locked version), this just exposes that.
        """

        layout.addWidget(separator())
        self._render_voice_cast_controls(layout, job)

        label = (
            "Replace this script entirely by importing a different one:"
            if job.generated_script is not None
            else "Or import an already-written script:"
        )
        layout.addWidget(small_muted(label))

        intake_editor = QTextEdit()
        intake_editor.setPlaceholderText(
            "Write each line as NAME: what they say. Put a blank line between "
            "scenes; lines in the same block are spoken in order, each by the "
            "character named. For a shot with nobody speaking, write "
            "[VISUAL 8s] and describe what is shown."
            if job.character_oriented
            else "Paste your script here (separate segments/paragraphs with "
            "a blank line). To say what a line should show, add [SHOW: ...] "
            "after it. For a shot with no narration, write [VISUAL 8s] "
            "and describe what is shown..."
        )
        intake_editor.setFixedHeight(120)
        # Restore whatever was typed before the last rebuild (see
        # _script_intake_draft_text's own docstring in __init__) and
        # keep it live-synced as the user keeps typing.
        intake_editor.setPlainText(self._script_intake_draft_text)
        intake_editor.textChanged.connect(
            lambda: setattr(
                self, "_script_intake_draft_text", intake_editor.toPlainText()
            )
        )
        self._script_intake_editor = intake_editor
        layout.addWidget(intake_editor)

        mode_row = QHBoxLayout()
        mode_select = QComboBox()
        for mode in ScriptIntakeMode:
            mode_select.addItem(mode.value.replace("_", " ").title(), mode)
        mode_select.setCurrentIndex(1)  # Validate for Production
        self._script_intake_mode_select = mode_select
        mode_row.addWidget(small_muted("Intake mode:"))
        mode_row.addWidget(mode_select)
        layout.addLayout(mode_row)

        buttons_row = QHBoxLayout()

        upload_button = button("Upload .txt file...", variant="ghost")
        upload_button.clicked.connect(self._handle_upload_script_file)
        buttons_row.addWidget(upload_button)

        import_button = button("Import script", variant="primary")
        import_button.clicked.connect(self._handle_import_script)
        buttons_row.addWidget(import_button)

        layout.addLayout(buttons_row)

    def _render_script_intake_summary(self, layout: QVBoxLayout, job: VideoJob) -> None:
        result = job.script_intake_result

        if result is None:
            return

        layout.addWidget(
            badge(
                f"Imported script [{result.mode.value}] · {result.word_count} words "
                f"· ~{result.estimated_duration_seconds:.0f}s narration "
                f"(target {result.target_duration_seconds}s)"
            )
        )
        layout.addWidget(
            small_muted(
                "This script was imported via Script Intake - Research, "
                "Hooks, and the Beat Sheet from Content Production are "
                "intentionally absent for it, not missing by mistake."
            )
        )

        # A genre warning made for a genre the project no longer has is out of date (also covers projects
        # whose genre was changed before changing it cleared the warning).
        mismatches = [
            mismatch
            for mismatch in result.mismatches
            if not (mismatch.field == "genre" and mismatch.expected != job.genre_id)
        ]

        if mismatches:
            for mismatch in mismatches:
                layout.addWidget(
                    status_label(
                        f"[{mismatch.field}] expected {mismatch.expected}, "
                        f"detected {mismatch.detected}: {mismatch.note}",
                        role="warning",
                    )
                )
        else:
            layout.addWidget(
                status_label("No project-setting mismatches detected.", role="success")
            )

    def _render_continuity_bible_panel(
        self, layout: QVBoxLayout, job: VideoJob
    ) -> bool:
        bible = job.continuity_bible

        if bible is None:
            can_run = job.generated_script is not None
            layout.addWidget(
                small_muted(
                    "Not started." if can_run else "Requires a generated script first."
                )
            )

            return can_run

        validation = job.continuity_validation
        layout.addWidget(
            badge(
                f"{len(bible.entries)} entries · "
                + (
                    "consistent"
                    if validation and validation.is_consistent
                    else "flagged"
                )
            )
        )

        for entry in bible.entries:
            layout.addWidget(
                small_muted(
                    f"[{entry.entry_type.value}] {entry.name} "
                    f"(seg {entry.first_mentioned_segment}): {entry.description}"
                )
            )

        if validation is not None:
            for inconsistency in validation.inconsistencies:
                layout.addWidget(
                    status_label(
                        f"'{inconsistency.name}' differs between segment "
                        f"{inconsistency.first_segment} "
                        f"('{inconsistency.first_description}') and segment "
                        f"{inconsistency.later_segment} "
                        f"('{inconsistency.later_description}') - worth reviewing.",
                        role="warning",
                    )
                )

        return True

    def _render_editorial_critique_panel(
        self, layout: QVBoxLayout, job: VideoJob
    ) -> bool:
        critique = job.editorial_critique

        if critique is None:
            can_run = job.generated_script is not None
            layout.addWidget(
                small_muted(
                    "Not started." if can_run else "Requires a generated script first."
                )
            )

            return can_run

        for dimension, score in sorted(critique.dimension_scores.items()):
            layout.addWidget(small_muted(f"{dimension}: {score}"))

        if not critique.findings:
            layout.addWidget(status_label("No problems found.", role="success"))
        else:
            for finding in critique.findings:
                location = (
                    f"segment {finding.segment_number}"
                    if finding.segment_number is not None
                    else "whole script"
                )
                layout.addWidget(badge(f"{finding.severity.value} · {location}"))
                layout.addWidget(
                    small_muted(
                        f"{finding.problem} -> {finding.recommended_correction}"
                    )
                )

        return True

    def _render_quality_gate_panel(self, layout: QVBoxLayout, job: VideoJob) -> bool:
        """
        Content Studio Redesign, Phase 13: Critique tab / formal
        Quality Gate. Separates the Reviewer's advisory critique
        (findings) from the system's own pass/fail decision - a
        finding is one input to this gate, never the sole authority
        (the LLM alone never decides Quality passes).
        """

        report = job.script_quality_report

        if report is None:
            can_run = job.editorial_critique is not None
            layout.addWidget(
                small_muted(
                    "Not started."
                    if can_run
                    else "Requires an editorial critique first."
                )
            )

            return can_run

        layout.addWidget(badge(report.status.value))

        if (
            report.script_version_number is not None
            and job.script_version_history is not None
            and report.script_version_number
            != job.script_version_history.current_version.version_number
        ):
            layout.addWidget(
                status_label(
                    f"This result was computed against script v"
                    f"{report.script_version_number}, but the current "
                    f"version is v"
                    f"{job.script_version_history.current_version.version_number} "
                    "- it no longer reflects the script. Run the quality "
                    "gate again.",
                    role="warning",
                )
            )

        for dimension, threshold in sorted(report.dimension_thresholds.items()):
            score = report.dimension_scores.get(dimension, 0)
            passed = dimension not in report.failed_dimensions
            layout.addWidget(
                small_muted(
                    f"{'[pass]' if passed else '[fail]'} {dimension}: "
                    f"{score} (needs {threshold})"
                )
            )

        self._quality_finding_checkboxes = {}
        findings = report.all_findings

        if not findings:
            layout.addWidget(status_label("No findings.", role="success"))

            return True

        for finding in findings:
            resolution = report.resolution_for(finding.id)
            location = (
                f"segment {finding.segment_number}"
                if finding.segment_number is not None
                else "whole script"
            )
            safe_tag = "safe" if finding.is_safe_to_auto_fix else "needs review"

            if resolution is not None:
                layout.addWidget(
                    small_muted(
                        f"[{finding.severity.value} · {location} · "
                        f"{resolution.action.value}"
                        + (f": {resolution.reason}" if resolution.reason else "")
                        + f"] {finding.problem}"
                    )
                )

                continue

            checkbox = QCheckBox(
                f"[{finding.severity.value} · {location} · {safe_tag}] "
                f"{finding.problem} -> {finding.recommended_correction}"
            )
            self._quality_finding_checkboxes[finding.id] = checkbox
            layout.addWidget(checkbox)

            ignore_row = QHBoxLayout()
            reason_input = QLineEdit()
            reason_input.setPlaceholderText("Reason for ignoring...")
            ignore_row.addWidget(reason_input)
            ignore_button = button("Ignore with reason", variant="ghost")
            ignore_button.clicked.connect(
                lambda _checked=False, fid=finding.id, inp=reason_input: (
                    self._handle_ignore_quality_finding(fid, inp)
                )
            )
            ignore_row.addWidget(ignore_button)
            layout.addLayout(ignore_row)

        actions_row = QHBoxLayout()

        apply_selected_button = button("Apply selected fixes", variant="primary")
        apply_selected_button.clicked.connect(self._handle_apply_selected_fixes)
        actions_row.addWidget(apply_selected_button)

        fix_all_safe_button = button("Fix all safe issues", variant="ghost")
        fix_all_safe_button.clicked.connect(self._handle_fix_all_safe_issues)
        actions_row.addWidget(fix_all_safe_button)

        return_button = button("Return to script", variant="ghost")
        return_button.clicked.connect(self._handle_return_to_script)
        actions_row.addWidget(return_button)

        layout.addLayout(actions_row)

        return True

    def _render_revision_panel(self, layout: QVBoxLayout, job: VideoJob) -> bool:
        self._render_script_version_history(layout, job)

        critique = job.editorial_critique

        if critique is None or not critique.findings:
            layout.addWidget(
                small_muted(
                    "Nothing to revise - run the editorial critique first and "
                    "confirm it raised at least one finding."
                )
            )

            return False

        history = job.script_version_history

        if history is not None and history.is_locked:
            layout.addWidget(
                small_muted(
                    f"Version {history.current_version.version_number} is "
                    "locked - unlock it above before revising."
                )
            )

            return False

        layout.addWidget(
            small_muted(
                f"Revising will address {len(critique.findings)} finding(s) and "
                "clear the current critique and quality report, since both "
                "describe the script before revision."
            )
        )

        return True

    def _render_script_version_history(
        self, layout: QVBoxLayout, job: VideoJob
    ) -> None:
        """
        Content Studio Redesign, Phase 12: Versions tab (V1/V2/V3,
        Compare, Restore) - each version shows its reason (generation/
        manual edit/reviewer revision/quality fix/restore) alongside
        the existing change-class/lock display, every non-current
        version gets a Restore button, and two selectors plus a
        Compare button render a full segment-by-segment diff.
        """

        history = job.script_version_history

        if history is None:
            return

        layout.addWidget(badge(f"{len(history.versions)} version(s)"))

        ordered_versions = sorted(history.versions, key=lambda v: v.version_number)
        current = history.current_version

        for version in ordered_versions:
            change = version.change_class.value if version.change_class else "initial"
            reason = version.reason.value if version.reason else "unknown"
            lock_tag = " [locked]" if version.locked else ""
            layout.addWidget(
                small_muted(
                    f"v{version.version_number} [{change}, {reason}]"
                    f"{lock_tag}: {version.change_summary}"
                )
            )

            if version.version_number != current.version_number:
                restore_button = button(
                    f"Restore v{version.version_number}", variant="ghost"
                )
                restore_button.clicked.connect(
                    lambda _checked=False, num=version.version_number: (
                        self._handle_restore_script_version(num)
                    )
                )
                layout.addWidget(restore_button, alignment=_LEFT)

        lock_button = button(
            "Unlock current version" if current.locked else "Lock current version",
            variant="ghost",
        )
        lock_button.clicked.connect(self._handle_toggle_script_version_lock)
        layout.addWidget(lock_button, alignment=_LEFT)

        if len(ordered_versions) > 1:
            layout.addWidget(small_muted("Compare versions:"))
            compare_row = QHBoxLayout()

            from_select = QComboBox()
            to_select = QComboBox()

            for version in ordered_versions:
                from_select.addItem(
                    f"v{version.version_number}", version.version_number
                )
                to_select.addItem(f"v{version.version_number}", version.version_number)

            to_select.setCurrentIndex(len(ordered_versions) - 1)

            self._script_compare_from = from_select
            self._script_compare_to = to_select

            compare_row.addWidget(from_select)
            compare_row.addWidget(small_muted("vs"))
            compare_row.addWidget(to_select)

            compare_button = button("Compare", variant="ghost")
            compare_button.clicked.connect(self._handle_compare_script_versions)
            compare_row.addWidget(compare_button)
            layout.addLayout(compare_row)

            comparison = self._last_script_comparison

            if comparison is not None:
                layout.addWidget(
                    badge(
                        f"v{comparison.from_version_number} vs "
                        f"v{comparison.to_version_number}: "
                        + ("changes found" if comparison.has_changes else "no changes")
                    )
                )

                for diff in comparison.segment_diffs:
                    if diff.status == "unchanged":
                        continue

                    layout.addWidget(
                        small_muted(
                            f"Segment {diff.segment_number} [{diff.status}]: "
                            f"{diff.narration_before or '(none)'} -> "
                            f"{diff.narration_after or '(none)'}"
                        )
                    )

        self._render_script_lock_section(layout, job)

        layout.addWidget(separator())

    def _render_script_lock_section(self, layout: QVBoxLayout, job: VideoJob) -> None:
        """
        Content Studio Redesign, Phase 14: Script Lock - the hard
        boundary between Content Production and Media Production.
        Distinct from the lightweight per-version lock toggle above
        (which just blocks further edits): this records a full
        ScriptLock (version, hash, provenance, quality status
        snapshot) and is what "Media Production can start using only
        the lock/handoff contract" actually refers to.
        """

        layout.addWidget(separator())
        lock = job.script_lock

        if lock is None:
            report = job.script_quality_report
            has_unresolved = bool(
                report is not None and report.unresolved_blocking_findings
            )

            if has_unresolved:
                layout.addWidget(
                    status_label(
                        f"{len(report.unresolved_blocking_findings)} unresolved "  # type: ignore[union-attr]
                        "blocking quality finding(s) - locking requires "
                        "resolving them or an override reason below.",
                        role="warning",
                    )
                )

            override_input = QLineEdit()
            override_input.setPlaceholderText(
                "Override reason (only needed if blocking findings remain)..."
            )
            layout.addWidget(override_input)

            lock_button = button("Approve & lock script", variant="primary")
            lock_button.clicked.connect(
                lambda _checked=False, inp=override_input: (
                    self._handle_lock_script(inp)
                )
            )
            layout.addWidget(lock_button, alignment=_LEFT)

            return

        layout.addWidget(
            status_label(
                f"Script locked at v{lock.script_version_number} "
                f"[{lock.provenance.value}]"
                + (
                    f", quality: {lock.quality_status.value}"
                    if lock.quality_status is not None
                    else ""
                )
                + (
                    f" (override: {lock.override_reason})"
                    if lock.override_reason
                    else ""
                ),
                role="success",
            )
        )
        layout.addWidget(
            small_muted(f"Content hash: {lock.script_content_hash[:16]}...")
        )

        unlock_button = button("Unlock script", variant="ghost")
        unlock_button.clicked.connect(self._handle_unlock_script)
        layout.addWidget(unlock_button, alignment=_LEFT)

    def _render_packaging_hypothesis_panel(
        self, layout: QVBoxLayout, job: VideoJob
    ) -> bool:
        hypothesis = job.packaging_hypothesis

        if hypothesis is None:
            can_run = job.generated_script is not None and job.selected_hook is not None
            layout.addWidget(
                small_muted(
                    "Not started."
                    if can_run
                    else "Requires a generated script and a selected hook first."
                )
            )

            return can_run

        layout.addWidget(muted(f"Viewer promise: {hypothesis.viewer_promise}"))
        layout.addWidget(
            small_muted(
                "Title territories: " + " | ".join(hypothesis.title_territories)
            )
        )
        layout.addWidget(
            small_muted(
                "Thumbnail concepts: " + " | ".join(hypothesis.thumbnail_concepts)
            )
        )
        layout.addWidget(
            small_muted(f"Curiosity mechanism: {hypothesis.curiosity_mechanism}")
        )
        layout.addWidget(
            small_muted(f"Expected emotion: {hypothesis.expected_emotion}")
        )
        layout.addWidget(
            small_muted(f"Differentiation angle: {hypothesis.differentiation_angle}")
        )

        return True

    def _render_voice_cast_controls(
        self, layout: QVBoxLayout, job: VideoJob, *, choices_only: bool = False
    ) -> None:
        """Read the script with a CAST of voices: lines tagged "JUDGE: ..." or "VOICE (Joan of Arc): ..."
        are read by their own voice, every other line by the narrator. Voice-over only (no lip-sync).

        `choices_only` shows just the voice dropdowns - for a script that is already imported and locked,
        where the checkbox no longer applies but the voices can still be changed.
        """

        if not choices_only:
            cast_box = QCheckBox("Read this script with a cast of voices")
            cast_box.setChecked(job.voice_cast_enabled)
            cast_box.setEnabled(not job.character_oriented)
            self._voice_cast_box = cast_box
            cast_box.toggled.connect(self._handle_voice_cast_toggled)
            layout.addWidget(cast_box)
            layout.addWidget(
                small_muted(
                    "Turn this on BEFORE importing. Write one line per beat; start a line with an "
                    'ALL-CAPS name and a colon ("JUDGE: ...") or VOICE (Name): to give it its own '
                    'voice. Lines with no name are read by the narrator, and "[VISUAL 4s] ..." is a '
                    "shot with no voice. Not used in character mode."
                )
            )

        if not job.voice_cast_enabled:
            return

        speakers = cast_speakers(job)

        if not speakers:
            layout.addWidget(
                small_muted("The speakers appear here once a script has been imported.")
            )

            return

        speakers = [NARRATOR_NAME, *speakers]

        profiles = VoiceProfileRegistryService.with_default_profiles().list_all()

        for speaker in speakers:
            row = QHBoxLayout()
            row.addWidget(QLabel(speaker))
            choice = QComboBox()
            choice.addItem(
                (
                    "The project's usual voice (default)"
                    if speaker == NARRATOR_NAME
                    else "Narrator voice (default)"
                ),
                "",
            )

            for profile in profiles:
                choice.addItem(profile.display_name, profile.profile_id)

            choice.setCurrentIndex(
                max(choice.findData(speaker_profile_id(job, speaker) or ""), 0)
            )
            choice.currentIndexChanged.connect(
                lambda _index, name=speaker, box=choice: self._handle_voice_cast_choice(
                    name, str(box.currentData() or "")
                )
            )
            row.addWidget(choice, 1)
            layout.addLayout(row)

        layout.addWidget(
            small_muted(
                "Voice choices are saved as soon as you pick them - there is no Save button."
            )
        )
        missing = unassigned_speakers(job)

        if missing:
            layout.addWidget(
                small_muted(
                    f"No voice chosen yet for {', '.join(missing)} - the narrator voice reads them."
                )
            )

    def _handle_voice_cast_toggled(self, enabled: bool) -> None:
        job = self._current_job()

        if job is None or job.voice_cast_enabled == enabled:
            return

        pipeline = self._content_intelligence_pipeline
        self._run_stage(
            job,
            lambda target: pipeline.set_voice_cast(target, enabled=enabled),
            label="saving the voice cast choice",
            failure="Could not save the voice cast choice",
        )

    def _handle_voice_cast_choice(self, speaker: str, profile_id: str) -> None:
        job = self._current_job()

        if job is None or job.voice_cast.get(cast_key(speaker), "") == profile_id:
            return

        pipeline = self._content_intelligence_pipeline
        cast = {**job.voice_cast, cast_key(speaker): profile_id}
        self._run_stage(
            job,
            lambda target: pipeline.set_voice_cast(target, enabled=True, cast=cast),
            label="saving the voice cast",
            failure="Could not save the voice cast",
        )

    # ---------------------------------------------------------------- references tab

    def _render_references_panel(self, layout: QVBoxLayout, job: VideoJob) -> bool:
        """The ONE place for the video's recurring characters and places: who they are, which scenes they are
        in, their reference pictures (the app picks them, or you upload them), suggestions, and the form to
        add more. In manual mode each appears once as a card with an upload slot and an image-generator prompt
        in the series style."""

        mode_row = QHBoxLayout()
        mode_row.addWidget(QLabel("Reference pictures"))
        mode_select = QComboBox()
        mode_select.addItem(
            "Automatic - the app picks the best frame from generated clips",
            ReferenceMode.AUTO,
        )
        mode_select.addItem(
            "Manual - only pictures you upload are used", ReferenceMode.MANUAL
        )
        mode_select.addItem(
            "Characters only - places are not used", ReferenceMode.CHARACTERS_ONLY
        )
        mode_select.addItem(
            "None - characters and places are not used", ReferenceMode.NONE
        )
        mode_select.setCurrentIndex(max(mode_select.findData(job.reference_mode), 0))
        mode_select.currentIndexChanged.connect(
            lambda _index: self._handle_reference_mode_changed(
                mode_select.currentData()
            )
        )
        self._reference_mode_select = mode_select
        mode_row.addWidget(mode_select, 1)
        layout.addLayout(mode_row)

        if job.reference_mode == ReferenceMode.NONE:
            layout.addWidget(
                small_muted(
                    "None: this project does not use characters and places. No description of one goes "
                    "into a prompt and no picture of one is attached - only the pictures you upload to "
                    "each clip (Clips tab) are sent. Nothing is deleted: choose Automatic or Manual to "
                    "bring them back."
                )
            )

            return False

        bible = bible_in_use(job)

        if bible is None:
            layout.addWidget(
                small_muted(
                    "Requires the continuity bible first (Continuity bible tab)."
                )
            )

            return False

        if job.reference_mode == ReferenceMode.CHARACTERS_ONLY:
            layout.addWidget(
                small_muted(
                    "Characters only: places are not used in this project (no place description in any "
                    "prompt, no place picture). Characters are used like Manual: upload a picture for each "
                    "and mark the scenes they appear in. Nothing is deleted: choose Automatic or Manual to "
                    "bring places back."
                )
            )

        if self._reference_message:
            layout.addWidget(small_muted(self._reference_message))

        if job.reference_mode == ReferenceMode.AUTO:
            layout.addWidget(
                small_muted(
                    "Automatic: after a clip is generated the app takes the best frame of each character "
                    "or place on screen and attaches it to later scenes. Switch to Manual to supply your own."
                )
            )
            self._render_generated_identities(layout, job, bible)
            layout.addWidget(separator())
            self._render_recurring_identities_section(layout, job)

            return False

        layout.addWidget(
            small_muted(
                "Manual: the app takes no reference by itself. Upload a picture for each character or "
                "place below (make it with your image generator using the prompt shown) and say which "
                "scenes it appears in - it is then attached to those scenes. A character or place with "
                "no picture is described in words only."
            )
        )

        missing = missing_pictures(job)

        if missing:
            layout.addWidget(
                small_muted(
                    "No picture yet for: "
                    + "; ".join(
                        f"{item.name} (scenes {format_scene_numbers(item.scenes)})"
                        for item in missing
                    )
                )
            )

        valid_numbers = {scene.scene_number for scene in job.scenes}

        for identity in bible.identities:
            scenes_now = self._recurring_identity_service.scenes_of(job, identity.name)
            layout.addWidget(separator())
            layout.addWidget(
                badge(f"{identity.entity_type.value.title()}: {identity.name}")
            )
            layout.addWidget(small_muted(identity.canonical_description[:300]))

            scenes_row = QHBoxLayout()
            scenes_row.addWidget(QLabel("Scenes"))
            scenes_field = QLineEdit(format_scene_numbers(scenes_now))
            scenes_field.setPlaceholderText("e.g. 1-3, 7")
            scenes_row.addWidget(scenes_field, 1)
            apply_button = button("Apply scenes", variant="ghost")
            apply_button.clicked.connect(
                lambda _checked=False, n=identity.name, f=scenes_field: (
                    self._handle_identity_scenes(n, f.text(), valid_numbers)
                )
            )
            # Enter, or leaving the field, applies the scenes too: a typed list that was never
            # applied attached the picture to nothing (found live, Joan arc).
            scenes_before = format_scene_numbers(scenes_now)
            scenes_field.editingFinished.connect(
                lambda n=identity.name, f=scenes_field, was=scenes_before: (
                    self._apply_scenes_if_changed(n, f.text(), was, valid_numbers)
                )
            )
            # ...and so does stopping for a moment once the list is complete: clicking on an empty part
            # of the window does not take the focus away from the field in Qt, so "click anywhere out of
            # the field" never sent editingFinished (reported again 2026-10-21). An incomplete list ("1-")
            # waits for Enter / leaving the field, which show the problem.
            pause = QTimer(scenes_field)
            pause.setSingleShot(True)
            pause.setInterval(1200)
            pause.timeout.connect(
                lambda n=identity.name, f=scenes_field, was=scenes_before: (
                    self._apply_complete_scenes(n, f.text(), was, valid_numbers)
                )
            )
            scenes_field.textEdited.connect(lambda _text, t=pause: t.start())
            scenes_row.addWidget(apply_button)
            layout.addLayout(scenes_row)
            layout.addLayout(self._reference_status_row(job, identity, scenes_now))

            picture_row = QHBoxLayout()
            upload_button = button("Upload picture", variant="ghost")
            upload_button.clicked.connect(
                lambda _checked=False, n=identity.name: (
                    self._handle_upload_identity_picture(n)
                )
            )
            remove_button = button("Remove picture", variant="ghost")
            remove_button.setEnabled(bool(identity.reference_asset_ids))
            remove_button.clicked.connect(
                lambda _checked=False, n=identity.name: (
                    self._handle_clear_identity_picture(n)
                )
            )
            picture_row.addWidget(upload_button)
            picture_row.addWidget(remove_button)

            if identity.is_manual:
                # A character or place you added yourself can also be edited or deleted.
                edit_button = button("Edit", variant="ghost")
                edit_button.clicked.connect(
                    lambda _checked=False, n=identity.name: self._handle_edit_identity(
                        n
                    )
                )
                delete_button = button("Delete character", variant="ghost")
                delete_button.clicked.connect(
                    lambda _checked=False, n=identity.name: (
                        self._handle_remove_identity(n)
                    )
                )
                picture_row.addWidget(edit_button)
                picture_row.addWidget(delete_button)

            picture_row.addStretch()
            layout.addLayout(picture_row)

            prompt_text = reference_image_prompt(job, identity)
            layout.addWidget(
                small_muted("Image prompt for your generator (in the series style):")
            )
            prompt_box = QTextEdit()
            prompt_box.setReadOnly(True)
            prompt_box.setPlainText(prompt_text)
            prompt_box.setFixedHeight(110)
            layout.addWidget(prompt_box)
            copy_button = button("Copy prompt", variant="ghost")
            copy_button.clicked.connect(
                lambda _checked=False, t=prompt_text, n=identity.name: (
                    self._handle_copy_reference_prompt(t, n)
                )
            )
            layout.addWidget(copy_button, alignment=_LEFT)

        layout.addWidget(separator())
        # Suggestions, the story treatment and the add-one-yourself form (the list itself is above).
        self._render_recurring_identities_section(layout, job, show_identity_list=False)

        return False

    def _handle_reference_mode_changed(self, chosen: object) -> None:
        job = self._current_job()

        try:
            mode = ReferenceMode(chosen)  # Qt hands a str-enum back as its plain value
        except ValueError:
            return

        if job is None or job.reference_mode == mode:
            return

        pipeline = self._content_intelligence_pipeline
        self._reference_message = ""
        previous = job.reference_mode

        def apply(target: VideoJob) -> VideoJob:
            pipeline.set_reference_mode(target, mode)
            self._recompile_if_identities_toggled(target, previous, mode)

            return target

        self._run_stage(
            job,
            apply,
            label="saving the reference mode",
            failure="Could not save the reference mode",
        )

    def _recompile_if_identities_toggled(
        self, job: VideoJob, before: ReferenceMode, after: ReferenceMode
    ) -> None:
        """A mode that lets different identities into the prompts (all, characters only, none) changes
        what every prompt says (descriptions appear or disappear), so the compiled prompts are rebuilt. Deterministic - no Claude call. The scene
        descriptions notice the change on their own (they are stale when a scene's on-screen list changes)
        and are rewritten by "Write detailed scene text"."""

        if identity_scope(before) == identity_scope(after):
            return

        try:
            self._recompile_prompts_if_present(job)
        except RuntimeError:
            # nothing to compile yet (no shot plan or bible): the new mode is read when it is
            pass

    def _apply_complete_scenes(
        self, name: str, text: str, previous: str, valid_numbers: set[int]
    ) -> None:
        try:
            parse_scene_numbers(text, valid_numbers)
        except ValueError:
            return

        self._apply_scenes_if_changed(name, text, previous, valid_numbers)

    def _apply_scenes_if_changed(
        self, name: str, text: str, previous: str, valid_numbers: set[int]
    ) -> None:
        if " ".join(text.split()) == " ".join(previous.split()):
            return

        self._handle_identity_scenes(name, text, valid_numbers)

    def _handle_identity_scenes(
        self, name: str, text: str, valid_numbers: set[int]
    ) -> None:
        job = self._current_job()

        if job is None:
            return

        if self._is_busy(job):
            self._pending_identity_scenes.setdefault(job.id, {})[name] = text

            return

        try:
            scenes = parse_scene_numbers(text, valid_numbers)
        except ValueError as error:
            self._reference_message = str(error)
            self.refresh(job)

            return

        def runner(target: VideoJob) -> VideoJob:
            set_scenes_of(target, name, scenes)
            self._recompile_prompts_if_present(target)

            return target

        self._reference_message = f"{name} is now marked in scene(s) {format_scene_numbers(scenes) or 'none'}."
        self._run_stage(
            job,
            runner,
            label=f"scenes for {name}",
            failure=f"Could not set the scenes for {name}",
        )

    def _handle_clear_identity_picture(self, name: str) -> None:
        job = self._current_job()

        if job is None:
            return

        def runner(target: VideoJob) -> VideoJob:
            clear_picture(target, name)
            self._recompile_prompts_if_present(target)

            return target

        self._run_stage(
            job,
            runner,
            label=f"removing the picture of {name}",
            failure=f"Could not remove the picture of {name}",
        )

    def _handle_copy_reference_prompt(self, text: str, name: str) -> None:
        clipboard = QApplication.clipboard()

        if clipboard is not None:
            clipboard.setText(text)

        self._reference_message = f"Copied the image prompt for {name}."
        job = self._current_job()

        if job is not None:
            self.refresh(job)

    def _render_scene_merge_controls(self, layout: QVBoxLayout, job: VideoJob) -> None:
        """The switch to read BEFORE running scene planning: fold short neighbouring scenes into
        fewer, longer clips (fewer clips to generate). Off = planning works exactly as before.
        """

        merge_box = QCheckBox("Merge short scenes into fewer, longer clips")
        merge_box.setChecked(job.merge_short_scenes)
        beats_box = QCheckBox("Keep one-line beats as their own scene")
        beats_box.setChecked(job.keep_beat_lines)
        beats_box.setEnabled(job.merge_short_scenes)
        self._merge_short_scenes_box = merge_box
        self._keep_beat_lines_box = beats_box

        def save_choice() -> None:
            self._handle_scene_merge_changed(
                merge_box.isChecked(), beats_box.isChecked()
            )

        merge_box.toggled.connect(lambda _checked: save_choice())
        beats_box.toggled.connect(lambda _checked: save_choice())
        if job.short_scenes:
            merge_box.setEnabled(False)
            beats_box.setEnabled(False)
            layout.addWidget(
                small_muted(
                    "Merging is off while Scene length is Short (Project settings): short scenes "
                    "and merged scenes pull in opposite directions."
                )
            )

        layout.addWidget(merge_box)
        layout.addWidget(beats_box)
        layout.addWidget(
            small_muted(
                "Off: scenes are planned as usual. On: neighbouring scenes whose narration is "
                "short are joined, as long as they still fit one clip. Spoken exchanges are "
                "never merged. Takes effect the next time you run scene planning."
            )
        )

        if job.merge_short_scenes:
            counts = self._content_intelligence_pipeline.preview_scene_merge(job)

            if counts is not None:
                normal, merged = counts
                layout.addWidget(
                    small_muted(
                        f"Preview: {normal} scenes planned as usual, {merged} with merging "
                        f"({normal - merged} fewer clips to generate)."
                    )
                )

        if job.scenes:
            layout.addWidget(
                small_muted(
                    "Scenes are already planned. Running scene planning again replaces them, so "
                    "the look guide, shot plan, scene details and visuals built on the old scenes "
                    "need to be rebuilt."
                )
            )

        layout.addWidget(separator())

    def _handle_scene_merge_changed(self, enabled: bool, keep_beats: bool) -> None:
        job = self._current_job()

        if job is None:
            return

        pipeline = self._content_intelligence_pipeline

        self._run_stage(
            job,
            lambda target: pipeline.set_scene_merge(
                target, enabled=enabled, keep_beats=keep_beats
            ),
            label="saving the scene merge choice",
            failure="Could not save the scene merge choice",
        )

    def _render_scene_planning_panel(self, layout: QVBoxLayout, job: VideoJob) -> bool:
        self._render_scene_merge_controls(layout, job)

        if not job.scenes:
            can_run = job.generated_script is not None
            layout.addWidget(
                small_muted(
                    "Not started." if can_run else "Requires a generated script first."
                )
            )

            return can_run

        layout.addWidget(badge(f"{len(job.scenes)} scene(s)"))

        for scene in job.scenes:
            tag = scene.narrative_function or "legacy"
            layout.addWidget(
                small_muted(
                    f"[{tag}] {scene.title} · {scene.estimated_duration_seconds}s · "
                    f"{scene.camera_direction}"
                )
            )

        return True

    # ------------------------------------------------------------- scene visuals

    def _render_scene_visuals_panel(self, layout: QVBoxLayout, job: VideoJob) -> bool:
        """What each scene should SHOW, in the operator's own words: pasted as a table (narration
        and on-screen columns, matched to the scenes by their narration text) or typed per scene.
        A scene with no visual is described from its narration, as before."""

        if not job.scenes:
            layout.addWidget(small_muted("Requires scene planning first."))

            return False

        layout.addWidget(
            small_muted(
                "Say what each scene should SHOW (a figure in a doorway, a creature half seen). "
                "Paste a table of narration and on-screen description, or type it under a scene "
                "below. Scenes you leave empty are described from their narration."
            )
        )

        layout.addWidget(
            small_muted(
                "Or let Claude write them. It fills only the empty boxes below, nothing is saved "
                "until you press Save visuals, and a scene it would show plainly stays empty."
            )
        )
        range_row = QHBoxLayout()
        range_select = QComboBox()
        range_select.addItem(
            "Stay with the story - only what the script says", VisualRange.STORY_ONLY
        )
        range_select.addItem(
            "Cinematic - add glimpses and atmosphere that serve the genre",
            VisualRange.CINEMATIC,
        )
        chosen_range = self._visual_range or default_range_for(job.genre_id)
        range_select.setCurrentIndex(max(range_select.findData(chosen_range), 0))
        range_select.currentIndexChanged.connect(
            lambda _index: setattr(self, "_visual_range", range_select.currentData())
        )
        self._visual_range_select = range_select
        write_button = button("Write visuals with Claude", variant="primary")
        write_button.clicked.connect(self._handle_write_visuals)
        range_row.addWidget(range_select)
        range_row.addWidget(write_button)
        range_row.addStretch()
        layout.addLayout(range_row)

        if self._visual_info:
            layout.addWidget(small_muted(self._visual_info))

        layout.addWidget(separator())

        paste = QTextEdit()
        paste.setPlaceholderText(
            "Paste the table here - columns: narration, then what is on screen. A header row "
            "and a number column are fine; rows are matched to scenes by their narration."
        )
        paste.setFixedHeight(130)
        # Plain text only: a table copied from a page pastes as a rendered rich-text table whose
        # cells then read back as separate lines, with nothing between the columns.
        paste.setAcceptRichText(False)
        paste.setPlainText(self._visual_paste_text)
        paste.textChanged.connect(
            lambda: setattr(self, "_visual_paste_text", paste.toPlainText())
        )
        self._visual_paste_editor = paste
        layout.addWidget(paste)

        match_row = QHBoxLayout()
        match_button = button("Match to scenes", variant="primary")
        match_button.clicked.connect(self._handle_match_visuals)
        match_row.addWidget(match_button)
        match_row.addStretch()
        layout.addLayout(match_row)

        if self._visual_message:
            layout.addWidget(status_label(self._visual_message, role="warning"))

        if self._visual_match is not None:
            self._render_visual_match_preview(layout)

        layout.addWidget(separator())
        self._render_scene_visual_editors(layout, job)

        return True

    def _render_visual_match_preview(self, layout: QVBoxLayout) -> None:
        """What needs the operator's attention after "Match to scenes". The matched visuals
        themselves are already in the scene boxes below (unsaved until "Save visuals").
        """

        match = self._visual_match

        if match is None:
            return

        placed = [r for r in match.results if r.is_placed]
        unplaced = match.unplaced

        layout.addWidget(
            badge(
                f"{len(placed)} of {len(match.results)} row(s) placed · "
                f"{len(unplaced)} not found · "
                f"{len(match.scenes_without_visual)} scene(s) without a visual"
            )
        )
        layout.addWidget(
            small_muted(
                "The scene boxes below are filled with the matches and are not saved yet - "
                "read or edit them, then press Save visuals."
            )
        )

        for result in match.results:
            if (
                result.status in (RowStatus.PARTIAL, RowStatus.SPANS)
                and result.is_placed
            ):
                layout.addWidget(
                    small_muted(
                        f"Row {result.row.index} is "
                        f"{'only partly in' if result.status == RowStatus.PARTIAL else 'spread over'} "
                        f"scene(s) {format_scene_numbers(result.scene_numbers)} - check it."
                    )
                )

        if match.crowded_scenes:
            layout.addWidget(
                status_label(
                    f"Scene(s) {format_scene_numbers(match.crowded_scenes)} received several "
                    "rows - one clip cannot show that many beats; the first and last will "
                    "carry most weight.",
                    role="warning",
                )
            )

        self._visual_assign_selects = {}

        for result in unplaced:
            nearest = (
                f"nearest scene {result.nearest_scene} ({result.similarity:.0%} of its words)"
                if result.nearest_scene is not None
                else "no similar scene"
            )
            what = (
                "found earlier in the script than the row before it"
                if result.status == RowStatus.OUT_OF_ORDER
                else "not found in the script"
            )
            layout.addWidget(
                status_label(
                    f"Row {result.row.index} {what} ({nearest}): "
                    f"{result.row.narration[:90]}",
                    role="warning",
                )
            )
            assign_row = QHBoxLayout()
            select = QComboBox()

            for scene in match.scenes:
                select.addItem(f"Scene {scene.scene_number}", scene.scene_number)

            if result.nearest_scene is not None:
                index = select.findData(result.nearest_scene)
                select.setCurrentIndex(max(index, 0))

            self._visual_assign_selects[result.row.index] = select
            assign_button = button("Use this scene", variant="ghost")
            assign_button.clicked.connect(
                lambda _checked=False, i=result.row.index: (
                    self._handle_assign_visual_row(i)
                )
            )
            assign_row.addWidget(select)
            assign_row.addWidget(assign_button)
            assign_row.addStretch()
            layout.addLayout(assign_row)

        discard_button = button("Clear the matches", variant="ghost")
        discard_button.clicked.connect(self._handle_discard_visual_match)
        layout.addWidget(discard_button, alignment=_LEFT)

    def _render_scene_visual_editors(self, layout: QVBoxLayout, job: VideoJob) -> None:
        plan = job.scene_visual_plan
        current = job.current_scene_visuals
        stale = plan.stale_scene_numbers(job.scenes) if plan is not None else []

        layout.addWidget(
            badge(f"{len(current)} of {len(job.scenes)} scene(s) have a visual")
        )

        for warning in job.warnings:
            if warning.startswith(SHOW_WARNING_PREFIX):
                layout.addWidget(
                    status_label(warning[len(SHOW_WARNING_PREFIX) :], role="warning")
                )

        if stale:
            layout.addWidget(
                status_label(
                    f"The narration of scene(s) {format_scene_numbers(stale)} changed after "
                    "their visual was written - those visuals are ignored until you paste "
                    "or type them again.",
                    role="warning",
                )
            )

        shot_plan = job.cinematic_shot_plan
        revision = plan.revision if plan is not None else ""

        if shot_plan is not None and shot_plan.visual_revision != revision:
            behind = (
                "The shot plan and the written scene text were made with visuals that have "
                "since been removed or changed. The compiled prompts already follow the "
                'visuals saved now; use "Save and rebuild" (or regenerate the shot plan and '
                "the scene text) so the rest follows."
                if plan is None
                else "The shot plan and the written scene text were made before these "
                'visuals. The compiled prompts already carry them; use "Save and '
                'rebuild" (or regenerate the shot plan and the scene text) so the '
                "rest follows."
            )
            layout.addWidget(status_label(behind, role="warning"))

        unsaved = [
            scene.scene_number
            for scene in job.scenes
            if self._visual_drafts.get(
                scene.scene_number, current.get(scene.scene_number, "")
            ).strip()
            != current.get(scene.scene_number, "").strip()
        ]

        if unsaved:
            layout.addWidget(
                status_label(
                    f"The box(es) of scene(s) {format_scene_numbers(unsaved)} hold text that "
                    'is not saved yet. Press "Save visuals" (or "Save and rebuild") to keep '
                    "it.",
                    role="warning",
                )
            )

        self._visual_editors = {}

        for scene in sorted(job.scenes, key=lambda s: s.scene_number):
            number = scene.scene_number
            excerpt = scene.narration
            excerpt = excerpt if len(excerpt) <= 90 else excerpt[:87] + "..."
            layout.addWidget(
                small_muted(
                    f"Scene {number} - {scene.estimated_duration_seconds}s - {excerpt}"
                )
            )
            old = plan.entry_for(number) if plan is not None else None

            if number in stale and old is not None:
                layout.addWidget(
                    small_muted(f"Earlier visual (narration has changed): {old.text}")
                )

            editor = QTextEdit()
            editor.setPlaceholderText(
                "What should this scene show? Leave empty to describe it from the narration."
            )
            editor.setFixedHeight(64)
            editor.setPlainText(
                self._visual_drafts.get(number, current.get(number, ""))
            )
            editor.textChanged.connect(
                lambda n=number, e=editor: self._visual_drafts.__setitem__(
                    n, e.toPlainText()
                )
            )
            self._visual_editors[number] = editor
            layout.addWidget(editor)

        # The result of the last Write / Check action, repeated here: the buttons are far below the
        # top of a long list of boxes, and a message only at the top was never seen (live, 2026-10-14).
        if self._visual_info:
            layout.addWidget(status_label(self._visual_info, role="success"))

        row = QHBoxLayout()
        save_button = button("Save visuals", variant="primary")
        save_button.clicked.connect(lambda: self._handle_save_visuals(False))
        rebuild_button = button(
            "Save and rebuild shots, scene text and prompts", variant="ghost"
        )
        rebuild_button.clicked.connect(lambda: self._handle_save_visuals(True))
        improve_button = button("Check and improve visuals", variant="ghost")
        improve_button.clicked.connect(self._handle_improve_visuals)
        clear_button = button("Remove all visuals", variant="ghost")
        clear_button.setEnabled(plan is not None)
        clear_button.clicked.connect(self._handle_clear_visuals)
        row.addWidget(save_button)
        row.addWidget(rebuild_button)
        row.addWidget(improve_button)

        if self._visual_before_improve:
            undo_button = button("Undo the improvements", variant="ghost")
            undo_button.clicked.connect(self._handle_undo_improvements)
            row.addWidget(undo_button)

        row.addWidget(clear_button)
        row.addStretch()
        layout.addLayout(row)

    def _box_text(self, job: VideoJob, scene_number: int) -> str:
        """What a scene's visual box holds right now (typed text, else a draft, else the saved one)."""

        editor = self._visual_editors.get(scene_number)

        if editor is not None:
            return editor.toPlainText().strip()

        return self._visual_drafts.get(
            scene_number, job.current_scene_visuals.get(scene_number, "")
        ).strip()

    def _handle_write_visuals(self) -> None:
        """Ask Claude to write the visual of every scene whose box is empty. The proposals go into
        the boxes unsaved; a box the operator filled, or a saved visual, is never touched.
        """

        job = self._current_job()

        if job is None:
            return

        empty = [
            scene.scene_number
            for scene in sorted(job.scenes, key=lambda s: s.scene_number)
            if not self._box_text(job, scene.scene_number)
        ]

        if not empty:
            self._visual_info = "Every scene already has a visual. Clear a box to have Claude write that one again."
            self.refresh(job)

            return

        selected = self._visual_range or default_range_for(job.genre_id)
        asked = list(empty)
        proposals: dict[int, str] = {}

        def runner(target: VideoJob) -> VideoJob:
            proposals.update(
                self._content_intelligence_pipeline.write_scene_visuals(
                    target, visual_range=selected, scene_numbers=asked
                )
            )

            return target

        def done() -> None:
            current_job = self._current_job()

            if current_job is None:
                return

            applied = 0

            for number, text in proposals.items():
                # The boxes were just redrawn: only a box that is STILL empty receives a proposal.
                if not self._box_text(current_job, number):
                    self._visual_drafts[number] = text
                    applied += 1

            plain = len(asked) - len(proposals)
            self._visual_info = (
                f"Claude wrote {applied} visual(s) into the empty boxes - read or edit them, then press "
                "Save visuals. "
                + (
                    f"{plain} scene(s) were left empty because Claude would show them plainly; they are "
                    "described from their narration."
                    if plain > 0
                    else ""
                )
            ).strip()
            self.refresh(current_job)

        self._run_stage(
            job,
            runner,
            label="writing the scene visuals",
            failure="Could not write the scene visuals",
            retry=self._handle_write_visuals,
            on_done=done,
        )

    def _handle_improve_visuals(self) -> None:
        """Check the visuals in the boxes (free) and, when some have problems a video generator cannot
        use, have Claude rewrite ONLY those scenes (one short call). The rewrites go into the boxes
        unsaved and can be undone; a box edited while Claude was working is left alone.
        """

        job = self._current_job()

        if job is None:
            return

        texts = {
            scene.scene_number: self._box_text(job, scene.scene_number)
            for scene in job.scenes
        }
        texts = {number: text for number, text in texts.items() if text}

        if not texts:
            self._visual_info = (
                "There are no visuals to check yet. Write, paste or type some first."
            )
            self.refresh(job)

            return

        flagged = self._content_intelligence_pipeline.check_scene_visuals(texts)

        if not flagged:
            self._visual_info = (
                f"Checked {len(texts)} visual(s): no problems found (editing words, text in the picture, "
                "too long, several moments in one clip, references to another scene, repeated effects)."
            )
            self.refresh(job)

            return

        results: dict[int, str] = {}

        def runner(target: VideoJob) -> VideoJob:
            rewritten, _issues = (
                self._content_intelligence_pipeline.improve_scene_visuals(target, texts)
            )
            results.update(rewritten)

            return target

        def done() -> None:
            current_job = self._current_job()

            if current_job is None:
                return

            before: dict[int, str] = {}

            for number, new_text in results.items():
                # Only a box still holding what was checked is replaced.
                if self._box_text(current_job, number) == texts[number]:
                    before[number] = texts[number]
                    self._visual_drafts[number] = new_text

            self._visual_before_improve = before
            unresolved = [n for n in flagged if n not in before]
            kinds = sorted(
                {issue.kind.value for issues in flagged.values() for issue in issues}
            )
            self._visual_info = (
                f"Checked {len(texts)} visual(s): {len(flagged)} had problems ({', '.join(kinds)}). "
                f"Claude rewrote {len(before)} scene(s) ({format_scene_numbers(list(before))}) into the "
                "boxes - not saved yet; press Undo to bring the originals back."
                if before
                else f"Checked {len(texts)} visual(s): {len(flagged)} had problems ({', '.join(kinds)}), "
                "but Claude could not improve them."
            )

            if before and unresolved:
                self._visual_info += f" Scene(s) {format_scene_numbers(unresolved)} still have problems - edit them by hand."

            self.refresh(current_job)

        self._run_stage(
            job,
            runner,
            label="improving the scene visuals",
            failure="Could not improve the scene visuals",
            retry=self._handle_improve_visuals,
            on_done=done,
        )

    def _handle_undo_improvements(self) -> None:
        job = self._current_job()

        if job is None or not self._visual_before_improve:
            return

        for number, text in self._visual_before_improve.items():
            self._visual_drafts[number] = text

        restored = format_scene_numbers(list(self._visual_before_improve))
        self._visual_before_improve = {}
        self._visual_info = f"Brought back the original visuals of scene(s) {restored}."
        self.refresh(job)

    def _handle_match_visuals(self) -> None:
        job = self._current_job()

        if job is None:
            return

        try:
            rows = self._scene_visual_matcher.parse(self._visual_paste_text)
        except ValueError as error:
            self._visual_message = str(error)
            self._visual_match = None
            self._visual_match_plan = None
            self.refresh(job)

            return

        self._visual_message = ""
        self._visual_match = self._scene_visual_matcher.match(rows, job.scenes)
        self._fill_boxes_from_match()
        self.refresh(job)

    def _fill_boxes_from_match(self) -> None:
        """Put every matched visual into its scene's box (unsaved). A scene the table did not
        reach keeps whatever its box holds."""

        match = self._visual_match

        if match is None:
            return

        self._visual_match_plan = match.to_plan()

        for entry in self._visual_match_plan.visuals:
            self._visual_drafts[entry.scene_number] = entry.text

    def _handle_assign_visual_row(self, row_index: int) -> None:
        job = self._current_job()
        select = self._visual_assign_selects.get(row_index)

        if job is None or self._visual_match is None or select is None:
            return

        self._visual_match.assign(row_index, int(select.currentData()))
        # Only the scenes the match covers are refilled; text typed into other boxes stays.
        self._fill_boxes_from_match()
        self.refresh(job)

    def _handle_discard_visual_match(self) -> None:
        job = self._current_job()
        self._visual_match = None
        self._visual_match_plan = None
        self._visual_message = ""
        self._visual_drafts = {}

        if job is not None:
            self.refresh(job)

    def _plan_from_editors(self, job: VideoJob) -> SceneVisualPlan:
        """The plan the per-scene boxes now describe; the very same plan object when nothing
        changed, so the shot plan is not wrongly reported as behind."""

        existing = {
            v.scene_number: v
            for v in (job.scene_visual_plan.visuals if job.scene_visual_plan else [])
        }
        matched = {
            v.scene_number: v
            for v in (
                self._visual_match_plan.visuals if self._visual_match_plan else []
            )
        }
        current = job.current_scene_visuals
        by_number = {s.scene_number: s for s in job.scenes}
        visuals: list[SceneVisual] = []

        for number in sorted(self._visual_editors):
            text = " ".join(self._visual_editors[number].toPlainText().split())

            if not text:
                continue

            text = text[:MAX_VISUAL_CHARACTERS]
            old = existing.get(number)

            if old is not None and current.get(number) == text:
                visuals.append(old)
            elif number in matched and matched[number].text == text:
                visuals.append(matched[number])  # as pasted: not "hand edited"
            else:
                visuals.append(
                    SceneVisual(
                        scene_number=number,
                        text=text,
                        narration_key=narration_key(by_number[number].narration),
                        hand_edited=True,
                    )
                )

        if (
            job.scene_visual_plan is not None
            and visuals == job.scene_visual_plan.visuals
        ):
            return job.scene_visual_plan

        return SceneVisualPlan(visuals=visuals)

    def _handle_save_visuals(self, rebuild: bool) -> None:
        job = self._current_job()

        if job is None:
            return

        self._store_scene_visuals(job, self._plan_from_editors(job), rebuild=rebuild)

    def _handle_clear_visuals(self) -> None:
        job = self._current_job()

        if job is None:
            return

        self._store_scene_visuals(job, None, rebuild=False)

    def _store_scene_visuals(
        self, job: VideoJob, plan: SceneVisualPlan | None, *, rebuild: bool
    ) -> None:
        pipeline = self._content_intelligence_pipeline

        def runner(target: VideoJob) -> VideoJob:
            pipeline.apply_scene_visuals(target, plan)

            if rebuild:
                pipeline.rebuild_for_scene_visuals(target)

            return target

        def done() -> None:
            self._visual_match = None
            self._visual_match_plan = None
            self._visual_message = ""
            self._visual_drafts = {}

        self._run_stage(
            job,
            runner,
            label=(
                "saving the scene visuals and rebuilding"
                if rebuild
                else "saving the scene visuals"
            ),
            failure="Could not save the scene visuals",
            retry=lambda: self._store_scene_visuals(job, plan, rebuild=rebuild),
            on_done=done,
        )

    def _render_production_readiness_panel(
        self, layout: QVBoxLayout, job: VideoJob
    ) -> bool:
        """
        Content Studio Redesign, Phase 16: "Production Enrichment
        review screen" - most of this phase's directive-generation
        deliverables already run identically for any script via the
        pre-existing continuity bible / scene planning / genre
        directive machinery; this panel is specifically the
        ambiguity-registry + readiness-summary piece that's genuinely
        new. "Run production readiness" (the generic per-stage button
        below) triggers ambiguity detection.
        """

        if job.generated_script is None:
            layout.addWidget(small_muted("Requires a generated script first."))

            return False

        readiness = (
            self._content_intelligence_pipeline.compute_script_production_readiness(job)
        )

        layout.addWidget(
            status_label(
                "Ready for production" if readiness.is_ready else "Not yet ready",
                role="success" if readiness.is_ready else "warning",
            )
        )
        layout.addWidget(
            small_muted(
                f"Continuity bible: {'yes' if readiness.has_continuity_bible else 'no'} "
                f"· Scenes: {readiness.scene_count}"
            )
        )

        if not job.production_ambiguities:
            layout.addWidget(
                small_muted(
                    "No ambiguities detected yet - run production readiness "
                    "to check."
                )
            )

            return True

        for ambiguity in job.production_ambiguities:
            critical_tag = (
                " [continuity-critical]" if ambiguity.continuity_critical else ""
            )

            if ambiguity.status.value != "unresolved":
                layout.addWidget(
                    small_muted(
                        f"[{ambiguity.status.value}]{critical_tag} "
                        f"{ambiguity.description} -> {ambiguity.resolution_note}"
                    )
                )

                continue

            layout.addWidget(small_muted(f"{critical_tag} {ambiguity.description}"))

            resolve_row = QHBoxLayout()
            note_input = QLineEdit()
            note_input.setPlaceholderText("Resolution note...")
            resolve_row.addWidget(note_input)

            resolve_manually_button = button("Resolve manually", variant="ghost")
            resolve_manually_button.clicked.connect(
                lambda _checked=False, aid=ambiguity.id, inp=note_input: (
                    self._handle_resolve_ambiguity_manually(aid, inp)
                )
            )
            resolve_row.addWidget(resolve_manually_button)

            let_ai_decide_button = button("Let AI decide", variant="ghost")
            let_ai_decide_button.clicked.connect(
                lambda _checked=False, aid=ambiguity.id: (
                    self._handle_resolve_ambiguity_by_ai(aid)
                )
            )
            resolve_row.addWidget(let_ai_decide_button)

            layout.addLayout(resolve_row)

        return True

    def _handle_resolve_ambiguity_manually(
        self, ambiguity_id: UUID, note_input: QLineEdit
    ) -> None:
        note = note_input.text().strip()

        if not note:
            return

        job = self._current_job()

        if job is None:
            return

        try:
            self._content_intelligence_pipeline.run_resolve_ambiguity_manually(
                job, ambiguity_id=ambiguity_id, note=note
            )
        except ValueError as error:
            self._record_error(job, f"Could not resolve ambiguity: {error}")

            return

        self._on_change()

    def _handle_resolve_ambiguity_by_ai(self, ambiguity_id: UUID) -> None:
        job = self._current_job()

        if job is None:
            return

        try:
            self._content_intelligence_pipeline.run_resolve_ambiguity_by_ai(
                job, ambiguity_id=ambiguity_id
            )
        except (RuntimeError, ValueError) as error:
            self._record_error(job, f"Could not resolve ambiguity: {error}")

            return

        self._on_change()

    def _handle_show_all_stages_toggled(self, checked: bool) -> None:
        self._show_all_ci_stages = checked
        job = self._current_job()

        if job is not None:
            self.refresh(job)

    def _handle_select_ci_stage(self, index: int) -> None:
        self._selected_ci_stage_index = index
        job = self._current_job()

        if job is not None:
            self.refresh(job)

    def _handle_run_ci_stage(self, stage_key: str) -> None:
        job = self._current_job()

        if job is None or stage_key in _PANEL_ONLY_STAGES:
            # A panel-only stage has its own buttons; there is nothing to run here.
            return

        runners: dict[str, Callable[[VideoJob], VideoJob]] = {
            "audience_promise": self._content_intelligence_pipeline.run_audience_promise,
            "research_plan": self._content_intelligence_pipeline.run_research_plan,
            "research": self._content_intelligence_pipeline.run_research,
            "story_angles": self._content_intelligence_pipeline.run_story_angles,
            "narrative_architecture": (
                self._content_intelligence_pipeline.run_narrative_architecture
            ),
            "retention_audit": self._content_intelligence_pipeline.run_retention_audit,
            "hooks": self._content_intelligence_pipeline.run_hooks,
            "writing_directives": (
                self._content_intelligence_pipeline.run_writing_directives
            ),
            "script": self._content_intelligence_pipeline.run_script,
            "continuity_bible": self._content_intelligence_pipeline.run_continuity_bible,
            "editorial_critique": (
                self._content_intelligence_pipeline.run_editorial_critique
            ),
            "quality_gate": self._content_intelligence_pipeline.run_quality_gate,
            "revision": self._content_intelligence_pipeline.run_revision,
            "packaging_hypothesis": (
                self._content_intelligence_pipeline.run_packaging_hypothesis
            ),
            "scene_planning": self._content_intelligence_pipeline.run_scene_planning,
            "production_readiness": (
                self._content_intelligence_pipeline.run_production_ambiguity_detection
            ),
        }

        self._run_stage(
            job,
            runners[stage_key],
            label=stage_key.replace("_", " "),
            failure="Content Intelligence stage failed",
            retry=lambda: self._handle_run_ci_stage(stage_key),
        )

    def _handle_toggle_script_version_lock(self) -> None:
        job = self._current_job()

        if job is None or job.script_version_history is None:
            return

        history = job.script_version_history
        current = history.current_version
        service = self._content_intelligence_pipeline.script_version_service

        try:
            if current.locked:
                job.script_version_history = service.unlock_version(
                    history=history, version_number=current.version_number
                )
            else:
                job.script_version_history = service.lock_version(
                    history=history, version_number=current.version_number
                )
        except ValueError as error:
            self._record_error(
                job,
                f"Could not update script version lock: {error}",
                on_retry=self._handle_toggle_script_version_lock,
            )

            return

        self._on_change()

    def _handle_script_selection_edit(
        self, segment_number: int, operation: SelectionEditOperation
    ) -> None:
        self._apply_script_selection_edit(
            segment_number, operation, custom_instruction=None
        )

    def _handle_script_custom_selection_edit(
        self, segment_number: int, instruction_input: QLineEdit
    ) -> None:
        instruction = instruction_input.text().strip()

        if not instruction:
            return

        self._apply_script_selection_edit(
            segment_number,
            SelectionEditOperation.CUSTOM,
            custom_instruction=instruction,
        )
        instruction_input.clear()

    def _apply_script_selection_edit(
        self,
        segment_number: int,
        operation: SelectionEditOperation,
        *,
        custom_instruction: str | None,
    ) -> None:
        """
        Content Studio Redesign, Phase 12: apply one selection-scoped
        AI edit action. selected_text comes from whatever is currently
        highlighted in that segment's editor - QTextEdit represents a
        selection spanning multiple paragraphs with a U+2029 separator
        instead of "\\n", so that's normalized back before it reaches
        the "must be an exact substring of the narration" check in
        ScriptSelectionEditService.
        """

        job = self._current_job()

        if job is None or job.generated_script is None:
            return

        editor = self._script_segment_editors.get(segment_number)
        selected_text = None

        if editor is not None:
            raw_selection = (
                editor.textCursor().selectedText().replace(" ", "\n").strip()
            )
            selected_text = raw_selection or None

        try:
            request = SelectionEditRequest(
                segment_number=segment_number,
                operation=operation,
                selected_text=selected_text,
                custom_instruction=custom_instruction,
            )
            self._content_intelligence_pipeline.run_script_selection_edit(
                job, request=request
            )
        except (RuntimeError, ValueError) as error:
            self._record_error(
                job,
                f"Selection edit failed: {error}",
                on_retry=lambda: self._apply_script_selection_edit(
                    segment_number, operation, custom_instruction=custom_instruction
                ),
            )

            return

        self._on_change()

    def _handle_save_script_segment_edit(self, segment_number: int) -> None:
        """
        Record a person's own directly typed rewrite as a manual-edit
        version - no LLM call, unlike the selection-action buttons
        above. A no-op when the text is unchanged.

        The Save button itself is never rendered while locked (see
        _render_ci_script_panel), but this checks again directly -
        Phase 14: "Cannot silently edit locked script" means this
        handler must refuse on its own, not only rely on the button
        it's normally reached through being hidden.
        """

        job = self._current_job()

        if job is None or job.generated_script is None:
            return

        if (
            job.script_version_history is not None
            and job.script_version_history.is_locked
        ):
            return

        editor = self._script_segment_editors.get(segment_number)

        if editor is None:
            return

        new_text = editor.toPlainText().strip()

        if not new_text:
            return

        segments = job.generated_script.segments
        target = next(
            (
                segment
                for segment in segments
                if segment.segment_number == segment_number
            ),
            None,
        )

        if target is None or target.narration == new_text:
            return

        revised_target = target.model_copy(update={"narration": new_text})
        revised_segments = [
            revised_target if segment.segment_number == segment_number else segment
            for segment in segments
        ]
        job.generated_script = job.generated_script.model_copy(
            update={"segments": revised_segments}
        )

        if job.script_version_history is not None:
            service = self._content_intelligence_pipeline.script_version_service

            try:
                job.script_version_history = service.add_manual_edit(
                    history=job.script_version_history,
                    revised_script=job.generated_script,
                    change_summary=f"Segment {segment_number}: manual text edit.",
                )
            except ValueError as error:
                self._record_error(
                    job,
                    f"Could not save the edit: {error}",
                    on_retry=lambda: self._handle_save_script_segment_edit(
                        segment_number
                    ),
                )

                return

        # The prior critique/quality report describes the pre-edit
        # script - clear both, matching every other script-mutating
        # pipeline path (Phase 13: invalidation applies uniformly).
        job.editorial_critique = None
        job.script_quality_report = None

        # Found via external audit: this GUI-only, non-LLM path never
        # called InvalidationService, unlike run_revision()/
        # run_script_selection_edit()/run_script_restore() right next
        # to it - a person could retype a segment's narration after
        # scenes/clips/timelines/render already existed and none of
        # them would be flagged stale. Matching every other
        # script-mutating path for real now, not just in a comment.
        self._content_intelligence_pipeline.invalidation_service.on_script_changed(
            job,
            reason=(f"Segment {segment_number}'s narration was manually edited."),
        )

        self._on_change()

    def _handle_restore_script_version(self, version_number: int) -> None:
        job = self._current_job()

        if job is None:
            return

        try:
            self._content_intelligence_pipeline.run_script_restore(
                job, version_number=version_number
            )
        except (RuntimeError, ValueError) as error:
            self._record_error(
                job,
                f"Could not restore version {version_number}: {error}",
                on_retry=lambda: self._handle_restore_script_version(version_number),
            )

            return

        self._on_change()

    def _handle_compare_script_versions(self) -> None:
        job = self._current_job()

        if (
            job is None
            or job.script_version_history is None
            or self._script_compare_from is None
            or self._script_compare_to is None
        ):
            return

        from_number = self._script_compare_from.currentData()
        to_number = self._script_compare_to.currentData()

        if from_number is None or to_number is None:
            return

        service = self._content_intelligence_pipeline.script_version_service

        try:
            comparison = service.compare(
                history=job.script_version_history,
                from_version_number=from_number,
                to_version_number=to_number,
            )
        except ValueError as error:
            self._record_error(job, f"Could not compare versions: {error}")

            return

        self._last_script_comparison = comparison
        self._on_change()

    def _handle_ignore_quality_finding(
        self, finding_id: UUID, reason_input: QLineEdit
    ) -> None:
        reason = reason_input.text().strip()

        if not reason:
            return

        job = self._current_job()

        if job is None:
            return

        try:
            self._content_intelligence_pipeline.run_ignore_finding(
                job, finding_id=finding_id, reason=reason
            )
        except (RuntimeError, ValueError) as error:
            self._record_error(job, f"Could not ignore finding: {error}")

            return

        self._on_change()

    def _handle_apply_selected_fixes(self) -> None:
        job = self._current_job()

        if job is None:
            return

        selected_ids = [
            finding_id
            for finding_id, checkbox in self._quality_finding_checkboxes.items()
            if checkbox.isChecked()
        ]

        if not selected_ids:
            return

        try:
            self._content_intelligence_pipeline.run_revision(
                job, finding_ids=selected_ids
            )
        except (RuntimeError, ValueError) as error:
            self._record_error(job, f"Could not apply selected fixes: {error}")

            return

        self._on_change()

    def _handle_fix_all_safe_issues(self) -> None:
        job = self._current_job()

        if job is None or job.script_quality_report is None:
            return

        report = job.script_quality_report
        safe_ids = [
            finding.id
            for finding in report.all_findings
            if finding.is_safe_to_auto_fix and report.resolution_for(finding.id) is None
        ]

        if not safe_ids:
            return

        try:
            self._content_intelligence_pipeline.run_revision(job, finding_ids=safe_ids)
        except (RuntimeError, ValueError) as error:
            self._record_error(job, f"Could not fix safe issues: {error}")

            return

        self._on_change()

    def _handle_return_to_script(self) -> None:
        script_index = next(
            index for index, (key, _label) in enumerate(_CI_STAGES) if key == "script"
        )
        self._handle_select_ci_stage(script_index)

    def _handle_upload_script_file(self) -> None:
        """
        Content Studio Redesign, Phase 15: "paste/upload support" -
        reads a local .txt file's raw text into the same paste box
        Import Script reads from, rather than a separate upload path.
        Real document-format extraction (.docx/.pdf/...) is out of
        scope this pass; plain text covers the common case.
        """

        if self._script_intake_editor is None:
            return

        file_path, _filter = QFileDialog.getOpenFileName(
            self, "Upload script text file", "", "Text files (*.txt)"
        )

        if not file_path:
            return

        try:
            with open(file_path, encoding="utf-8") as handle:
                text = handle.read()
        except OSError as error:
            job = self._current_job()

            if job is not None:
                self._record_error(job, f"Could not read the file: {error}")

            return

        self._script_intake_editor.setPlainText(text)

    def _handle_import_script(self) -> None:
        """
        Content Studio Redesign, Phase 15: "Allow users to bypass
        Content Production while still entering the same professional
        downstream pipeline."
        """

        job = self._current_job()

        if (
            job is None
            or self._script_intake_editor is None
            or self._script_intake_mode_select is None
        ):
            return

        raw_text = self._script_intake_editor.toPlainText().strip()

        if not raw_text:
            return

        mode = self._script_intake_mode_select.currentData()

        if mode is None:
            mode = ScriptIntakeMode.VALIDATE_FOR_PRODUCTION

        try:
            self._content_intelligence_pipeline.run_script_intake(
                job, raw_text=raw_text, mode=mode
            )
        except (RuntimeError, ValueError) as error:
            self._record_error(job, f"Could not import script: {error}")

            return

        # A successful import means job.generated_script now exists,
        # so _render_ci_script_panel stops rendering the intake box at
        # all - clear the draft so a LATER script-unlock-and-reimport
        # doesn't resurface stale, already-imported text.
        self._script_intake_draft_text = ""

        self._on_change()

    def _handle_lock_script(self, override_input: QLineEdit) -> None:
        """
        Content Studio Redesign, Phase 14: "Approve & Lock Script,"
        GUI requirement "Confirmation dialog before lock."
        """

        job = self._current_job()

        if job is None:
            return

        confirmation = QMessageBox.question(
            self,
            "Lock script",
            "Lock the current script version? Once locked, no further "
            "AI or manual edits are possible until it is explicitly "
            "unlocked.",
        )

        if confirmation != QMessageBox.StandardButton.Yes:
            return

        override_reason = override_input.text().strip() or None

        try:
            # provenance is left unset here - run_script_lock() infers
            # EXTERNAL vs INTERNAL from whether this project's script
            # came in through Script Intake (Phase 15) on its own.
            self._content_intelligence_pipeline.run_script_lock(
                job,
                override_reason=override_reason,
            )
        except ValueError as error:
            self._record_error(job, f"Could not lock script: {error}")

            return

        self._on_change()

    def _handle_unlock_script(self) -> None:
        """
        Content Studio Redesign, Phase 14: "Unlock impact analysis" -
        the confirmation lists the real dependent production assets,
        not a generic message.
        """

        job = self._current_job()

        if job is None:
            return

        impact = self._content_intelligence_pipeline.compute_script_unlock_impact(job)
        impact_text = (
            "This will mark the following existing production work as "
            f"stale: {', '.join(impact)}."
            if impact
            else "No downstream production work exists yet - nothing "
            "will be marked stale."
        )

        confirmation = QMessageBox.question(
            self,
            "Unlock script",
            f"Unlock the script for further editing? {impact_text}",
        )

        if confirmation != QMessageBox.StandardButton.Yes:
            return

        try:
            self._content_intelligence_pipeline.run_script_unlock(job)
        except RuntimeError as error:
            self._record_error(job, f"Could not unlock script: {error}")

            return

        self._on_change()

    def _build_legacy_pipeline_notice(self, job: VideoJob) -> None:
        """
        Content Studio Redesign, Phase 19: "Legacy GUI retirement/
        redirect plan." The panels below this notice ("Content
        workflow," "Research," "Script," "Originality review,"
        "Scenes") are the original ContentPipeline - still fully
        functional and deliberately left in place (no destructive
        rewrite, matching this whole redesign's own ground rules), but
        superseded by the Content Intelligence card above for any
        project using it. Rather than hiding or disabling the legacy
        actions - which could strand an in-progress legacy-pipeline
        project mid-flow - this is a plain, always-visible pointer so
        a person opening a new project chooses the current path
        deliberately instead of by accident.

        Suppressed once a project has clearly already committed to one
        path (either pipeline has produced something), since at that
        point the redirect has already served its purpose and would
        just be noise on every refresh.
        """

        if not self._should_show_legacy_pipeline_notice(job):
            return

        frame, layout = card("Which workflow should I use?", icon_name="dashboard")
        layout.addWidget(
            small_muted(
                "Use the Content Intelligence card above - it is the current, "
                "actively developed production path (Audience Promise through "
                "Script Lock). The 'Content workflow'/'Research'/'Script'/"
                "'Originality review'/'Scenes' panels below are the original "
                "pipeline, kept working for existing projects but not the "
                "recommended starting point for a new one."
            )
        )
        self._layout.addWidget(frame)

    @staticmethod
    def _should_show_legacy_pipeline_notice(job: VideoJob) -> bool:
        """
        False once a project has clearly already committed to one
        pipeline (either has produced something) - at that point the
        redirect has already served its purpose and would just be
        noise on every refresh. A plain predicate, not folded directly
        into _build_legacy_pipeline_notice, so it can be tested
        without depending on Qt's deferred widget-deletion timing.
        """

        return not (
            job.audience_promise is not None
            or job.generated_script is not None
            or job.research is not None
            or job.script is not None
        )

    def _handle_clear_errors(self) -> None:
        job = self._current_job()

        if job is None:
            return

        job.clear_errors()
        self._job_store.add(job)
        self._on_change()

    def _build_workflow_card(self, job: VideoJob) -> None:
        frame, layout = card("Content workflow", icon_name="dashboard")

        layout.addWidget(badge(f"{job.current_stage.value} · {job.status.value}"))

        if job.errors:
            layout.addWidget(status_label(format_error_log(job), role="error"))
            clear_errors_button = button("Clear errors", variant="ghost")
            clear_errors_button.setToolTip(
                "Empties this list. New errors still appear; it does not change the "
                "project."
            )
            clear_errors_button.clicked.connect(self._handle_clear_errors)
            layout.addWidget(clear_errors_button, alignment=_LEFT)

        if job.research is None:
            action = button("Run research", variant="primary", icon_name="research")
            action.clicked.connect(self._handle_run_research)
            layout.addWidget(action, alignment=_LEFT)
        elif job.script is None:
            action = button("Run script", variant="primary", icon_name="script")
            action.clicked.connect(self._handle_run_script)
            layout.addWidget(action, alignment=_LEFT)
        elif job.originality_review is None:
            action = button(
                "Run originality review", variant="primary", icon_name="shield"
            )
            action.clicked.connect(self._handle_run_originality)
            layout.addWidget(action, alignment=_LEFT)
        elif not job.scenes:
            action = button("Plan scenes", variant="primary", icon_name="clapper")
            action.clicked.connect(self._handle_plan_scenes)
            layout.addWidget(action, alignment=_LEFT)
        else:
            layout.addWidget(
                status_label("Content generation steps are complete.", role="success")
            )

        self._layout.addWidget(frame)

    def _build_research_card(self, job: VideoJob) -> None:
        frame, layout = card("Research", icon_name="research")

        research = job.research

        if research is not None:
            layout.addWidget(badge(research.status.value))
            layout.addWidget(muted(research.research_summary))

            if research.claude_review_notes:
                layout.addWidget(
                    small_muted(
                        "Review notes: " + "; ".join(research.claude_review_notes)
                    )
                )
        else:
            layout.addWidget(small_muted("No research yet."))

        self._layout.addWidget(frame)

    def _build_script_card(self, job: VideoJob) -> None:
        frame, layout = card("Script", icon_name="script")

        script = job.script

        if script is not None:
            layout.addWidget(
                badge(f"{script.status.value} · {script.word_count} words")
            )
            layout.addWidget(muted(script.content))

            if script.claude_review_notes:
                layout.addWidget(
                    small_muted(
                        "Review notes: " + "; ".join(script.claude_review_notes)
                    )
                )
        else:
            layout.addWidget(small_muted("No script yet."))

        self._layout.addWidget(frame)

    def _build_originality_card(self, job: VideoJob) -> None:
        frame, layout = card("Originality review", icon_name="shield")

        review = job.originality_review

        if review is not None:
            layout.addWidget(badge(review.status.value))
            layout.addWidget(
                muted(
                    f"Originality: {review.originality_score} · "
                    f"Human value: {review.human_value_score} · "
                    f"Hook strength: {review.hook_strength_score}"
                )
            )

            if review.strengths:
                layout.addWidget(
                    small_muted("Strengths: " + ", ".join(review.strengths))
                )

            if review.weaknesses:
                layout.addWidget(
                    small_muted("Weaknesses: " + ", ".join(review.weaknesses))
                )

            if review.recommendations:
                layout.addWidget(
                    small_muted("Recommendations: " + ", ".join(review.recommendations))
                )
        else:
            layout.addWidget(small_muted("Not reviewed yet."))

        self._layout.addWidget(frame)

    def _build_scenes_card(self, job: VideoJob) -> None:
        frame, layout = card(f"Scenes ({len(job.scenes)})", icon_name="clapper")

        if job.scenes:
            layout.addWidget(
                small_muted(
                    "Full scene detail, per-scene duration, and resolved "
                    "clips live in the Clip Workspace."
                )
            )

            for scene in job.scenes:
                layout.addWidget(
                    small_muted(
                        f"#{scene.scene_number} {scene.title} "
                        f"({scene.estimated_duration_seconds}s)"
                    )
                )
        else:
            layout.addWidget(small_muted("No scenes planned yet."))

        self._layout.addWidget(frame)

    def _handle_run_research(self) -> None:
        job = self._current_job()

        if job is None:
            return

        try:
            research = self._content_pipeline.research_pipeline.run(job.topic)
        except (RuntimeError, ValueError) as error:
            self._record_error(
                job,
                f"Research generation failed: {error}",
                on_retry=self._handle_run_research,
            )

            return

        job.research = research
        job.current_stage = WorkflowStage.SCRIPT
        self._on_change()

    def _handle_run_script(self) -> None:
        job = self._current_job()

        if job is None or job.research is None:
            return

        try:
            script = self._content_pipeline.script_pipeline.run(job.research)
        except (RuntimeError, ValueError) as error:
            self._record_error(
                job,
                f"Script generation failed: {error}",
                on_retry=self._handle_run_script,
            )

            return

        job.script = script
        job.current_stage = WorkflowStage.ORIGINALITY_REVIEW
        self._on_change()

    def _handle_run_originality(self) -> None:
        job = self._current_job()

        if job is None or job.script is None:
            return

        try:
            review = self._content_pipeline.originality_agent.analyze(job.script)
        except (RuntimeError, ValueError) as error:
            self._record_error(
                job,
                f"Originality review failed: {error}",
                on_retry=self._handle_run_originality,
            )

            return

        job.originality_review = review
        self._on_change()

    def _handle_save_settings(
        self,
        *,
        genre_select: QComboBox,
        duration_seconds_input: QSpinBox,
        platform_select: QComboBox,
        production_mode_select: QComboBox,
        approval_mode_select: QComboBox,
        content_mode_select: QComboBox,
        language_input: QLineEdit,
        target_country_input: QLineEdit,
        video_provider_select: QComboBox | None = None,
        hold_select: QComboBox | None = None,
        scene_length_select: QComboBox | None = None,
        smart_editing_box: QCheckBox | None = None,
        style_line_input: QLineEdit | None = None,
        music_mode_select: QComboBox | None = None,
        pace_select: QComboBox | None = None,
        video_shape_select: QComboBox | None = None,
        reference_mode_select: QComboBox | None = None,
        voice_tuning_inputs: dict[str, QWidget] | None = None,
    ) -> None:
        job = self._current_job()

        if job is None:
            return

        new_genre_id = genre_select.currentText()
        previous_reference_mode = job.reference_mode

        try:
            # MRA-PRE-1 (authority audit) finding: changing genre here
            # used to leave job.editorial_profile_snapshot silently
            # pointing at the OLD genre's resolved profile - every
            # content-intelligence stage's own
            # "editorial_profile_snapshot or (resolve fresh)" pattern
            # prefers an existing snapshot when one exists, so a genre
            # change made after any stage had already run would keep
            # using the stale, wrong-genre profile while job.genre_id
            # itself reported the new one. Clearing the snapshot here
            # makes the next stage re-resolve fresh against the
            # genre that is now actually current, restoring the single
            # authority genre_id is supposed to be.
            previous_genre_id = job.genre_id

            if new_genre_id != job.genre_id:
                job.editorial_profile_snapshot = None

            job.genre_id = new_genre_id
            apply_genre_change(job, previous_genre_id)
            job.target_duration_seconds = duration_seconds_input.value()
            job.platform = Platform(platform_select.currentText())
            job.production_mode = ProductionMode(production_mode_select.currentText())
            if video_provider_select is not None:
                # Qt returns a str-enum's value as a plain str; store the enum.
                job.video_provider = VideoProvider(video_provider_select.currentData())
            if hold_select is not None:
                job.scene_hold_seconds = hold_select.currentData()
            if smart_editing_box is not None:
                job.smart_editing_enabled = smart_editing_box.isChecked()
            if scene_length_select is not None:
                job.short_scenes = bool(scene_length_select.currentData())
            if style_line_input is not None:
                job.style_line = clean_style_line(style_line_input.text())
            if music_mode_select is not None:
                job.music_mode = MusicMode(music_mode_select.currentData())
            if pace_select is not None:
                job.pace = ProjectPace(pace_select.currentData())
            shape_changed = video_shape_select is not None and change_video_shape(
                job, AspectRatio(video_shape_select.currentData())
            )
            job.approval_policy = _APPROVAL_MODE_PRESETS[
                approval_mode_select.currentText()
            ]()
            job.script_origin = ScriptOrigin(content_mode_select.currentData())
            job.language = language_input.text()
            job.target_country = target_country_input.text()
            if reference_mode_select is not None:
                job.reference_mode = ReferenceMode(reference_mode_select.currentData())
            if voice_tuning_inputs is not None:
                job.voice_tuning = self._voice_tuning_from_rows(voice_tuning_inputs)
        except ValueError as error:
            self._record_error(
                job,
                f"Could not save project settings: {error}",
                on_retry=lambda: self._handle_save_settings(
                    reference_mode_select=reference_mode_select,
                    genre_select=genre_select,
                    duration_seconds_input=duration_seconds_input,
                    platform_select=platform_select,
                    production_mode_select=production_mode_select,
                    video_provider_select=video_provider_select,
                    approval_mode_select=approval_mode_select,
                    content_mode_select=content_mode_select,
                    language_input=language_input,
                    target_country_input=target_country_input,
                    hold_select=hold_select,
                    scene_length_select=scene_length_select,
                    smart_editing_box=smart_editing_box,
                    style_line_input=style_line_input,
                    music_mode_select=music_mode_select,
                    pace_select=pace_select,
                    video_shape_select=video_shape_select,
                    voice_tuning_inputs=voice_tuning_inputs,
                ),
            )

            return

        self._recompile_if_identities_toggled(
            job, previous_reference_mode, job.reference_mode
        )
        self._on_change()
        notify_success(
            f"Project settings saved - the video is now {job.aspect_ratio.value}. Clips already "
            "generated keep their shape."
            if shape_changed
            else "Project settings saved"
        )

    # One row per ElevenLabs setting: (key, label, low, high, step, tooltip). The lowest step of each box
    # reads "Genre default" and means "no override".
    _VOICE_TUNING_ROWS = (
        (
            "speed",
            "Voice speed",
            0.7,
            1.2,
            0.01,
            "How fast the voice talks (ElevenLabs: 0.7 slow to 1.2 fast). The project's Pace still "
            "scales it a little on top.",
        ),
        (
            "stability",
            "Voice stability",
            0.0,
            1.0,
            0.05,
            "Low = more varied and expressive, high = steadier and flatter. A documentary genre uses "
            "about 0.75, a top-10 genre about 0.5.",
        ),
        (
            "similarity_boost",
            "Voice similarity",
            0.0,
            1.0,
            0.05,
            "How closely the voice sticks to the chosen voice's own sound.",
        ),
        (
            "style_strength",
            "Voice style",
            0.0,
            1.0,
            0.05,
            "Style exaggeration: 0 = plain reading, higher = more acting. Too high sounds over-acted.",
        ),
    )

    def _build_voice_tuning_rows(
        self, form: QFormLayout, job: VideoJob
    ) -> dict[str, QWidget]:
        """The project's own voice settings, one row each; "Genre default" leaves the genre's value."""

        inputs: dict[str, QWidget] = {}
        tuning = job.voice_tuning

        for key, label, low, high, step, tip in self._VOICE_TUNING_ROWS:
            spin = QDoubleSpinBox()
            spin.setDecimals(2)
            spin.setSingleStep(step)
            # One step below the real minimum is the "no override" position.
            spin.setRange(round(low - step, 2), high)
            spin.setSpecialValueText("Genre default")
            current = getattr(tuning, key)
            spin.setValue(spin.minimum() if current is None else current)
            spin.setToolTip(
                tip
                + " Applies to voiceover made from now on - press Generate voiceover again to redo "
                "one already made."
            )
            inputs[key] = spin
            form.addRow(label, spin)

        mode = QComboBox()
        mode.addItem("Genre default", None)
        mode.addItem(
            "Steady narration - Eleven Multilingual v2",
            VoiceDeliveryMode.CONTINUITY_STITCHING,
        )
        mode.addItem(
            "Emotion tags - Eleven v3 ([worried] in front of a line)",
            VoiceDeliveryMode.EMOTION_TAGS,
        )
        mode.setCurrentIndex(max(0, mode.findData(tuning.delivery_mode)))
        mode.setToolTip(
            "Which ElevenLabs model reads the script. Steady narration suits long, even narration; "
            "emotion tags suit acted or dramatic scripts. Genre default uses the genre's own."
        )
        inputs["delivery_mode"] = mode
        form.addRow("Voice model", mode)

        return inputs

    @staticmethod
    def _voice_tuning_from_rows(inputs: dict[str, QWidget]) -> VoiceTuning:
        """The voice settings the rows show; a box left on "Genre default" is None."""

        values: dict[str, float | VoiceDeliveryMode | None] = {}

        for (
            key,
            _label,
            _low,
            _high,
            _step,
            _tip,
        ) in ContentStudioView._VOICE_TUNING_ROWS:
            spin = inputs[key]
            assert isinstance(spin, QDoubleSpinBox)
            values[key] = None if spin.value() <= spin.minimum() else spin.value()

        mode = inputs["delivery_mode"]
        assert isinstance(mode, QComboBox)
        values["delivery_mode"] = mode.currentData()

        return VoiceTuning(**values)  # type: ignore[arg-type]

    def _handle_plan_scenes(self) -> None:
        job = self._current_job()

        if job is None or job.script is None:
            return

        try:
            scenes = self._content_pipeline.scene_planner.plan(
                job.script, genre_id=job.genre_id
            )
        except (RuntimeError, ValueError) as error:
            self._record_error(
                job,
                f"Scene planning failed: {error}",
                on_retry=self._handle_plan_scenes,
            )

            return

        job.scenes = scenes
        job.current_stage = WorkflowStage.QUALITY_CHECK
        self._on_change()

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
