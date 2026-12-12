"""A few seconds of one cut, or one scene, rendered the way the full video would render it (2026-12-12).

The clips are cut down to the piece around the cut, and the real edit (genre rules, Smart editing picks and
the operator's choices, worked out for the whole video) is applied to those pieces by the real renderer, with
the voice around the cut. Music and sound effects are left out so a preview stays quick. Nothing on the
project changes.
"""

from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

from src.models.audio_timeline import AudioTimeline
from src.models.audio_track import AudioTrack, AudioTrackType
from src.models.editing_directives import (
    SceneEditingDirectives,
    TransitionDirective,
)
from src.models.resolved_voice_blueprint import ResolvedVoiceBlueprint
from src.models.scene import Scene
from src.models.video_clip import VideoClip
from src.models.video_job import VideoJob
from src.services.genre_directive_generation_service import transition_overlap_seconds
from src.services.genre_profile_registry_service import GenreProfileRegistryService
from src.services.genre_timeline_pipeline_service import GenreTimelinePipelineService
from src.services.genre_voice_directive_generation_service import (
    GenreVoiceDirectiveGenerationService,
)
from src.services.production_render_service import ProductionRenderService
from src.services.scene_hold import lead_in_seconds
from src.services.smart_edit_service import active_plan
from src.services.voice_resolution_runtime import (
    VoiceResolutionRuntime,
)

# How much of each scene a cut preview shows on each side, and of a scene preview.
CUT_SIDE_SECONDS = 2.5
SCENE_PREVIEW_SECONDS = 6.0
_PREVIEW_RESOLUTION = {"16:9": "854x480", "9:16": "480x854", "1:1": "480x480"}


class CutPreviewService:
    def __init__(
        self,
        *,
        genre_timeline_service: GenreTimelinePipelineService,
        genre_registry: GenreProfileRegistryService,
        production_render_service: ProductionRenderService,
        voice_directive_service: GenreVoiceDirectiveGenerationService,
        voice_resolution_runtime: VoiceResolutionRuntime,
        work_root: Path | None = None,
        ffmpeg: str = "ffmpeg",
    ) -> None:
        self._timeline_service = genre_timeline_service
        self._registry = genre_registry
        self._render = production_render_service
        self._voice_directives = voice_directive_service
        self._voice_runtime = voice_resolution_runtime
        self._work_root = work_root or Path(tempfile.gettempdir()) / "mission_previews"
        self._ffmpeg = ffmpeg

    def preview(self, job: VideoJob, scene_number: int, *, cut: bool) -> Path:
        """Render the cut after `scene_number` (cut=True) or that scene alone, and return the file.

        Raises ValueError when the scenes or their clips are not there."""

        scenes = self._scenes(job, scene_number, cut=cut)
        limit = CUT_SIDE_SECONDS if cut else SCENE_PREVIEW_SECONDS
        folder = self._work_root / str(job.id)
        folder.mkdir(parents=True, exist_ok=True)

        clips: list[VideoClip] = []
        pieces: list[Scene] = []
        windows: list[tuple[int, float, float]] = []  # scene, start in its clip, length

        for index, scene in enumerate(scenes):
            from_end = cut and index == 0
            clip = self._clip(job, scene.scene_number, last=from_end)
            length = min(limit, clip.duration_seconds)
            start = clip.duration_seconds - length if from_end else 0.0
            piece = folder / f"piece_{scene.scene_number}_{index}.mp4"
            self._cut_video(str(clip.local_file), piece, start, length)
            clips.append(
                clip.model_copy(
                    update={
                        "local_file": str(piece),
                        "duration_seconds": length,
                        "clip_sequence_index": 0,
                        "checksum": None,
                    }
                )
            )
            pieces.append(
                scene.model_copy(update={"estimated_duration_seconds": length})
            )
            windows.append((scene.scene_number, start, length))

        timeline = self._timeline_service.build(
            scenes=pieces,
            clips=clips,
            genre_id=job.genre_id,
            prepared_directives=self._directives(job, pieces),
            output_resolution=_PREVIEW_RESOLUTION.get(
                job.aspect_ratio.value, "854x480"
            ),
        ).timeline
        overlap = self._overlap(job)
        audio = self._voice(job, windows, overlap, folder)
        result = self._render.render(
            video_timeline=timeline,
            audio_timeline=audio,
            voice_blueprints=self._blueprints(job, scenes),
            output_file=str(
                folder / f"preview_{scene_number}_{'cut' if cut else 'scene'}.mp4"
            ),
            transition_duration_seconds=overlap,
            include_subtitles=False,
            audio_selection_is_intentional=True,
        )

        if not result.success or not result.output_file:
            raise ValueError(
                result.error_message or "The preview could not be rendered."
            )

        return Path(result.output_file)

    # -------------------------------------------------------------------------------- pieces

    @staticmethod
    def _scenes(job: VideoJob, scene_number: int, *, cut: bool) -> list[Scene]:
        ordered = sorted(job.scenes, key=lambda item: item.scene_number)
        index = next(
            (i for i, s in enumerate(ordered) if s.scene_number == scene_number), None
        )

        if index is None:
            raise ValueError(f"Scene {scene_number} does not exist.")

        if not cut:
            return [ordered[index]]

        if index + 1 >= len(ordered):
            raise ValueError("The last scene has no cut after it.")

        return [ordered[index], ordered[index + 1]]

    @staticmethod
    def _clip(job: VideoJob, scene_number: int, *, last: bool) -> VideoClip:
        clips = sorted(
            (
                c
                for c in job.video_clips
                if c.scene_number == scene_number
                and c.local_file
                and Path(c.local_file).is_file()
            ),
            key=lambda c: c.clip_sequence_index,
        )

        if not clips:
            raise ValueError(f"Scene {scene_number} has no clip yet. Attach one first.")

        return clips[-1] if last else clips[0]

    def _directives(
        self, job: VideoJob, pieces: list[Scene]
    ) -> list[SceneEditingDirectives]:
        """The edit of the whole video, cut down to the previewed scenes and fitted to their length."""

        all_directives = self._timeline_service.genre_directive_service.generate_many(
            scenes=sorted(job.scenes, key=lambda item: item.scene_number),
            genre_id=job.genre_id,
            overrides_by_scene=dict(job.scene_editing_overrides) or None,
            edit_plan=active_plan(job),
        )
        lengths = {s.scene_number: s.estimated_duration_seconds for s in pieces}
        wanted: list[SceneEditingDirectives] = []

        for directives in all_directives:
            length = lengths.get(directives.scene_number)

            if length is None:
                continue

            fitted = directives.model_copy(deep=True)
            fitted.camera.start_offset_seconds = 0.0
            fitted.camera.end_offset_seconds = float(length)

            for animation in fitted.animations:
                animation.start_offset_seconds = 0.0
                animation.duration_seconds = min(
                    animation.duration_seconds or float(length), float(length)
                )

            fitted.sound_effects = []
            wanted.append(fitted)

        # The preview starts and ends in the middle of the video: no fade from or to black at its edges.
        if wanted:
            wanted[0].transition_in = TransitionDirective()
            wanted[-1].transition_out = TransitionDirective()

        return wanted

    def _overlap(self, job: VideoJob) -> float:
        profile = self._registry.resolve(job.genre_id, allow_fallback=True).profile

        return transition_overlap_seconds(profile.editing) if profile else 0.0

    def _blueprints(
        self, job: VideoJob, scenes: list[Scene]
    ) -> list[ResolvedVoiceBlueprint]:
        directives = self._voice_directives.generate_many(
            scenes=scenes, genre_id=job.genre_id, language=job.language
        )

        blueprints: list[ResolvedVoiceBlueprint] = self._voice_runtime.resolve_many(
            [
                (d, s.narration or "...", None)
                for d, s in zip(directives, scenes, strict=True)
            ]
        )

        return blueprints

    # -------------------------------------------------------------------------------- voice

    def _voice(
        self,
        job: VideoJob,
        windows: list[tuple[int, float, float]],
        overlap: float,
        folder: Path,
    ) -> AudioTimeline:
        """The voice heard inside each shown window, placed where the preview shows that moment."""

        spoken: dict[object, AudioTrack] = {}

        for track in job.audio_timeline.tracks if job.audio_timeline else []:
            if track.track_type == AudioTrackType.VOICEOVER:
                spoken.setdefault(track.metadata.get("scene_number"), track)

        tracks: list[AudioTrack] = []
        screen_start = 0.0

        for index, (number, window_start, length) in enumerate(windows):
            voice = spoken.get(number)

            if (
                voice is not None
                and voice.source_file
                and Path(voice.source_file).is_file()
            ):
                # The line starts `lead` after its scene appears (the first scene's at once).
                lead = (
                    lead_in_seconds(job)
                    if number != min(s.scene_number for s in job.scenes)
                    else 0.0
                )
                skip = max(0.0, window_start - lead)
                delay = max(0.0, lead - window_start)
                seconds = min((voice.duration_seconds or 0.0) - skip, length - delay)

                if seconds > 0.05:
                    piece = folder / f"voice_{number}_{index}.wav"
                    self._cut_audio(voice.source_file, piece, skip, seconds)
                    tracks.append(
                        voice.model_copy(
                            update={
                                "source_file": str(piece),
                                "start_time_seconds": screen_start + delay,
                                "duration_seconds": seconds,
                                "metadata": dict(voice.metadata),
                            }
                        )
                    )

            screen_start += length - overlap

        return AudioTimeline(tracks=tracks)

    # -------------------------------------------------------------------------------- ffmpeg

    def _run(self, arguments: list[str], what: str) -> None:
        completed = subprocess.run(
            [self._ffmpeg, "-hide_banner", "-y", *arguments],
            capture_output=True,
            text=True,
            timeout=300,
        )

        if completed.returncode != 0:
            raise ValueError(f"{what} failed: {completed.stderr[-300:]}")

    def _cut_video(
        self, source: str, target: Path, start: float, length: float
    ) -> None:
        self._run(
            [
                "-ss",
                f"{start:.3f}",
                "-i",
                source,
                "-t",
                f"{length:.3f}",
                "-an",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-crf",
                "20",
                str(target),
            ],
            "Cutting the clip",
        )

    def _cut_audio(
        self, source: str, target: Path, start: float, length: float
    ) -> None:
        self._run(
            ["-ss", f"{start:.3f}", "-i", source, "-t", f"{length:.3f}", str(target)],
            "Cutting the voice",
        )
