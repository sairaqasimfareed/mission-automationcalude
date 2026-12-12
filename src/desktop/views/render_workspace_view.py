from __future__ import annotations

import shutil
import time
from collections.abc import Callable
from pathlib import Path
from uuid import UUID

from PySide6.QtCore import QObject, Qt, QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QRadioButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from src.desktop.job_store import JobStore
from src.desktop.notifications import begin_busy, end_busy, notify_success
from src.desktop.recovery_dialog import show_recoverable_error
from src.desktop.scroll_preservation import keep_scroll_on_refresh
from src.desktop.widgets import (
    badge,
    button,
    card,
    muted,
    small_muted,
    status_label,
    subheading,
)
from src.models.asset_state import SceneAssetState
from src.models.picture_brightness import PictureBrightness
from src.models.render_orchestration_result import RenderOrchestrationResult
from src.models.render_progress import RenderProgress
from src.models.render_speed import RenderSpeed
from src.models.scene import Scene
from src.models.specification_enums import AspectRatio
from src.models.video_job import VideoJob
from src.services.caption_style_options_service import CaptionStyleOptionsService
from src.services.ffmpeg_execution_service import clear_cancel_all, request_cancel_all
from src.services.policy_service import PolicyService
from src.services.project_render_runtime_factory import ProjectRenderRuntimeFactory
from src.services.render_dependents_invalidation_service import (
    invalidate_render_dependents,
)
from src.services.render_orchestrator_service import RenderOrchestratorService
from src.services.render_result_resolution_service import (
    resolve_effective_render_orchestration_result,
)
from src.services.scene_asset_workflow_service import SceneAssetWorkflowService

_LEFT = Qt.AlignmentFlag.AlignLeft

# Real-world finding, 2026-09-14: Google Flow's own real clips render
# at 720p (VERIFIED_RESOLUTIONS in google_flow/locators.py) - a 1080p
# default upscales every one of them, spending real file size (a
# CRF-based encode spends more bits at more pixels) for no real detail
# gain. Fixed presets, not free text - a WIDTHxHEIGHT typo would fail
# deep inside the render pipeline with a far less clear error than a
# picker refusing to offer it in the first place.
_OUTPUT_RESOLUTION_PRESETS: list[tuple[str, str]] = [
    ("720p (1280x720)", "1280x720"),
    ("1080p (1920x1080)", "1920x1080"),
    ("1440p (2560x1440)", "2560x1440"),
    ("4K (3840x2160)", "3840x2160"),
]

# The same tiers for a 9:16 project (width and height swapped).
_PORTRAIT_OUTPUT_RESOLUTION_PRESETS: list[tuple[str, str]] = [
    ("720p (720x1280)", "720x1280"),
    ("1080p (1080x1920)", "1080x1920"),
    ("1440p (1440x2560)", "1440x2560"),
    ("4K (2160x3840)", "2160x3840"),
]


class _RenderWorker(QObject):
    """
    Runs one render orchestration call off the Qt main thread.

    progress/finished/failed are ordinary Qt signals, but AutoConnection
    only auto-detects queued-vs-direct delivery when the receiving slot
    is a bound method of a QObject - it inspects the method's __self__
    to find the object's owning thread, and queues delivery onto that
    thread's event loop whenever the emit() call happens on a different
    thread. A lambda (or any plain function) has no __self__, so this
    detection silently fails and AutoConnection falls back to a direct
    call in the *emitting* thread instead - confirmed empirically for
    this PySide6 version, including with an explicit
    Qt.ConnectionType.QueuedConnection, which turned out not to force
    main-thread delivery for a lambda slot either (only a genuine bound
    QObject method reliably gets queued cross-thread delivery here).
    RenderWorkspaceView previously connected these signals to lambdas
    (to close over the per-render job_id), so their handlers ran
    directly on this worker's QThread and mutated GUI widgets from a
    background thread - undefined behaviour in Qt, and the cause of an
    intermittent heap-corruption crash (0xc0000374) under test.
    job_id/user_input are therefore carried as plain attributes on this
    worker (and, for thread.finished, on the QThread itself) instead of
    via lambda closures, so every cross-thread connection below can
    target a real bound method on RenderWorkspaceView and get correct
    thread-affinity detection.
    """

    progress = Signal(object)
    finished = Signal(object)
    failed = Signal(str)

    def __init__(
        self,
        *,
        orchestrator: RenderOrchestratorService,
        job: VideoJob,
        user_input: dict[str, object] | None,
    ) -> None:
        super().__init__()

        self._orchestrator = orchestrator
        self._job = job
        self._user_input = user_input
        # Plain attributes (not constructor args) so _RenderWorker stays
        # a QObject the connect() calls below can route by identity via
        # self.sender() - see the class docstring for why this replaces
        # the lambda-closure approach.
        self.job_id = job.id
        self.user_input = user_input

    def run(self) -> None:
        try:
            result = self._orchestrator.execute(
                self._job,
                dry_run=True,
                user_input=self._user_input,
                progress_callback=self.progress.emit,
            )
        except Exception as error:  # noqa: BLE001 - reported to the UI thread
            self.failed.emit(str(error))

            return

        self.finished.emit(result)


class RenderWorkspaceView(QWidget):
    """
    Render Workspace: per-scene visual asset resolution and FFmpeg
    render execution.

    Render runs in dry-run mode. When a scene has no local asset
    match, the asset stage pauses (WAITING_FOR_USER) rather than
    failing outright, and this workspace lets the user resolve each
    scene either by choosing a local file to upload, or by searching
    stock footage and selecting a result. Stock search runs
    immediately in-process (SceneAssetWorkflowService.search_stock(),
    mutating the same SceneAssetState objects already stored on the
    VideoJob from the paused render) - it does not need a render round
    trip. Submitting the final per-scene decisions re-runs render on
    the same VideoJob with them attached as user_input; selecting a
    stock candidate acquires it (downloads and stores it locally)
    within that same call.
    """

    def __init__(
        self,
        *,
        job_store: JobStore,
        render_runtime_factory: ProjectRenderRuntimeFactory,
        asset_workflow_service: SceneAssetWorkflowService,
        on_change: Callable[[], None],
        caption_style_options_service: CaptionStyleOptionsService | None = None,
    ) -> None:
        super().__init__()

        self._caption_style_options_service = (
            caption_style_options_service or CaptionStyleOptionsService()
        )
        self._job_store = job_store
        self._render_runtime_factory = render_runtime_factory
        self._asset_workflow_service = asset_workflow_service
        self._on_change = on_change
        self._job_id: UUID | None = None
        self._manual_upload_paths: dict[int, str] = {}
        self._selected_stock_candidate_index: dict[int, int] = {}
        self._policy_service = PolicyService()
        self._render_threads: dict[UUID, tuple[QThread, _RenderWorker]] = {}
        self._rendering_job_ids: set[UUID] = set()
        self._busy_tokens: dict[UUID, int] = {}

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
        self._manual_upload_paths = {}
        self._selected_stock_candidate_index = {}

    def refresh(self, job: VideoJob) -> None:
        if job.id in self._rendering_job_ids:
            # A render for this job is in flight - its progress widgets
            # are being updated live by the signal handlers below, not
            # through refresh(). refresh() can be triggered by an
            # unrelated workspace's on_change (every workspace shares
            # the same on_change callback), so rebuilding here would
            # destroy the live widgets mid-render even though this
            # workspace isn't the one that changed.
            return

        self._rebuild_card(job)

    def _rebuild_card(self, job: VideoJob) -> None:
        while self._layout.count():
            item = self._layout.takeAt(0)

            if item is None:
                continue

            widget = item.widget()

            if widget is not None:
                widget.deleteLater()

        self._build_render_card(job)

    def _build_render_card(self, job: VideoJob) -> None:
        frame, layout = card("Render", icon_name="play")

        assert self._job_id is not None

        if job.id in self._rendering_job_ids:
            self._build_render_progress_state(layout)
            self._layout.addWidget(frame)

            return

        self._build_output_resolution_choice(layout, job)
        self._build_render_speed_choice(layout, job)
        self._build_letterbox_choice(layout, job)
        self._build_brightness_choice(layout, job)
        self._build_subtitles_choice(layout, job)
        layout.addWidget(
            small_muted(
                "The opening title card, watermark and end call-to-action are "
                "added after rendering, in the Packaging tab."
            )
        )

        waiting_scene_numbers = [
            state.scene_number
            for state in job.scene_asset_states
            if state.requires_user_decision
        ]

        # Real-world finding, 2026-09-30: JobStore's own render-result
        # cache is only ever populated from this view's/PackagingView's
        # own GUI button handlers - a real, genuinely completed render
        # that happened through a standalone script left this None
        # forever, showing "Not rendered yet" despite a real output
        # file on disk. Falls back to VideoJob.render_result (set
        # directly by the render engine itself, whatever drove it) -
        # see resolve_effective_render_orchestration_result's own
        # docstring for the full finding.
        render_result = resolve_effective_render_orchestration_result(
            job, self._job_store.get_render_result(self._job_id)
        )

        if waiting_scene_numbers:
            layout.addWidget(
                muted(
                    "These scenes need a visual asset before render can "
                    "continue. For each one, either choose a local file to "
                    "upload, or search stock footage and select a result."
                )
            )

            for scene_number in waiting_scene_numbers:
                self._build_scene_asset_choice(
                    layout,
                    job=job,
                    scene_number=scene_number,
                )

            submit_button = button(
                "Submit choices and continue render",
                variant="primary",
                icon_name="play",
            )
            submit_button.clicked.connect(self._handle_submit_asset_decisions)
            layout.addWidget(submit_button, alignment=_LEFT)
        elif render_result is not None:
            layout.addWidget(
                status_label("Render succeeded.", role="success")
                if render_result.success
                else status_label("Render failed.", role="error")
            )
            layout.addWidget(badge(render_result.status.value))

            if render_result.render_result is not None:
                output_file = render_result.render_result.output_file

                layout.addWidget(
                    small_muted(f"Output file: {output_file}"),
                )

                if output_file:
                    self._build_render_output_actions(layout, output_file)

            if render_result.errors:
                layout.addWidget(
                    status_label(
                        "Errors:\n"
                        + "\n".join(f"- {error}" for error in render_result.errors),
                        role="error",
                    )
                )

            if render_result.warnings:
                layout.addWidget(
                    status_label(
                        "Warnings:\n"
                        + "\n".join(
                            f"- {warning}" for warning in render_result.warnings
                        ),
                        role="warning",
                    )
                )

            retry_button = button("Run render again", variant="ghost", icon_name="play")
            retry_button.clicked.connect(self._handle_run_render)
            layout.addWidget(retry_button, alignment=_LEFT)
        elif job.scenes:
            layout.addWidget(small_muted("Not rendered yet."))

            render_button = button("Run render", variant="primary", icon_name="play")
            render_button.clicked.connect(self._handle_run_render)
            layout.addWidget(render_button, alignment=_LEFT)
        else:
            layout.addWidget(small_muted("Requires planned scenes."))

        self._layout.addWidget(frame)

    def _build_render_output_actions(
        self, layout: QVBoxLayout, output_file: str
    ) -> None:
        """
        REQ-0A (Render Download/Review Gate): let the user grab and
        inspect the raw rendered file before committing to further,
        more expensive post-processing - directly addresses this
        project's own recurring "which render was this screenshot
        even from" confusion (stale outputs/final_video.mp4 getting
        silently overwritten by every subsequent render).
        """

        reveal_button = button("Reveal in folder", icon_name="folder")
        reveal_button.clicked.connect(
            lambda: self._handle_reveal_render_output(output_file)
        )
        layout.addWidget(reveal_button, alignment=_LEFT)

        open_button = button("Open in default player", icon_name="play")
        open_button.clicked.connect(
            lambda: self._handle_open_render_output(output_file)
        )
        layout.addWidget(open_button, alignment=_LEFT)

        save_copy_button = button("Save a copy as...", icon_name="export")
        save_copy_button.clicked.connect(
            lambda: self._handle_save_render_output_copy(output_file)
        )
        layout.addWidget(save_copy_button, alignment=_LEFT)

    def _handle_reveal_render_output(self, output_file: str) -> None:
        QDesktopServices.openUrl(
            QUrl.fromLocalFile(str(Path(output_file).parent)),
        )

    def _handle_open_render_output(self, output_file: str) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(output_file))

    def _handle_save_render_output_copy(self, output_file: str) -> None:
        source_path = Path(output_file)

        destination, _selected_filter = QFileDialog.getSaveFileName(
            self,
            "Save a copy of the rendered video",
            source_path.name,
        )

        if not destination:
            return

        try:
            shutil.copy2(source_path, destination)
        except OSError as error:
            show_recoverable_error(
                self,
                "Could not save a copy",
                f"The rendered file could not be copied to {destination}: {error}",
            )

    def _build_output_resolution_choice(
        self, layout: QVBoxLayout, job: VideoJob
    ) -> None:
        layout.addWidget(small_muted("Output resolution"))

        combo = QComboBox()

        presets = (
            _PORTRAIT_OUTPUT_RESOLUTION_PRESETS
            if job.aspect_ratio == AspectRatio.PORTRAIT
            else _OUTPUT_RESOLUTION_PRESETS
        )

        for label, value in presets:
            combo.addItem(label, userData=value)

        index = combo.findData(job.output_resolution)
        combo.setCurrentIndex(index if index >= 0 else 1)  # default 1080p
        combo.currentIndexChanged.connect(
            lambda _index, box=combo: self._handle_output_resolution_changed(box)
        )
        layout.addWidget(combo)

    def _build_letterbox_choice(self, layout: QVBoxLayout, job: VideoJob) -> None:
        """Cinematic black bars. They crop the picture to a wide band, which suits a wide video but would cut a
        vertical one to a thin strip, so Automatic leaves them off for vertical and square projects.
        """

        layout.addWidget(small_muted("Black bars (letterbox)"))
        combo = QComboBox()
        combo.addItem("Automatic - the genre's bars for wide videos only", None)
        combo.addItem("Always - crop the picture to a wide band", True)
        combo.addItem("Never - keep the full picture", False)
        combo.setCurrentIndex(max(combo.findData(job.letterbox_enabled), 0))
        combo.currentIndexChanged.connect(
            lambda _index, box=combo: self._handle_letterbox_changed(box)
        )
        layout.addWidget(combo)

    def _handle_letterbox_changed(self, combo: QComboBox) -> None:
        job = self._current_job()

        if job is None:
            return

        choice = combo.currentData()

        if choice is not None and not isinstance(choice, bool):
            return

        if choice == job.letterbox_enabled:
            return

        job.letterbox_enabled = choice
        self._on_change()

    def _build_brightness_choice(self, layout: QVBoxLayout, job: VideoJob) -> None:
        """How bright the picture is. The moody genres darken the footage further (a vignette, a brightness
        cut); Brighter leaves the vignette out and lifts the shadows. Applied to the next render.
        """

        layout.addWidget(small_muted("Picture brightness"))
        combo = QComboBox()
        combo.addItem("Standard - the genre's own look", PictureBrightness.STANDARD)
        combo.addItem(
            "Brighter - no vignette, shadows lifted", PictureBrightness.BRIGHTER
        )
        combo.setCurrentIndex(max(combo.findData(job.picture_brightness), 0))
        combo.currentIndexChanged.connect(
            lambda _index, box=combo: self._handle_brightness_changed(box)
        )
        layout.addWidget(combo)

    def _handle_brightness_changed(self, combo: QComboBox) -> None:
        job = self._current_job()

        if job is None:
            return

        try:
            choice = PictureBrightness(combo.currentData())
        except ValueError:
            return

        if choice == job.picture_brightness:
            return

        job.picture_brightness = choice
        self._on_change()

    def _build_render_speed_choice(self, layout: QVBoxLayout, job: VideoJob) -> None:
        """How long the render may take. The film grain is the costliest part of the picture, so the two
        faster modes leave it out; everything else about the video is the same."""

        layout.addWidget(small_muted("Render speed"))
        combo = QComboBox()
        combo.addItem("Final - full look with film grain (slowest)", RenderSpeed.FINAL)
        combo.addItem("Balanced - no film grain, faster encoding", RenderSpeed.BALANCED)
        combo.addItem("Draft - no film grain, fastest encoding", RenderSpeed.DRAFT)
        combo.setCurrentIndex(max(combo.findData(job.render_speed), 0))
        combo.currentIndexChanged.connect(
            lambda _index, box=combo: self._handle_render_speed_changed(box)
        )
        layout.addWidget(combo)
        layout.addWidget(
            small_muted(
                "Film grain is the most expensive effect in a render. Draft and Balanced skip it "
                "(cuts, transitions, colour, titles and audio are the same)."
            )
        )

    def _handle_render_speed_changed(self, combo: QComboBox) -> None:
        job = self._current_job()

        if job is None:
            return

        # Qt hands a str-enum back as its plain value.
        try:
            speed = RenderSpeed(combo.currentData())
        except ValueError:
            return

        if speed == job.render_speed:
            return

        job.render_speed = speed
        self._on_change()

    def _build_subtitles_choice(self, layout: QVBoxLayout, job: VideoJob) -> None:
        """
        Real-world finding, 2026-10-02: the subtitle toggle and caption
        style used to live in Packaging, where they looked like they
        controlled export variants. Subtitles are burned into the main
        render, and variants/title cards are made from that finished
        file, so both choices only ever take effect here, at render
        time. The style picker is only shown while subtitles are on.
        """

        checkbox = QCheckBox("Include subtitles in the rendered video")
        checkbox.setChecked(job.subtitles_enabled)
        layout.addWidget(checkbox)
        layout.addWidget(
            small_muted(
                "Subtitles are burned into the video when it is rendered. "
                "Changing this applies to the next render - re-render to "
                "update a video that is already rendered."
            )
        )

        styles_container = QWidget()
        styles_layout = QVBoxLayout(styles_container)
        styles_layout.setContentsMargins(0, 0, 0, 0)
        self._build_caption_style_options(styles_container, styles_layout, job)
        styles_container.setVisible(job.subtitles_enabled)
        layout.addWidget(styles_container)

        def on_toggled(checked: bool) -> None:
            styles_container.setVisible(checked)
            self._handle_subtitles_toggled(checked)

        checkbox.toggled.connect(on_toggled)

    def _handle_subtitles_toggled(self, checked: bool) -> None:
        job = self._current_job()

        if job is None or job.subtitles_enabled == checked:
            return

        job.subtitles_enabled = checked
        self._on_change()

    def _build_caption_style_options(
        self, parent: QWidget, layout: QVBoxLayout, job: VideoJob
    ) -> None:
        """
        Which registered subtitle.* preset burns in, on top of the
        genre's own auto-selection ("None" inherits the genre default).
        Each preview reuses VideoFilterTranslationService's real FFmpeg
        style dict via CaptionStyleOptionsService - what is shown is the
        exact font/colour/border a real render burns in. Saved as soon
        as an option is picked.
        """

        options = self._caption_style_options_service.list_options(
            genre_id=job.genre_id
        )
        genre_default = next((o for o in options if o.is_genre_default), None)
        genre_default_name = (
            genre_default.display_name if genre_default is not None else "Default"
        )

        layout.addWidget(small_muted("Subtitle style"))
        layout.addWidget(
            small_muted(
                "The genre picks a style automatically - currently "
                f'"{genre_default_name}". Choose one to use it instead, '
                "or Auto to let the genre decide."
            )
        )

        group = QButtonGroup(parent)
        radios: dict[str | None, QRadioButton] = {}

        auto_radio = QRadioButton("Auto (genre-selected)")
        group.addButton(auto_radio)
        layout.addWidget(auto_radio)
        radios[None] = auto_radio

        for option in options:
            row = QWidget()
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(0, 0, 0, 0)

            label_text = option.display_name

            if option.is_genre_default:
                label_text += " (genre default)"

            radio = QRadioButton(label_text)
            group.addButton(radio)
            row_layout.addWidget(radio)

            preview = QLabel("Sample subtitle text")
            preview.setStyleSheet(self._caption_preview_stylesheet(option.style))
            row_layout.addWidget(preview, stretch=1)

            layout.addWidget(row)
            radios[option.preset_id] = radio

        radios.get(job.subtitle_style_override_preset_id, auto_radio).setChecked(True)

        # Connected after the initial selection so building the card
        # never counts as the operator changing anything.
        for preset_id, radio in radios.items():
            radio.toggled.connect(
                lambda checked, value=preset_id: self._handle_caption_style_selected(
                    value, checked
                )
            )

    @staticmethod
    def _caption_preview_stylesheet(style: dict[str, str]) -> str:
        fontcolor = style.get("fontcolor", "white")
        borderw = style.get("borderw", "1")
        bordercolor = style.get("bordercolor", "black")

        # FFmpeg's own point sizes render far larger on screen than a
        # small Qt preview swatch needs - scaled down (never below
        # 14px) so every option's relative size difference still reads
        # clearly without one preview overflowing its row.
        try:
            scaled_size = max(14, int(int(style.get("fontsize", "24")) * 0.4))
        except ValueError:
            scaled_size = 18

        return (
            f"color: {fontcolor}; background-color: #1a1a1a; "
            f"font-size: {scaled_size}px; font-weight: bold; "
            f"border: {borderw}px solid {bordercolor}; "
            "padding: 6px 10px; border-radius: 4px;"
        )

    def _handle_caption_style_selected(
        self, preset_id: str | None, checked: bool
    ) -> None:
        job = self._current_job()

        if not checked or job is None:
            return

        if job.subtitle_style_override_preset_id == preset_id:
            return

        job.subtitle_style_override_preset_id = preset_id
        self._on_change()

    def _handle_output_resolution_changed(self, combo: QComboBox) -> None:
        job = self._current_job()

        if job is None:
            return

        resolution = combo.currentData()

        if not isinstance(resolution, str) or resolution == job.output_resolution:
            return

        job.output_resolution = resolution
        self._on_change()

    def _build_render_progress_state(self, layout: QVBoxLayout) -> None:
        layout.addWidget(subheading("Rendering..."))

        self._progress_bar = QProgressBar()
        self._progress_bar.setRange(0, 100)
        self._progress_bar.setValue(0)
        layout.addWidget(self._progress_bar)

        self._progress_time_label = small_muted("0.0s")
        layout.addWidget(self._progress_time_label)

        self._progress_speed_label = small_muted("Speed: —")
        layout.addWidget(self._progress_speed_label)

        render_button = button("Run render", variant="primary", icon_name="play")
        render_button.setEnabled(False)
        layout.addWidget(render_button, alignment=_LEFT)

        stop_button = button("Stop render", variant="ghost", icon_name="stop")
        stop_button.clicked.connect(self._handle_stop_render)
        layout.addWidget(stop_button, alignment=_LEFT)

    def _handle_stop_render(self) -> None:
        """Stop the render in progress: its FFmpeg run ends at the next check (and so do the automatic
        retries), and the render is reported as stopped."""

        request_cancel_all()
        self._progress_speed_label.setText("Stopping the render...")

    def _build_scene_asset_choice(
        self,
        layout: QVBoxLayout,
        *,
        job: VideoJob,
        scene_number: int,
    ) -> None:
        frame = QFrame()
        frame.setProperty("sceneRow", True)

        inner_layout = QVBoxLayout(frame)
        inner_layout.setContentsMargins(12, 12, 12, 12)
        inner_layout.setSpacing(8)

        inner_layout.addWidget(subheading(f"Scene {scene_number}"))

        state = self._scene_asset_state(job, scene_number)
        stock_index = self._selected_stock_candidate_index.get(scene_number)
        manual_path = self._manual_upload_paths.get(scene_number)

        if (
            stock_index is not None
            and state is not None
            and 0 <= stock_index < len(state.stock_candidates)
        ):
            candidate = state.stock_candidates[stock_index]
            inner_layout.addWidget(
                status_label(
                    f"Selected stock result: {candidate.title} "
                    f"({candidate.provider})",
                    role="success",
                )
            )
        elif manual_path is not None:
            inner_layout.addWidget(
                status_label(f"Manual upload: {manual_path}", role="success")
            )
        else:
            inner_layout.addWidget(small_muted("No choice made yet."))

        choose_button = button("Choose file for manual upload", icon_name="upload")
        choose_button.clicked.connect(
            lambda checked=False, n=scene_number: (
                self._handle_choose_manual_upload(n)
            ),
        )
        inner_layout.addWidget(choose_button, alignment=_LEFT)

        query_input = QLineEdit()
        query_input.setPlaceholderText("Stock search query (optional)")

        if state is not None and state.stock_search_query:
            query_input.setPlaceholderText(state.stock_search_query)

        inner_layout.addWidget(query_input)

        search_button = button("Search stock footage", icon_name="search")
        search_button.clicked.connect(
            lambda checked=False, n=scene_number, q=query_input: (
                self._handle_search_stock(n, q.text())
            ),
        )
        inner_layout.addWidget(search_button, alignment=_LEFT)

        if state is not None and state.stock_candidates:
            for index, candidate in enumerate(state.stock_candidates):
                candidate_row = QFrame()
                candidate_layout = QVBoxLayout(candidate_row)
                candidate_layout.setContentsMargins(0, 4, 0, 4)
                candidate_layout.setSpacing(4)

                candidate_layout.addWidget(
                    small_muted(
                        f"{index + 1}. {candidate.title} - "
                        f"{candidate.provider or 'Unknown provider'} "
                        f"({candidate.license_type or 'unknown license'})"
                    )
                )

                select_button = button(
                    f"Select result {index + 1}",
                    variant="ghost",
                    icon_name="check",
                )
                select_button.clicked.connect(
                    lambda checked=False, n=scene_number, i=index: (
                        self._handle_select_stock_candidate(n, i)
                    ),
                )
                candidate_layout.addWidget(select_button, alignment=_LEFT)

                inner_layout.addWidget(candidate_row)

        layout.addWidget(frame)

    def _handle_run_render(self) -> None:
        job = self._current_job()

        if job is None or not job.scenes:
            return

        self._execute_render(job)

    def _handle_choose_manual_upload(self, scene_number: int) -> None:
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            f"Select video file for scene {scene_number}",
            "",
            "Video files (*.mp4 *.mov *.mkv *.webm *.avi *.m4v)",
        )

        if not file_path:
            return

        self._manual_upload_paths[scene_number] = file_path
        self._selected_stock_candidate_index.pop(scene_number, None)
        self._on_change()

    def _handle_search_stock(self, scene_number: int, query_text: str) -> None:
        job = self._current_job()

        if job is None:
            return

        scene = self._scene_by_number(job, scene_number)
        state = self._scene_asset_state(job, scene_number)

        if scene is None or state is None:
            return

        cleaned_query = query_text.strip()

        if cleaned_query:
            scene.stock_query = cleaned_query

        try:
            self._asset_workflow_service.search_stock(scene=scene, state=state)
        except (RuntimeError, ValueError) as error:
            self._record_error(
                job,
                f"Stock search failed: {error}",
                on_retry=lambda: self._handle_search_stock(scene_number, query_text),
            )

            return

        self._on_change()

    def _handle_select_stock_candidate(
        self,
        scene_number: int,
        candidate_index: int,
    ) -> None:
        self._selected_stock_candidate_index[scene_number] = candidate_index
        self._manual_upload_paths.pop(scene_number, None)
        self._on_change()

    def _handle_submit_asset_decisions(self) -> None:
        job = self._current_job()

        if job is None:
            return

        waiting_scene_numbers = [
            state.scene_number
            for state in job.scene_asset_states
            if state.requires_user_decision
        ]

        missing_scene_numbers = [
            scene_number
            for scene_number in waiting_scene_numbers
            if scene_number not in self._manual_upload_paths
            and scene_number not in self._selected_stock_candidate_index
        ]

        if missing_scene_numbers:
            self._record_error(
                job,
                "Choose a file or select stock footage for every scene "
                "before submitting: "
                + ", ".join(str(number) for number in missing_scene_numbers),
            )

            return

        asset_decisions: list[dict[str, object]] = []

        for scene_number in waiting_scene_numbers:
            if scene_number in self._selected_stock_candidate_index:
                asset_decisions.append(
                    {
                        "scene_number": scene_number,
                        "decision": "use_stock",
                        "selected_candidate_index": (
                            self._selected_stock_candidate_index[scene_number]
                        ),
                        "project_id": job.project_name,
                    }
                )
            else:
                asset_decisions.append(
                    {
                        "scene_number": scene_number,
                        "decision": "manual_upload",
                        "manual_upload_path": (self._manual_upload_paths[scene_number]),
                        "project_id": job.project_name,
                    }
                )

        self._execute_render(job, user_input={"asset_decisions": asset_decisions})

    def _execute_render(
        self,
        job: VideoJob,
        *,
        user_input: dict[str, object] | None = None,
    ) -> None:
        if job.id in self._rendering_job_ids:
            # Already rendering this job - the UI already reflects this
            # (disabled button), this is just defense in depth.
            return

        clear_cancel_all()  # a previous Stop must not stop this render

        try:
            render_orchestrator = self._render_runtime_factory.build(
                job=job,
                genre_id=job.genre_id,
                overrides_by_scene=job.scene_editing_overrides or None,
                output_resolution=job.output_resolution,
            )
        except (RuntimeError, ValueError) as error:
            self._record_error(
                job,
                f"Render setup failed: {error}",
                on_retry=lambda: self._execute_render(job, user_input=user_input),
            )

            return

        thread = QThread()
        worker = _RenderWorker(
            orchestrator=render_orchestrator,
            job=job,
            user_input=user_input,
        )
        worker.moveToThread(thread)

        job_id = job.id
        # QThread is a QObject too, so it can carry the same job_id
        # attribute the worker does - thread.finished (connected below)
        # has no signal argument to carry it as a parameter instead.
        thread.job_id = job_id  # type: ignore[attr-defined]

        # Bound methods, not lambdas: AutoConnection only detects that a
        # slot needs to run on the main GUI thread when the slot is a
        # bound method of a real QObject (it reads the method's __self__
        # to find the owning thread). A lambda has no such owner, so
        # AutoConnection silently delivers it directly on the emitting
        # (worker) thread instead - see the _RenderWorker docstring for
        # the crash this caused. job_id/user_input travel as attributes
        # on the worker/thread (read back via self.sender() in each
        # handler) rather than lambda closures, specifically so these
        # connections can target real bound methods.
        thread.started.connect(worker.run)
        worker.progress.connect(self._handle_render_progress)
        worker.finished.connect(self._handle_render_finished)
        worker.failed.connect(self._handle_render_failed)
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)

        # thread.finished only fires once the underlying OS thread has
        # actually stopped (thread.quit() just requests that - it takes
        # another event-loop turn). Dropping our reference to thread/
        # worker any earlier than that (for example in the worker's own
        # finished/failed handlers below) risks Python garbage-collecting
        # a QThread wrapper while its C++ thread is still shutting down,
        # which is a real crash, not just a leak - so thread-lifetime
        # cleanup is intentionally kept separate from, and later than,
        # the UI-facing "is this job still rendering" bookkeeping.
        thread.finished.connect(self._handle_render_thread_finished)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)

        self._render_threads[job_id] = (thread, worker)
        self._rendering_job_ids.add(job_id)
        self._busy_tokens[job_id] = begin_busy("Working: rendering the video...")

        # Show the in-progress state immediately - nothing else will
        # refresh this workspace until the render finishes.
        self._rebuild_card(job)

        thread.start()

    def _handle_render_progress(self, progress: RenderProgress) -> None:
        worker = self.sender()
        job_id = worker.job_id if isinstance(worker, _RenderWorker) else None

        if job_id is None or job_id != self._job_id:
            return

        self._progress_bar.setValue(int(progress.progress_percent))

        if progress.total_duration_seconds is not None:
            self._progress_time_label.setText(
                f"{progress.processed_duration_seconds:.1f}s / "
                f"{progress.total_duration_seconds:.1f}s"
            )
        else:
            self._progress_time_label.setText(
                f"{progress.processed_duration_seconds:.1f}s"
            )

        self._progress_speed_label.setText(
            f"Speed: {progress.speed:.2f}x"
            if progress.speed is not None
            else "Speed: —"
        )

    def _handle_render_finished(
        self,
        result: RenderOrchestrationResult,
    ) -> None:
        worker = self.sender()
        job_id = worker.job_id if isinstance(worker, _RenderWorker) else None

        if job_id is None:
            return

        self._rendering_job_ids.discard(job_id)
        end_busy(self._busy_tokens.pop(job_id, 0))

        if result.success:
            notify_success("Render finished")

        if result.success:
            # Run the quality/policy check automatically as soon as
            # there's a completed render to evaluate, rather than
            # requiring a separate manual click in Quality Center - it
            # can still be re-run manually there after later changes
            # (e.g. a new SEO package or thumbnail).
            self._policy_service.evaluate(result.job)

        self._job_store.set_render_result(job_id, result)
        self._keep_smart_picks(job_id, result.job)

        if result.success:
            # Everything made FROM the previous render is now stale.
            invalidate_render_dependents(
                self._job_store, self._job_store.get(job_id), job_id
            )

        if job_id == self._job_id:
            self._on_change()

    def _keep_smart_picks(self, job_id: UUID, rendered: VideoJob) -> None:
        """Save the picks Smart editing made during the render, so the Timeline tab shows them after a
        restart and the next render reuses them instead of asking again."""

        job = self._job_store.get(job_id)

        if job is None or rendered.smart_edit_plan is None:
            return

        job.smart_edit_plan = rendered.smart_edit_plan
        self._job_store.add(job)

    def _handle_render_failed(self, message: str) -> None:
        worker = self.sender()

        if not isinstance(worker, _RenderWorker):
            return

        job_id = worker.job_id
        user_input = worker.user_input
        self._rendering_job_ids.discard(job_id)
        end_busy(self._busy_tokens.pop(job_id, 0))

        job = self._job_store.get(job_id)

        if job is not None:
            job.errors.append(f"Render failed: {message}")

        if job_id == self._job_id:
            on_retry = (
                (lambda: self._execute_render(job, user_input=user_input))
                if job is not None
                else None
            )
            show_recoverable_error(self, "Render failed", message, on_retry=on_retry)
            self._on_change()

    def _handle_render_thread_finished(self) -> None:
        """
        Drop the (thread, worker) bookkeeping entry once the QThread has
        actually stopped.

        thread.finished is a bound-method connection for the same
        cross-thread-safety reason as the worker signals above (see the
        _RenderWorker docstring) - self.sender() here is the QThread
        instance itself, which carries job_id as a plain attribute
        (set in _execute_render) since this signal has no arguments to
        carry it as a parameter.
        """

        thread = self.sender()
        job_id = getattr(thread, "job_id", None)

        if job_id is not None:
            self._render_threads.pop(job_id, None)

    def has_pending_renders(self) -> bool:
        """
        Return whether any render QThread is still genuinely running.

        Checks QThread.isFinished() directly rather than the
        _render_threads dict's own membership - the dict entry is only
        popped by _handle_render_thread_finished, itself delivered via
        a queued thread.finished signal (see that method's own
        docstring), so relying on dict membership alone would report
        "still pending" even after a thread has actually stopped, for
        as long as nothing has pumped the event loop since.
        """

        return any(
            not thread.isFinished() for thread, _worker in self._render_threads.values()
        )

    def wait_for_pending_renders(self, *, timeout_ms: int = 60_000) -> bool:
        """
        Block until every in-flight render QThread has actually
        stopped, or timeout_ms elapses - never abandon a still-running
        one.

        Real, previously-undiagnosed crash fix, 2026-09-24: nothing
        called this before a MainWindow holding this view could be
        destroyed - RenderOrchestratorService.execute() has no
        cancellation path anywhere in its call chain, so a still-
        running render QThread whose Python wrapper gets garbage
        collected while its underlying OS thread is still actually
        executing crashes hard at the Qt/C++ level (documented,
        unsafe QThread teardown), not catchably. MainWindow.
        closeEvent() now calls this before allowing the window to
        close - see that method's own docstring. Also directly reused
        by tests/test_desktop_app_integration.py's own _wait_for_render
        helper, which hit exactly this crash under CI load before
        being fixed the same way.

        Real second bug found and fixed building THIS fix, 2026-09-24:
        a bare QThread.wait() alone can never actually succeed for
        this app's plain-QThread-plus-moveToThread pattern (see
        _execute_render/_RenderWorker) - the worker thread's own event
        loop (QThread::exec(), the DEFAULT run() implementation) only
        terminates once thread.quit() actually executes, but that
        reaches thread.quit() via the exact same cross-thread QUEUED
        delivery documented on _RenderWorker (worker.finished ->
        thread.quit, a bound QObject method, correctly auto-detected
        as needing queued delivery) - which requires the CALLING
        thread's own event loop to be pumped to ever be delivered.
        QThread.wait() blocks that calling thread WITHOUT pumping its
        event loop, so the two calls deadlock together: wait() never
        sees the thread finish, because quit() never runs, because
        nothing is pumping while wait() blocks. Interleaving short,
        bounded thread.wait() calls with QApplication.processEvents()
        (this method's own loop below) breaks that deadlock - proven
        by a real, initially-failing test before this fix
        (tests/test_render_workspace_view_pending_render_join.py).
        """

        app = QApplication.instance()
        deadline = time.monotonic() + (timeout_ms / 1000.0)

        while self.has_pending_renders():
            if time.monotonic() > deadline:
                return False

            for thread, _worker in list(self._render_threads.values()):
                thread.wait(20)

            if app is not None:
                app.processEvents()

        return True

    def _current_job(self) -> VideoJob | None:
        if self._job_id is None:
            return None

        return self._job_store.get(self._job_id)

    @staticmethod
    def _scene_by_number(job: VideoJob, scene_number: int) -> Scene | None:
        for scene in job.scenes:
            if scene.scene_number == scene_number:
                return scene

        return None

    @staticmethod
    def _scene_asset_state(
        job: VideoJob,
        scene_number: int,
    ) -> SceneAssetState | None:
        for state in job.scene_asset_states:
            if state.scene_number == scene_number:
                return state

        return None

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
