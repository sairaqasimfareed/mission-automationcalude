"""Preview of one cut / one scene: real clips, real edit, real renderer (2026-12-12)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from src.models.audio_timeline import AudioTimeline
from src.models.audio_track import AudioTrack, AudioTrackStatus, AudioTrackType
from src.models.media_strategy import SceneSourceType
from src.models.scene import Scene
from src.models.video_clip import VideoClip, VideoClipStatus
from src.models.video_job import VideoJob
from src.services.cut_preview_service import CutPreviewService
from src.services.genre_profile_registry_service import GenreProfileRegistryService
from src.services.genre_voice_directive_generation_service import (
    GenreVoiceDirectiveGenerationService,
)
from src.services.production_render_service import ProductionRenderService
from src.services.scene_asset_and_timeline_infrastructure_factory import (
    SceneAssetAndTimelineInfrastructureFactory,
)
from src.services.voice_profile_registry_service import VoiceProfileRegistryService
from src.services.voice_resolution_runtime import VoiceResolutionRuntimeFactory

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")


def test_the_last_scene_has_no_cut_and_a_missing_clip_is_named(tmp_path: Path) -> None:
    job = _job(tmp_path, with_clips=False)

    with pytest.raises(ValueError, match="last scene"):
        CutPreviewService._scenes(job, 2, cut=True)
    with pytest.raises(ValueError, match="Scene 1 has no clip"):
        CutPreviewService._clip(job, 1, last=True)


def _job(tmp_path: Path, *, with_clips: bool = True) -> VideoJob:
    job = VideoJob(
        project_name="P",
        channel_name="C",
        niche="n",
        topic="t",
        genre_id="genre.history",
    )

    for number, colour in ((1, "red"), (2, "blue")):
        job.scenes.append(
            Scene(
                scene_number=number,
                title=f"S{number}",
                narration=f"Line {number}.",
                visual_prompt="p",
                estimated_duration_seconds=4,
            )
        )

        if with_clips:
            path = tmp_path / f"clip{number}.mp4"
            subprocess.run(
                [
                    "ffmpeg",
                    "-hide_banner",
                    "-y",
                    "-f",
                    "lavfi",
                    "-i",
                    f"color=c={colour}:s=320x180:r=30:d=4",
                    "-pix_fmt",
                    "yuv420p",
                    str(path),
                ],
                check=True,
                capture_output=True,
            )
            job.video_clips.append(
                VideoClip(
                    scene_number=number,
                    source_type=SceneSourceType.MANUAL_UPLOAD,
                    duration_seconds=4.0,
                    local_file=str(path),
                    status=VideoClipStatus.READY,
                )
            )

    return job


def test_a_cut_preview_renders_both_sides_and_leaves_the_project_alone(
    tmp_path: Path,
) -> None:
    job = _job(tmp_path)
    before = job.model_dump_json()
    service = _service(tmp_path)

    output = service.preview(job, 1, cut=True)

    seconds = float(
        subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=nk=1:nw=1",
                str(output),
            ],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    )
    assert 4.0 < seconds < 5.0  # 2.5 + 2.5 minus the history genre's 0.6 s dissolve
    assert job.model_dump_json() == before


def _service(tmp_path: Path) -> CutPreviewService:
    registry = GenreProfileRegistryService.with_default_profiles()
    runtime = VoiceResolutionRuntimeFactory().build(
        profiles=VoiceProfileRegistryService.with_default_profiles().list_all(),
        target_provider="elevenlabs",
    )

    return CutPreviewService(
        genre_timeline_service=SceneAssetAndTimelineInfrastructureFactory().build_genre_timeline_pipeline_service(
            genre_registry=registry
        ),
        genre_registry=registry,
        production_render_service=ProductionRenderService(),
        voice_directive_service=GenreVoiceDirectiveGenerationService(
            genre_registry=registry,
            voice_profile_registry=runtime.voice_profile_registry,
        ),
        voice_resolution_runtime=runtime,
        work_root=tmp_path / "previews",
    )


def test_the_voice_around_the_cut_is_in_the_preview(tmp_path: Path) -> None:
    job = _job(tmp_path)
    tracks = []

    for number, start in ((1, 0.0), (2, 4.0)):
        tone = tmp_path / f"voice{number}.wav"
        subprocess.run(
            [
                "ffmpeg",
                "-hide_banner",
                "-y",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=440:duration=3.5",
                str(tone),
            ],
            check=True,
            capture_output=True,
        )
        tracks.append(
            AudioTrack(
                track_type=AudioTrackType.VOICEOVER,
                source_file=str(tone),
                start_time_seconds=start,
                duration_seconds=3.5,
                status=AudioTrackStatus.READY,
                metadata={"scene_number": number, "primary_voice": True},
            )
        )

    job.audio_timeline = AudioTimeline(tracks=tracks)

    output = _service(tmp_path).preview(job, 1, cut=True)

    volume = subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-i",
            str(output),
            "-af",
            "volumedetect",
            "-vn",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
    ).stderr
    assert "max_volume" in volume and "max_volume: -91" not in volume
