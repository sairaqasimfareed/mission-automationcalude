"""The added transitions, filters and effects really run in FFmpeg (2026-12-12)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from src.models.effect_registry import EffectCategory
from src.models.ffmpeg_config import FFmpegCapabilities
from src.models.filter_graph import FilterChain, FilterMediaType
from src.models.render_graph import RenderNode, RenderNodeStatus, RenderNodeType
from src.services.effect_registry_service import EffectRegistryService
from src.services.transition_execution_service import TransitionExecutionService
from src.services.video_filter_translation_service import VideoFilterTranslationService

_NEW_TRANSITIONS = [
    "smooth_left",
    "smooth_right",
    "smooth_up",
    "smooth_down",
    "circle_open",
    "circle_close",
    "zoom_in",
    "blur",
    "white_flash",
    "clock_wipe",
    "cover_left",
    "cover_right",
    "reveal_left",
    "reveal_right",
]
_NEW_VISUALS = [
    "faded_photo",
    "vintage_film",
    "noir",
    "cold_night",
    "soft_dreamy",
    "bright_daylight",
    "soft_glow",
    "film_flicker",
    "blur_in",
]
_CAPS = FFmpegCapabilities(
    ffmpeg_available=True,
    ffprobe_available=True,
    ffmpeg_path="ffmpeg",
    ffprobe_path="ffprobe",
    filters={"eq", "colorbalance", "null", "gblur", "unsharp", "zoompan"},
)
_NEEDS_FFMPEG = pytest.mark.skipif(
    shutil.which("ffmpeg") is None, reason="needs ffmpeg"
)


def _run(graph: str, inputs: list[str], tmp_path: Path) -> None:
    command = ["ffmpeg", "-hide_banner", "-y"]

    for source in inputs:
        command += ["-f", "lavfi", "-i", source]

    command += ["-filter_complex", graph, "-map", "[out]", "-pix_fmt", "yuv420p"]
    command.append(str(tmp_path / "out.mp4"))
    run = subprocess.run(command, capture_output=True, text=True)

    assert run.returncode == 0, run.stderr[-800:]


@pytest.mark.parametrize("name", _NEW_TRANSITIONS)
def test_every_new_transition_is_registered_and_overlaps(name: str) -> None:
    registry = EffectRegistryService.with_default_presets()

    assert registry.get(f"transition.{name}") is not None
    assert name in TransitionExecutionService.OVERLAP_TRANSITION_TYPES


@_NEEDS_FFMPEG
@pytest.mark.parametrize("name", _NEW_TRANSITIONS)
def test_every_new_transition_runs_in_ffmpeg(name: str, tmp_path: Path) -> None:
    xfade = VideoFilterTranslationService._xfade_transition_name(name)

    _run(
        f"[0:v][1:v]xfade=transition={xfade}:duration=0.5:offset=0.5[out]",
        ["color=c=red:s=160x90:r=10:d=1", "color=c=blue:s=160x90:r=10:d=1"],
        tmp_path,
    )


def _translate(preset_id: str, node_type: RenderNodeType):  # type: ignore[no-untyped-def]
    common: dict[str, object] = {
        "scene_number": 1,
        "track_index": 0,
        "layer_index": 0,
        "preset_id": preset_id,
        "start_time_seconds": 0.0,
        "end_time_seconds": 2.0,
        "duration_seconds": 2.0,
        "scene_start_time_seconds": 0.0,
        "scene_end_time_seconds": 2.0,
        "scene_duration_seconds": 2.0,
        "local_start_offset_seconds": 0.0,
        "implementation": {},
    }

    if node_type == RenderNodeType.ANIMATION:
        common.update(
            animation_type=preset_id.split(".")[1],
            target=None,
            local_end_offset_seconds=2.0,
        )
    else:
        common.update(effect_type="visual", timing_mode="full_scene")

    node = RenderNode(
        node_type=node_type,
        status=RenderNodeStatus.READY,
        scene_number=1,
        start_time_seconds=0.0,
        end_time_seconds=2.0,
        duration_seconds=2.0,
        payload=common,
    )

    return VideoFilterTranslationService().translate_scene_node(
        render_node=node,
        input_label="0:v",
        output_label="out",
        width=160,
        height=90,
        frame_rate=10.0,
        capabilities=_CAPS,
    )


@_NEEDS_FFMPEG
@pytest.mark.parametrize(
    "preset_id,node_type",
    [(f"visual.{n}", RenderNodeType.VISUAL_EFFECT) for n in _NEW_VISUALS]
    + [("animation.punch_in", RenderNodeType.ANIMATION)],
)
def test_every_new_filter_and_effect_runs_in_ffmpeg(
    preset_id: str, node_type: RenderNodeType, tmp_path: Path
) -> None:
    registry = EffectRegistryService.with_default_presets()
    category = registry.get(preset_id).category

    assert category in (EffectCategory.VISUAL, EffectCategory.ANIMATION)

    translation = _translate(preset_id, node_type)
    chain = FilterChain(
        media_type=FilterMediaType.VIDEO,
        nodes=translation.filters,
        input_labels=["0:v"],
        output_label="out",
    )

    _run(
        ";".join(chain.render_expressions()),
        ["testsrc2=s=160x90:r=10:d=2"],
        tmp_path,
    )
