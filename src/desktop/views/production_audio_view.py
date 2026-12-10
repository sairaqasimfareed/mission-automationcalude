from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from uuid import UUID

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from src.desktop.job_store import JobStore
from src.desktop.notifications import begin_busy, end_busy, notify_success
from src.desktop.recovery_dialog import show_recoverable_error
from src.desktop.scroll_preservation import keep_scroll_on_refresh
from src.desktop.views.voice_polish_card import VoicePolishController
from src.desktop.widgets import (
    ExpandableList,
    badge,
    button,
    card,
    muted,
    small_muted,
    status_label,
    subheading,
)
from src.models.audio_generation_summary import (
    AudioComponentStatus,
    AudioGenerationSummary,
)
from src.models.audio_track import AudioTrack, AudioTrackType
from src.models.music_mode import MusicMode
from src.models.sound_design_plan import (
    MusicMoodSegment,
    SoundDesignItemStatus,
    SoundDesignPlan,
    SoundEffectCueDirective,
)
from src.models.video_job import VideoJob
from src.services.media_generation_pipeline import MediaGenerationPipeline
from src.services.voice_polish_service import VoicePolishService
from src.shared.dry_run_placeholder import is_dry_run_placeholder

_ITEM_STATUS_ROLE = {
    SoundDesignItemStatus.PENDING: "warning",
    SoundDesignItemStatus.GENERATED: "success",
    SoundDesignItemStatus.FAILED: "error",
}

_LEFT = Qt.AlignmentFlag.AlignLeft

# Rows each Generated audio category shows before "Show all" - one row per
# scene would otherwise make a 100-scene project a very long scroll.
_AUDIO_ROWS_VISIBLE = 8

_COMPONENT_STATUS_ROLE = {
    AudioComponentStatus.REUSED: "success",
    AudioComponentStatus.GENERATED: "success",
    AudioComponentStatus.SKIPPED: "warning",
    AudioComponentStatus.MANUAL_REQUIRED: "warning",
    AudioComponentStatus.FAILED: "error",
}


def _announced(label: str, done: str):
    """Show "Working: <label>..." in the window's bar while the action runs (these calls run on the window's own
    thread, so the bar is painted first) and a "<done>" message afterwards - unless the action recorded an
    error, which has its own dialog."""

    def decorate(action):
        def wrapper(self, *args, **kwargs):
            job = self._current_job()
            errors_before = len(job.errors) if job is not None else 0
            token = begin_busy(f"Working: {label}...")
            QApplication.processEvents()

            try:
                result = action(self, *args, **kwargs)
            finally:
                end_busy(token)

            job = self._current_job()

            if job is None or len(job.errors) == errors_before:
                notify_success(done)

            return result

        return wrapper

    return decorate


class ProductionAudioView(QWidget):
    """
    Production Audio: standalone voice/timeline/music/sound-effect
    generation, plus a review of the resulting audio timeline.

    Each stage below calls MediaGenerationPipeline directly - the same
    underlying services RenderOrchestratorService's Voice/Music/
    SoundEffect pipeline stages call internally during a full render,
    just callable one at a time without running an entire render.
    """

    def __init__(
        self,
        *,
        job_store: JobStore,
        media_generation_pipeline: MediaGenerationPipeline,
        on_change: Callable[[], None],
        regenerate_sound_design_plan: Callable[[VideoJob], VideoJob] | None = None,
        voice_polish_service_factory: Callable[[], VoicePolishService] | None = None,
    ) -> None:
        super().__init__()

        # Generates a fresh SoundDesignPlan from the scenes' real narration
        # (ContentIntelligencePipeline.run_sound_design). Only run
        # automatically when a job has NO plan, so a plan made during a
        # dry-run session - placeholder cues and moods - was otherwise
        # stuck with no way to replace it.
        self._regenerate_sound_design_plan = regenerate_sound_design_plan
        self._job_store = job_store
        self._media_generation_pipeline = media_generation_pipeline
        self._on_change = on_change
        self._job_id: UUID | None = None
        self._last_audio_summary: AudioGenerationSummary | None = None
        self._voice_polish = VoicePolishController(
            job_store=job_store,
            service_factory=voice_polish_service_factory,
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

        self._build_generation_card(job)
        self._voice_polish.build(job, self._layout)
        self._build_generated_audio_card(job)
        self._build_audio_inclusion_card(job)
        self._build_summary_card()
        self._build_sound_design_card(job)
        self._build_voice_card(job)
        self._build_timeline_card(job)

    def _build_generation_card(self, job: VideoJob) -> None:
        frame, layout = card("Media generation", icon_name="audio")

        layout.addWidget(
            small_muted(
                "Generate narration, build the editing timeline, then add "
                "background music and sound effects - each step runs on its "
                "own, without a full render."
            )
        )

        voice_button = button(
            "Generate voiceover", variant="primary", icon_name="audio"
        )
        voice_button.setEnabled(bool(job.scenes))
        voice_button.clicked.connect(self._handle_run_voice)
        layout.addWidget(voice_button, alignment=_LEFT)

        timeline_button = button(
            "Build editing timeline", variant="primary", icon_name="clapper"
        )
        timeline_button.setEnabled(bool(job.scenes) and bool(job.video_clips))
        timeline_button.clicked.connect(self._handle_run_timeline)
        layout.addWidget(timeline_button, alignment=_LEFT)

        music_button = button(
            "Generate background music", variant="primary", icon_name="audio"
        )
        music_button.setEnabled(job.video_timeline is not None)
        music_button.clicked.connect(self._handle_run_music)
        layout.addWidget(music_button, alignment=_LEFT)

        sound_effect_button = button(
            "Generate sound effects", variant="primary", icon_name="audio"
        )
        sound_effect_button.setEnabled(job.video_timeline is not None)
        sound_effect_button.clicked.connect(self._handle_run_sound_effects)
        layout.addWidget(sound_effect_button, alignment=_LEFT)

        if job.video_timeline is None:
            layout.addWidget(
                small_muted(
                    "Music and sound effects are placed on the editing timeline: press "
                    "Build editing timeline first (it needs the generated clips), then these "
                    "two buttons unlock."
                )
            )

        layout.addWidget(
            small_muted(
                "Or coordinate all four in one action - reuses whatever is "
                "already valid and reports each component's outcome "
                "individually rather than stopping at the first problem."
            )
        )

        all_audio_button = button(
            "Generate all audio", variant="primary", icon_name="audio"
        )
        all_audio_button.setEnabled(bool(job.scenes) and bool(job.video_clips))
        all_audio_button.clicked.connect(self._handle_run_all_audio)
        layout.addWidget(all_audio_button, alignment=_LEFT)

        self._layout.addWidget(frame)

    def _build_generated_audio_card(self, job: VideoJob) -> None:
        """
        What has actually been generated, right under the generate buttons:
        for voiceover, sound effects and music - how many, how long, who made
        them, and each file with a Play button.

        Real-world finding, 2026-10-03: after "Generate voiceover" nothing on
        screen said it had worked or how long the narration was - the only
        evidence was a bare file path in a "Voiceover" card and raw track rows
        at the very bottom of the page.
        """

        frame, layout = card("Generated audio", icon_name="audio")

        tracks = job.audio_timeline.tracks if job.audio_timeline is not None else []
        plan = job.sound_design_plan

        narrated_scene_count = sum(1 for scene in job.scenes if not scene.silent)
        voice_tracks = self._tracks_of(tracks, AudioTrackType.VOICEOVER)
        sfx_tracks = self._tracks_of(tracks, AudioTrackType.SOUND_EFFECT)
        music_tracks = self._tracks_of(tracks, AudioTrackType.BACKGROUND_MUSIC)

        self._add_audio_category(
            layout,
            title="Voiceover",
            tracks=voice_tracks,
            count_text=(
                f"{len(voice_tracks)} of {narrated_scene_count} "
                + (
                    "narrated scenes"
                    if narrated_scene_count < len(job.scenes)
                    else "scenes"
                )
            ),
            labeler=lambda track: self._voice_label(track),
            empty_text="No voiceover generated yet - use Generate voiceover above.",
            noun="voiceover files",
            caption=lambda track: self._spoken_text(job, track),
        )

        sfx_planned = (
            f" ({sum(c.status == SoundDesignItemStatus.GENERATED for c in plan.sfx_cues)}"
            f" of {len(plan.sfx_cues)} planned cues generated)"
            if plan is not None and plan.sfx_cues
            else ""
        )
        self._add_audio_category(
            layout,
            title="Sound effects",
            tracks=sfx_tracks,
            count_text=f"{len(sfx_tracks)} effect(s){sfx_planned}",
            labeler=lambda track: self._sfx_label(track, plan),
            empty_text="No sound effects generated yet.",
            noun="sound effects",
        )

        layout.addWidget(
            small_muted(
                "Music mode: "
                + (
                    "one continuous track for the whole video"
                    if job.music_mode == MusicMode.CONTINUOUS
                    else "separate pieces, one per mood"
                )
                + " (change it in Content, Project settings)."
            )
        )
        music_planned = (
            f" ({sum(m.status == SoundDesignItemStatus.GENERATED for m in plan.music_segments)}"
            f" of {len(plan.music_segments)} planned segments generated)"
            if plan is not None and plan.music_segments
            else ""
        )
        self._add_audio_category(
            layout,
            title="Music",
            tracks=music_tracks,
            count_text=f"{len(music_tracks)} track(s){music_planned}",
            labeler=lambda track: self._music_label(track, plan),
            empty_text="No background music generated yet.",
            noun="music tracks",
        )

        self._layout.addWidget(frame)

    @staticmethod
    def _tracks_of(
        tracks: list[AudioTrack], track_type: AudioTrackType
    ) -> list[AudioTrack]:
        return sorted(
            (track for track in tracks if track.track_type == track_type),
            key=lambda track: track.start_time_seconds,
        )

    @staticmethod
    def _format_seconds(seconds: float) -> str:
        if seconds >= 60:
            return f"{int(seconds // 60)}m {seconds % 60:.0f}s"

        return f"{seconds:.1f}s"

    def _add_audio_category(
        self,
        layout: QVBoxLayout,
        *,
        title: str,
        tracks: list[AudioTrack],
        count_text: str,
        labeler: Callable[[AudioTrack], str],
        empty_text: str,
        noun: str = "files",
        caption: Callable[[AudioTrack], str | None] | None = None,
    ) -> None:
        layout.addWidget(subheading(title))

        if not tracks:
            layout.addWidget(small_muted(empty_text))

            return

        total = sum(track.duration_seconds for track in tracks)
        providers = sorted({track.provider for track in tracks if track.provider})
        provider_text = f" · {', '.join(providers)}" if providers else ""

        layout.addWidget(
            muted(f"{count_text} · {self._format_seconds(total)} total{provider_text}")
        )

        if any(is_dry_run_placeholder(track.source_file) for track in tracks):
            # Live, 2026-10-23: a key was replaced and a provider added while the app was running;
            # providers are built once at start-up, so the voices came out as silent placeholders and
            # the only hint was a small grey note on each row.
            layout.addWidget(
                status_label(
                    "These are placeholders - no real audio. No working provider was loaded for "
                    "this when the app started. If you just added a provider or changed a key, "
                    "close and reopen Mission Automation, then generate again.",
                    role="warning",
                )
            )

        rows: list[QWidget] = []

        for track in tracks:
            row_widget = QWidget()
            stack = QVBoxLayout(row_widget)
            stack.setContentsMargins(0, 0, 0, 0)
            stack.setSpacing(2)
            stack.addLayout(self._audio_file_row(track, labeler(track)))

            spoken = caption(track) if caption is not None else None

            if spoken:
                spoken_label = small_muted(f"“{spoken}”")
                spoken_label.setWordWrap(True)
                spoken_label.setTextInteractionFlags(
                    Qt.TextInteractionFlag.TextSelectableByMouse
                )
                stack.addWidget(spoken_label)

            rows.append(row_widget)

        # A long project has one row per scene per category - show the
        # first few, the rest on request.
        layout.addWidget(
            ExpandableList(rows, visible_count=_AUDIO_ROWS_VISIBLE, noun=noun)
        )

    def _audio_file_row(self, track: AudioTrack, label: str) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)

        row.addWidget(
            small_muted(
                f"{label} · {self._format_seconds(track.duration_seconds)} · "
                f"{Path(track.source_file).name}"
            ),
            stretch=1,
        )

        if is_dry_run_placeholder(track.source_file):
            row.addWidget(small_muted("(placeholder - no real audio)"))
        elif not Path(track.source_file).is_file():
            row.addWidget(small_muted("(file not found)"))
        else:
            play_button = button("Play", variant="ghost", icon_name="play")
            play_button.clicked.connect(
                lambda _checked=False, path=track.source_file: self._open_audio_file(
                    path
                )
            )
            row.addWidget(play_button)

        return row

    @staticmethod
    def _open_audio_file(path: str) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(path).resolve())))

    @staticmethod
    def _spoken_text(job: VideoJob, track: AudioTrack) -> str | None:
        """What the voice says in this file: the narration of the scene it was made for."""

        scene_number = track.metadata.get("scene_number")

        for scene in job.scenes:
            if scene.scene_number == scene_number:
                return " ".join(scene.narration.split()) or None

        return None

    @staticmethod
    def _voice_label(track: AudioTrack) -> str:
        scene_number = track.metadata.get("scene_number")

        return f"Scene {scene_number}" if scene_number is not None else "Narration"

    @staticmethod
    def _sfx_label(track: AudioTrack, plan: SoundDesignPlan | None) -> str:
        if plan is not None:
            cue = next(
                (c for c in plan.sfx_cues if c.audio_track_id == str(track.id)), None
            )

            if cue is not None:
                return f"Scene {cue.scene_number}: {cue.generation_prompt[:60]}"

        return f"Effect at {track.start_time_seconds:.1f}s"

    @staticmethod
    def _music_label(track: AudioTrack, plan: SoundDesignPlan | None) -> str:
        if plan is not None:
            segment = next(
                (m for m in plan.music_segments if m.audio_track_id == str(track.id)),
                None,
            )

            if segment is not None:
                return (
                    f"Scenes {segment.start_scene_number}-{segment.end_scene_number}: "
                    f"{segment.mood_description[:60]}"
                )

        return f"Music at {track.start_time_seconds:.1f}s"

    def _build_audio_inclusion_card(self, job: VideoJob) -> None:
        """
        REQ-13: which already-generated audio actually reaches the
        final render mix. Voiceover, background music, and sound
        effects always generate regardless of these toggles - see
        AudioInclusionPreferences' own docstring - this only decides
        what's muxed into the finished video, so it's safe to change
        after generation without re-running anything.
        """

        frame, layout = card("Audio mix", icon_name="audio")

        layout.addWidget(
            small_muted(
                "Choose which audio ends up in the final render. Turning "
                "music or sound effects off leaves them out of the mix and "
                "stops Render from generating them; nothing already "
                "generated is deleted. The voiceover is always generated."
            )
        )

        preferences = job.audio_inclusion_preferences

        native_clip_checkbox = QCheckBox("Use the AI-generated clips' own native audio")
        native_clip_checkbox.setChecked(preferences.include_native_clip_audio)
        native_clip_checkbox.setToolTip(
            "Only has an effect once native clip audio has been "
            "extracted for a scene - most jobs won't have any yet."
        )
        layout.addWidget(native_clip_checkbox)

        voiceover_checkbox = QCheckBox("Include voiceover")
        voiceover_checkbox.setChecked(preferences.include_voiceover)
        layout.addWidget(voiceover_checkbox)

        music_checkbox = QCheckBox("Include background music")
        music_checkbox.setChecked(preferences.include_music)
        layout.addWidget(music_checkbox)

        sound_effects_checkbox = QCheckBox("Include sound effects")
        sound_effects_checkbox.setChecked(preferences.include_sound_effects)
        layout.addWidget(sound_effects_checkbox)

        generate_missing_checkbox = QCheckBox(
            "Render may generate missing music and sound effects (uses credits)"
        )
        generate_missing_checkbox.setChecked(preferences.render_generates_missing_audio)
        generate_missing_checkbox.setToolTip(
            "Off: Render only mixes the music and sound effects you already generated "
            "here, and never spends credits on them by itself."
        )
        layout.addWidget(generate_missing_checkbox)

        save_button = button("Save audio mix settings", icon_name="check")
        save_button.clicked.connect(
            lambda: self._handle_save_audio_inclusion_preferences(
                native_clip_checkbox=native_clip_checkbox,
                voiceover_checkbox=voiceover_checkbox,
                music_checkbox=music_checkbox,
                sound_effects_checkbox=sound_effects_checkbox,
                generate_missing_checkbox=generate_missing_checkbox,
            )
        )
        layout.addWidget(save_button, alignment=_LEFT)

        self._layout.addWidget(frame)

    def _handle_save_audio_inclusion_preferences(
        self,
        *,
        native_clip_checkbox: QCheckBox,
        voiceover_checkbox: QCheckBox,
        music_checkbox: QCheckBox,
        sound_effects_checkbox: QCheckBox,
        generate_missing_checkbox: QCheckBox,
    ) -> None:
        job = self._current_job()

        if job is None:
            return

        preferences = job.audio_inclusion_preferences

        preferences.include_native_clip_audio = native_clip_checkbox.isChecked()
        preferences.include_voiceover = voiceover_checkbox.isChecked()
        preferences.include_music = music_checkbox.isChecked()
        preferences.include_sound_effects = sound_effects_checkbox.isChecked()
        preferences.render_generates_missing_audio = (
            generate_missing_checkbox.isChecked()
        )

        self._on_change()

    def _build_summary_card(self) -> None:
        summary = self._last_audio_summary

        if summary is None:
            return

        frame, layout = card("Last 'Generate all audio' run", icon_name="audio")

        for result in summary.results:
            layout.addWidget(badge(f"{result.component} · {result.status.value}"))
            layout.addWidget(
                status_label(result.detail, role=_COMPONENT_STATUS_ROLE[result.status])
            )

        self._layout.addWidget(frame)

    def _build_sound_design_card(self, job: VideoJob) -> None:
        """
        Review-and-approve panel for the content-aware SoundDesignPlan
        (SceneSoundDesignService): every planned SFX cue and music
        mood segment listed individually - editable prompt, estimated
        cost, status, and its own Generate button - plus one "generate
        all" per category. Absent entirely when the job has no plan
        (older jobs, or sound design generation not yet run).
        """

        plan = job.sound_design_plan

        if plan is None:
            if self._regenerate_sound_design_plan is not None and job.scenes:
                frame, layout = card("Sound design plan", icon_name="audio")
                layout.addWidget(
                    small_muted(
                        "No sound design plan yet - generate one from this "
                        "video's narration."
                    )
                )
                self._add_regenerate_plan_button(layout, "Generate sound design plan")
                self._layout.addWidget(frame)

            return

        frame, layout = card("Sound design plan", icon_name="audio")

        layout.addWidget(
            small_muted(
                "Scene-specific sound effects and a music mood curve, "
                "generated from this video's actual narration. Edit a "
                "prompt before generating if it doesn't fit."
            )
        )

        if self._regenerate_sound_design_plan is not None:
            self._add_regenerate_plan_button(layout, "Regenerate sound design plan")

        self._build_sfx_cue_rows(layout, job=job, plan=plan)
        self._build_music_segment_rows(layout, job=job, plan=plan)

        self._layout.addWidget(frame)

    def _add_regenerate_plan_button(self, layout: QVBoxLayout, text: str) -> None:
        regenerate_button = button(text, variant="ghost")
        regenerate_button.clicked.connect(self._handle_regenerate_sound_design_plan)
        layout.addWidget(regenerate_button, alignment=Qt.AlignmentFlag.AlignLeft)

    def _handle_regenerate_sound_design_plan(self) -> None:
        """
        Replace the whole plan with a freshly generated one. Audio already
        generated from the OLD plan's cues/moods is dropped from the mix
        only AFTER the new plan was made successfully (its items no longer
        exist, so their tracks would otherwise linger unmatched), so a
        failed generation changes nothing.
        """

        job = self._current_job()

        if job is None or self._regenerate_sound_design_plan is None:
            return

        old_plan = job.sound_design_plan

        try:
            self._regenerate_sound_design_plan(job)
        except Exception as error:  # noqa: BLE001 - shown to the operator
            show_recoverable_error(
                self,
                "Sound design plan failed",
                str(error),
                on_retry=self._handle_regenerate_sound_design_plan,
            )

            return

        if old_plan is not None:
            for cue in old_plan.sfx_cues:
                self._discard_matching_audio_track(job, cue.audio_track_id)

            for segment in old_plan.music_segments:
                self._discard_matching_audio_track(job, segment.audio_track_id)

        self._on_change()

    def _build_sfx_cue_rows(
        self, layout: QVBoxLayout, *, job: VideoJob, plan: SoundDesignPlan
    ) -> None:
        layout.addWidget(subheading("Planned sound effects"))

        if not plan.sfx_cues:
            layout.addWidget(small_muted("No sound-effect cues were planned."))
        else:
            pending_cost = sum(
                cue.estimated_cost_usd
                for cue in plan.sfx_cues
                if cue.status != SoundDesignItemStatus.GENERATED
            )
            layout.addWidget(
                small_muted(
                    f"{len(plan.sfx_cues)} cue(s) · "
                    f"${pending_cost:.4f} estimated for what's not yet generated"
                )
            )

            for cue in plan.sfx_cues:
                layout.addLayout(self._sfx_cue_row(job, cue))

            all_button = button("Generate all sound effects", variant="primary")
            all_button.clicked.connect(lambda: self._handle_generate_all_sfx(job))
            layout.addWidget(all_button, alignment=_LEFT)

    def _build_music_segment_rows(
        self, layout: QVBoxLayout, *, job: VideoJob, plan: SoundDesignPlan
    ) -> None:
        layout.addWidget(subheading("Planned music"))

        if not plan.music_segments:
            layout.addWidget(small_muted("No music mood segments were planned."))
        else:
            for segment in plan.music_segments:
                layout.addLayout(self._music_segment_row(job, segment))

            all_button = button("Generate all music segments", variant="primary")
            all_button.clicked.connect(lambda: self._handle_generate_all_music(job))
            layout.addWidget(all_button, alignment=_LEFT)

    def _sfx_cue_row(self, job: VideoJob, cue: SoundEffectCueDirective) -> QVBoxLayout:
        row_layout = QVBoxLayout()
        row_layout.setContentsMargins(0, 4, 0, 4)
        row_layout.setSpacing(2)

        header_row = QHBoxLayout()
        header_row.addWidget(subheading(f"Scene {cue.scene_number}"))
        header_row.addWidget(
            status_label(cue.status.value, role=_ITEM_STATUS_ROLE[cue.status])
        )
        header_row.addWidget(small_muted(f"${cue.estimated_cost_usd:.4f}"))
        header_row.addStretch()
        row_layout.addLayout(header_row)

        prompt_input = QLineEdit(cue.generation_prompt)
        prompt_input.textChanged.connect(
            lambda text, c=cue: setattr(c, "generation_prompt", text)
        )
        row_layout.addWidget(prompt_input)

        row_layout.addWidget(small_muted(cue.rationale))

        button_row = QHBoxLayout()

        generate_button = button(
            "Regenerate"
            if cue.status == SoundDesignItemStatus.GENERATED
            else "Generate"
        )
        generate_button.clicked.connect(
            lambda: self._handle_generate_sfx_cue(job, str(cue.id))
        )
        button_row.addWidget(generate_button)

        remove_button = button("Remove", variant="ghost")
        remove_button.clicked.connect(
            lambda _checked=False, cue_id=str(cue.id): (
                self._handle_remove_sfx_cue(job, cue_id)
            )
        )
        button_row.addWidget(remove_button)

        button_row.addStretch()
        row_layout.addLayout(button_row)

        return row_layout

    def _music_segment_row(
        self, job: VideoJob, segment: MusicMoodSegment
    ) -> QVBoxLayout:
        row_layout = QVBoxLayout()
        row_layout.setContentsMargins(0, 4, 0, 4)
        row_layout.setSpacing(2)

        header_row = QHBoxLayout()
        header_row.addWidget(
            subheading(
                f"Scenes {segment.start_scene_number}-{segment.end_scene_number}"
            )
        )
        header_row.addWidget(
            status_label(segment.status.value, role=_ITEM_STATUS_ROLE[segment.status])
        )
        header_row.addWidget(
            small_muted(f"${self._music_segment_cost(job, segment):.2f}")
        )
        header_row.addStretch()
        row_layout.addLayout(header_row)

        mood_input = QLineEdit(segment.mood_description)
        mood_input.textChanged.connect(
            lambda text, s=segment: setattr(s, "mood_description", text)
        )
        row_layout.addWidget(mood_input)

        row_layout.addWidget(small_muted(segment.rationale))

        button_row = QHBoxLayout()

        generate_button = button(
            "Regenerate"
            if segment.status == SoundDesignItemStatus.GENERATED
            else "Generate"
        )
        generate_button.clicked.connect(
            lambda: self._handle_generate_music_segment(job, str(segment.id))
        )
        button_row.addWidget(generate_button)

        remove_button = button("Remove", variant="ghost")
        remove_button.clicked.connect(
            lambda _checked=False, segment_id=str(segment.id): (
                self._handle_remove_music_segment(job, segment_id)
            )
        )
        button_row.addWidget(remove_button)

        button_row.addStretch()
        row_layout.addLayout(button_row)

        return row_layout

    @staticmethod
    def _music_segment_cost(job: VideoJob, segment: MusicMoodSegment) -> float:
        if job.video_timeline is None:
            return 0.0

        items_by_scene = {item.scene_number: item for item in job.video_timeline.items}
        start_item = items_by_scene.get(segment.start_scene_number)
        end_item = items_by_scene.get(segment.end_scene_number)

        if start_item is None or end_item is None:
            return 0.0

        span_seconds = end_item.end_time_seconds - start_item.start_time_seconds

        return segment.estimated_cost_usd(segment_duration_seconds=span_seconds)

    @_announced("generating the sound effect", "Sound effect generated")
    def _handle_generate_sfx_cue(self, job: VideoJob, cue_id: str) -> None:
        try:
            self._media_generation_pipeline.generate_single_sfx_cue(job, cue_id)
        except (RuntimeError, ValueError) as error:
            self._record_error(job, f"Sound-effect generation failed: {error}")

            return

        self._on_change()

    @_announced("generating the sound effects", "Sound effects generated")
    def _handle_generate_all_sfx(self, job: VideoJob) -> None:
        plan = job.sound_design_plan

        if plan is None:
            return

        for cue in list(plan.sfx_cues):
            if cue.status == SoundDesignItemStatus.GENERATED:
                continue

            try:
                self._media_generation_pipeline.generate_single_sfx_cue(
                    job, str(cue.id)
                )
            except (RuntimeError, ValueError) as error:
                job.errors.append(
                    f"Sound-effect generation failed for scene "
                    f"{cue.scene_number}: {error}"
                )

        self._on_change()

    @_announced("generating the music piece", "Music piece generated")
    def _handle_generate_music_segment(self, job: VideoJob, segment_id: str) -> None:
        try:
            self._media_generation_pipeline.generate_single_music_segment(
                job, segment_id
            )
        except (RuntimeError, ValueError) as error:
            self._record_error(job, f"Music generation failed: {error}")

            return

        self._on_change()

    def _handle_remove_sfx_cue(self, job: VideoJob, cue_id: str) -> None:
        """
        REQ-10(b): a real Remove, not just Regenerate - surfaced by a
        real finding this session (a generated SFX cue inventing
        "dogs barking" for a scene the narration never mentioned;
        regenerating only rerolls to a different guess, it can never
        remove an unwanted cue outright). Same shape as
        content_studio_view.py's own _handle_remove_research_gap -
        filter the owning list by id, no confirmation dialog. Also
        clears the matching AudioTrack if this cue was already
        generated, so a removed cue's own audio never lingers in the
        real mix.
        """

        plan = job.sound_design_plan

        if plan is None:
            return

        removed = next((cue for cue in plan.sfx_cues if str(cue.id) == cue_id), None)

        plan.sfx_cues = [cue for cue in plan.sfx_cues if str(cue.id) != cue_id]

        self._discard_matching_audio_track(
            job, removed.audio_track_id if removed is not None else None
        )

        self._on_change()

    def _handle_remove_music_segment(self, job: VideoJob, segment_id: str) -> None:
        plan = job.sound_design_plan

        if plan is None:
            return

        removed = next(
            (
                segment
                for segment in plan.music_segments
                if str(segment.id) == segment_id
            ),
            None,
        )

        plan.music_segments = [
            segment for segment in plan.music_segments if str(segment.id) != segment_id
        ]

        self._discard_matching_audio_track(
            job, removed.audio_track_id if removed is not None else None
        )

        self._on_change()

    @staticmethod
    def _discard_matching_audio_track(
        job: VideoJob, audio_track_id: str | None
    ) -> None:
        if audio_track_id is None or job.audio_timeline is None:
            return

        job.audio_timeline.tracks = [
            track
            for track in job.audio_timeline.tracks
            if str(track.id) != audio_track_id
        ]

    @_announced("generating the music", "Music generated")
    def _handle_generate_all_music(self, job: VideoJob) -> None:
        plan = job.sound_design_plan

        if plan is None:
            return

        if job.music_mode == MusicMode.CONTINUOUS:
            # One composed track covers every planned mood.
            try:
                self._media_generation_pipeline.run_music(job)
            except (RuntimeError, ValueError) as error:
                self._record_error(job, f"Music generation failed: {error}")

                return

            self._on_change()

            return

        for segment in list(plan.music_segments):
            if segment.status == SoundDesignItemStatus.GENERATED:
                continue

            try:
                self._media_generation_pipeline.generate_single_music_segment(
                    job, str(segment.id)
                )
            except (RuntimeError, ValueError) as error:
                job.errors.append(
                    "Music generation failed for segment "
                    f"{segment.start_scene_number}-{segment.end_scene_number}: "
                    f"{error}"
                )

        self._on_change()

    def _build_voice_card(self, job: VideoJob) -> None:
        frame, layout = card("Voiceover", icon_name="audio")

        layout.addWidget(
            badge(f"{job.voice_strategy.value} · {job.voice_status.value}")
        )

        if job.voice_provider:
            layout.addWidget(small_muted(f"Provider: {job.voice_provider}"))

        if job.voice_file:
            layout.addWidget(small_muted(f"File: {job.voice_file}"))
        else:
            layout.addWidget(
                small_muted(
                    "No voiceover file yet - use Generate voiceover above, or "
                    "run render in the Render Workspace."
                )
            )

        self._layout.addWidget(frame)

    def _build_timeline_card(self, job: VideoJob) -> None:
        frame, layout = card("Audio timeline", icon_name="audio")

        timeline = job.audio_timeline

        if timeline is None or not timeline.tracks:
            layout.addWidget(small_muted("No audio timeline yet."))
            self._layout.addWidget(frame)

            return

        layout.addWidget(
            muted(
                f"{len(timeline.tracks)} track(s), "
                f"{timeline.total_duration_seconds:.1f}s total, "
                f"{timeline.sample_rate}Hz / {timeline.channels}ch."
            )
        )

        for track in timeline.tracks:
            layout.addLayout(self._track_row(track))

        self._layout.addWidget(frame)

    @staticmethod
    def _track_row(track: AudioTrack) -> QVBoxLayout:
        row_layout = QVBoxLayout()
        row_layout.setContentsMargins(0, 4, 0, 4)
        row_layout.setSpacing(2)

        row_layout.addWidget(subheading(track.track_type.value))
        row_layout.addWidget(
            small_muted(
                f"{track.start_time_seconds:.1f}s - "
                f"{track.start_time_seconds + track.duration_seconds:.1f}s "
                f"· volume {track.volume:.2f} · {track.source_file}"
            )
        )

        directive_summary = ProductionAudioView._directive_summary(track)

        if directive_summary:
            row_layout.addWidget(small_muted(directive_summary))

        return row_layout

    @staticmethod
    def _directive_summary(track: AudioTrack) -> str | None:
        """
        Summarize the creative directive that produced this track.

        Voiceover tracks carry the resolved voice blueprint's
        emotion/pace/energy/speed (set by VoiceGenerationService);
        music and sound-effect tracks carry the resolved preset and
        library query (set by MusicGenerationService/
        SoundEffectGenerationService). Neither was previously shown
        anywhere - only the resulting audio file path was.
        """

        metadata = track.metadata

        if track.track_type == AudioTrackType.VOICEOVER:
            parts = [
                f"{label}: {metadata[key]}"
                for label, key in (
                    ("emotion", "emotion"),
                    ("pace", "pace"),
                    ("energy", "energy"),
                    ("speed", "speed"),
                )
                if key in metadata
            ]
        else:
            parts = [
                f"{label}: {metadata[key]}"
                for label, key in (
                    ("preset", "resolved_preset_id"),
                    ("intensity", "intensity"),
                    ("query", "library_query"),
                )
                if key in metadata
            ]

        return " · ".join(parts) if parts else None

    def _handle_run_voice(self) -> None:
        self._run_stage(self._media_generation_pipeline.run_voice, "Voice generation")

    def _handle_run_timeline(self) -> None:
        self._run_stage(
            self._media_generation_pipeline.run_timeline, "Timeline generation"
        )

    def _handle_run_music(self) -> None:
        self._run_stage(self._media_generation_pipeline.run_music, "Music generation")

    def _handle_run_sound_effects(self) -> None:
        self._run_stage(
            self._media_generation_pipeline.run_sound_effects,
            "Sound effect generation",
        )

    @_announced("generating the voiceover, music and sound effects", "Audio generated")
    def _handle_run_all_audio(self) -> None:
        job = self._current_job()

        if job is None:
            return

        summary = self._media_generation_pipeline.run_all_audio(job)
        self._last_audio_summary = summary

        for result in summary.failed_components:
            job.errors.append(f"{result.component} generation failed: {result.detail}")

        self._on_change()

    def _run_stage(self, stage: Callable[[VideoJob], VideoJob], label: str) -> None:
        job = self._current_job()

        if job is None:
            return

        token = begin_busy(f"Working: {label.lower()}...")
        QApplication.processEvents()

        try:
            stage(job)
        except (RuntimeError, ValueError) as error:
            end_busy(token)
            self._record_error(
                job,
                f"{label} failed: {error}",
                on_retry=lambda: self._run_stage(stage, label),
            )

            return

        end_busy(token)
        self._on_change()
        notify_success(f"{label} finished")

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
