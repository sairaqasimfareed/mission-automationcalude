from __future__ import annotations

from collections.abc import Callable
from uuid import UUID

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from src.desktop.job_store import JobStore
from src.desktop.scroll_preservation import keep_scroll_on_refresh
from src.desktop.views.smart_edit_card import SmartEditController
from src.desktop.widgets import badge, card, muted, small_muted, subheading
from src.models.video_job import VideoJob
from src.models.video_timeline_item import VideoTimelineItem

_LEFT = Qt.AlignmentFlag.AlignLeft


class EditingTimelineView(QWidget):
    """
    Editing Timeline: per-scene creative overrides and the resolved
    video timeline in playback order.

    VideoTimeline is built automatically from genre-resolved editing
    directives during render (GenreTimelinePipelineService /
    TimelineBuilderService). Scene overrides saved here are stored on
    VideoJob.scene_editing_overrides and passed as
    overrides_by_scene into ProjectRenderRuntimeFactory.build() on the
    next render, replacing the genre default for that one scene
    (GenreDirectiveGenerationService.apply_overrides handles the
    merge - only non-default fields on the override actually replace
    the genre default, so leaving a control on "(genre default)"
    changes nothing for that field).
    """

    def __init__(
        self,
        *,
        job_store: JobStore,
        on_change: Callable[[], None],
        render_runtime_factory: object | None = None,
    ) -> None:
        super().__init__()

        self._job_store = job_store
        self._on_change = on_change
        self._job_id: UUID | None = None
        self.smart_edit = SmartEditController(
            job_store=job_store,
            runtime_factory=render_runtime_factory,
            on_change=on_change,
            current_job_id=lambda: self._job_id,
        )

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

        self.smart_edit.build(job, self._layout)
        self._build_timeline_card(job)

    def _build_timeline_card(self, job: VideoJob) -> None:
        frame, layout = card("Video timeline", icon_name="timeline")

        timeline = job.video_timeline

        if timeline is None:
            layout.addWidget(
                small_muted(
                    "No timeline yet - run render in the Render Workspace "
                    "to build it."
                )
            )
            self._layout.addWidget(frame)

            return

        layout.addWidget(
            muted(
                f"{timeline.total_duration_seconds:.1f}s total · "
                f"{timeline.output_resolution} @ {timeline.frame_rate}fps"
            )
        )

        ordered_items = timeline.ordered_items()

        if not ordered_items:
            layout.addWidget(small_muted("No timeline items placed yet."))
            self._layout.addWidget(frame)

            return

        for item in ordered_items:
            layout.addLayout(self._item_row(item))

        self._layout.addWidget(frame)

    @staticmethod
    def _item_row(item: VideoTimelineItem) -> QVBoxLayout:
        row_layout = QVBoxLayout()
        row_layout.setContentsMargins(0, 4, 0, 4)
        row_layout.setSpacing(2)

        row_layout.addWidget(
            subheading(
                f"Scene {item.scene_number} "
                f"({item.start_time_seconds:.1f}s - {item.end_time_seconds:.1f}s)"
            )
        )
        row_layout.addWidget(
            badge(f"{item.clip.source_type.value} · track {item.track_index}")
        )

        if item.editing_blueprint is not None:
            blueprint = item.editing_blueprint

            transition_in = blueprint.transition_in.preset.resolved_preset_id
            transition_out = blueprint.transition_out.preset.resolved_preset_id
            row_layout.addWidget(
                small_muted(f"Transitions: {transition_in} in / {transition_out} out")
            )

            camera_id = blueprint.camera.preset.resolved_preset_id
            row_layout.addWidget(
                small_muted(f"Camera: {camera_id} ({blueprint.camera.intensity.value})")
            )

            if blueprint.visual_effects:
                effect_descriptions = ", ".join(
                    f"{effect.preset.resolved_preset_id} " f"({effect.intensity.value})"
                    for effect in blueprint.visual_effects
                )
                row_layout.addWidget(
                    small_muted(f"Visual effects: {effect_descriptions}")
                )
            else:
                row_layout.addWidget(small_muted("Visual effects: none"))

        return row_layout

    def _current_job(self) -> VideoJob | None:
        if self._job_id is None:
            return None

        return self._job_store.get(self._job_id)
