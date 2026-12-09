"""How a clip that is shorter than its scene can be made to fit (2026-12-09).

The app never stretches a clip by itself. These are the two fixes it offers the operator, with the limits past which
each stops looking natural: a slowdown of at most 15% (speed 85%), or a held last frame of at most 2 seconds.
"""

from __future__ import annotations

from dataclasses import dataclass

from src.models.scene import Scene
from src.models.video_job import VideoJob
from src.services.scene_hold import CROSSFADE_ALLOWANCE_SECONDS, lead_in_seconds

# A clip is called short (and the render warns) only when it is more than this much shorter than its voice.
SHORT_TOLERANCE_SECONDS = 0.5
MIN_SLOW_SPEED = 0.85
MAX_HOLD_SECONDS = 2.0


def needed_clip_seconds(
    job: VideoJob, scene: Scene, *, estimate_ok: bool = False
) -> float | None:
    """How long this scene's clip has to be: its voice, the crossfade into the next scene and the beat before
    the voice starts - the same sum the render's own length check uses. None when the voice has not been made
    yet, unless `estimate_ok` (then the planned length stands in, for ranking before a voice exists).
    """

    voice = scene.real_narration_duration_seconds

    if voice is None:
        if not estimate_ok:
            return None

        voice = float(scene.estimated_duration_seconds)

    return round(
        voice + CROSSFADE_ALLOWANCE_SECONDS + max(0.0, lead_in_seconds(job)), 2
    )


@dataclass(frozen=True)
class ClipLengthFixOptions:
    clip_seconds: float
    needed_seconds: float
    slow_possible: bool
    slow_speed_percent: int
    hold_possible: bool
    hold_seconds: float

    @property
    def is_short(self) -> bool:
        return self.needed_seconds > self.clip_seconds

    @property
    def any_possible(self) -> bool:
        return self.slow_possible or self.hold_possible


def fix_options(clip_seconds: float, needed_seconds: float) -> ClipLengthFixOptions:
    """What fits a clip of `clip_seconds` into a scene that needs `needed_seconds`."""

    if clip_seconds <= 0 or needed_seconds <= clip_seconds:
        return ClipLengthFixOptions(
            clip_seconds, needed_seconds, False, 100, False, 0.0
        )

    speed = clip_seconds / needed_seconds
    missing = needed_seconds - clip_seconds

    return ClipLengthFixOptions(
        clip_seconds=clip_seconds,
        needed_seconds=needed_seconds,
        slow_possible=speed >= MIN_SLOW_SPEED,
        slow_speed_percent=int(round(speed * 100)),
        hold_possible=missing <= MAX_HOLD_SECONDS,
        hold_seconds=round(missing, 1),
    )
