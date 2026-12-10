"""Camera shake (2026-12-10): the filter is real, stays inside the picture, and only runs in its window."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from src.models.ffmpeg_config import FFmpegCapabilities
from src.models.render_graph import RenderNode, RenderNodeStatus, RenderNodeType
from src.services.effect_registry_service import EffectRegistryService
from src.services.video_filter_translation_service import VideoFilterTranslationService

_CAPS = FFmpegCapabilities(
    ffmpeg_available=True,
    ffprobe_available=True,
    ffmpeg_path="ffmpeg",
    ffprobe_path="ffprobe",
    filters={"scale", "crop"},
)


def _node(intensity: str = "high", start: float = 1.0, end: float = 2.0) -> RenderNode:
    return RenderNode(
        node_type=RenderNodeType.ANIMATION,
        status=RenderNodeStatus.READY,
        scene_number=1,
        start_time_seconds=0.0,
        end_time_seconds=4.0,
        duration_seconds=4.0,
        payload={
            "scene_number": 1,
            "track_index": 0,
            "layer_index": 0,
            "preset_id": "animation.camera_shake",
            "animation_type": "camera_shake",
            "target": None,
            "intensity": intensity,
            "start_time_seconds": 0.0 + start,
            "end_time_seconds": end,
            "duration_seconds": end - start,
            "scene_start_time_seconds": 0.0,
            "scene_end_time_seconds": 4.0,
            "scene_duration_seconds": 4.0,
            "local_start_offset_seconds": start,
            "local_end_offset_seconds": end,
            "implementation": {},
        },
    )


def _translate(width: int = 320, height: int = 180, **kw: object):  # type: ignore[no-untyped-def]
    return VideoFilterTranslationService().translate_scene_node(
        render_node=_node(**kw),  # type: ignore[arg-type]
        input_label="in",
        output_label="out",
        width=width,
        height=height,
        frame_rate=25.0,
        capabilities=_CAPS,
    )


def test_the_preset_is_registered_and_translated_to_scale_and_crop() -> None:
    assert EffectRegistryService.with_default_presets().get("animation.camera_shake")

    translation = _translate()

    assert [f.filter_name for f in translation.filters] == ["scale", "crop"]
    assert not translation.skipped
    assert translation.filters[-1].output_labels == ["out"]


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_real_ffmpeg_shakes_only_inside_the_window_and_keeps_the_size(
    tmp_path: Path,
) -> None:
    translation = _translate(start=1.0, end=2.0)
    scale, crop = translation.filters
    graph = (
        f"[0:v]scale={scale.options['w']}:{scale.options['h']}[s];"
        f"[s]crop=w={crop.options['w']}:h={crop.options['h']}:x={crop.options['x']}"
        f":y={crop.options['y']}:exact=1[o]"
    )
    out = tmp_path / "out.mp4"
    run = subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=gray:s=320x180:r=25:d=3,drawgrid=width=40:height=40:thickness=2:color=white",
            "-filter_complex",
            graph,
            "-map",
            "[o]",
            "-pix_fmt",
            "yuv420p",
            str(out),
        ],
        capture_output=True,
        text=True,
    )

    assert run.returncode == 0, run.stderr[-600:]

    def frame(t: float) -> bytes:
        return subprocess.run(
            [
                "ffmpeg",
                "-hide_banner",
                "-ss",
                str(t),
                "-i",
                str(out),
                "-frames:v",
                "1",
                "-f",
                "rawvideo",
                "-pix_fmt",
                "gray",
                "-",
            ],
            capture_output=True,
        ).stdout

    def gap(a: bytes, b: bytes) -> float:
        return sum(abs(x - y) for x, y in zip(a, b, strict=True)) / len(a)

    still_a, still_b = frame(0.2), frame(0.6)
    shaking = [frame(1.0 + i * 0.04) for i in range(8)]
    moved = [gap(shaking[i], shaking[i + 1]) for i in range(7)]

    assert len(still_a) == 320 * 180
    assert gap(still_a, still_b) < 0.5  # before the window the picture holds still
    assert max(moved) > 2.0  # inside it the picture moves from frame to frame
    assert gap(frame(2.6), frame(2.8)) < 0.5  # and settles again after it
