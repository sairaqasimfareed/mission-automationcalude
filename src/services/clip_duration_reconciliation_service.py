from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path

from src.models.clip_length_fix import ClipLengthFix
from src.models.media_strategy import SceneSourceType
from src.models.scene import Scene
from src.models.video_clip import VideoClip
from src.services.asset_provenance_service import AssetProvenanceService
from src.services.clip_length_fix import SHORT_TOLERANCE_SECONDS, fix_options
from src.services.frame_extraction_service import FrameExtractionService
from src.services.scene_hold import CROSSFADE_ALLOWANCE_SECONDS
from src.shared.logger import logger

# Real-world finding, 2026-09-30: nothing in the render pipeline ever
# reconciled a stock/manual clip's real duration against its scene's
# real, measured narration length (Scene.real_narration_duration_seconds,
# populated by VoicePipelineStage before AssetPipelineStage ever runs -
# see that stage's own real-world-finding comment). AI-generated clips
# don't have this gap: Google Flow requests a clip duration already
# rounded up to cover the real narration
# (google_flow.locators.clamp_to_verified_duration), and Muse has its
# own post-download safety-net trim
# (MuseSceneVideoGenerationService._apply_safety_net_trim) for its
# fixed ~10s clips. Stock footage and manual uploads have neither - a
# clip's duration is whatever the acquired file happens to be. This is
# that reconciliation, built the same way Muse's own safety net was:
# trim a clip that runs long (a real, local ffmpeg pass, same
# FrameExtractionService.trim_to_duration() Muse already uses); a clip
# that runs short is not silently extended - hold-last-frame is a real
# editorial decision, not a purely technical one, so this surfaces a
# clear, actionable warning or error instead, scaled to how severe the
# shortfall is.
_TOLERANCE_SECONDS = SHORT_TOLERANCE_SECONDS

# The next scene's picture - and so its voice - starts this long BEFORE this clip ends (the crossfade
# between two scenes overlaps them; 0.7 s in the genres' own transitions). A voice therefore has to
# finish this much before the clip does, or it runs into the next voice (seen live, 2026-10-20: a clip
# only 0.6 s longer than its voice still overlapped the next one).
_TRANSITION_ALLOWANCE_SECONDS = CROSSFADE_ALLOWANCE_SECONDS

# An AI clip is cut to its voice plus the crossfade (and the hold, when one is chosen) to the hundredth
# of a second: the clip is made after the voice, so there is no reason for the picture to outlast it.
# Anything within this much of that length is left alone (a re-encode is not worth a tenth of a second).
_AI_TRIM_TOLERANCE_SECONDS = 0.15

# A visual-only scene's clip may run this much past its planned length before it is cut back.
_SILENT_SCENE_SLACK_SECONDS = 2.0

# Matches DurationMismatchPolicyService's own default severe_ratio -
# same judgment call (a shortfall exceeding half the scene's real
# narration length is severe enough to block rather than warn), reused
# here rather than re-derived, though this service compares against
# real narration duration rather than that service's planned estimate,
# so the two are not interchangeable.
_SEVERE_SHORTFALL_RATIO = 0.5

# AI-generated clips already have their own reconciliation (see the
# module docstring above) - reconciling them a second time here would
# be redundant at best and could conflict with Muse's own already-
# completed safety-net trim at worst.
_RECONCILABLE_SOURCE_TYPES = frozenset(
    {
        SceneSourceType.MANUAL_UPLOAD,
        SceneSourceType.STOCK_FOOTAGE,
        SceneSourceType.LOCAL_LIBRARY,
        SceneSourceType.IMAGE_TO_VIDEO,
    }
)


_CLIP_LENGTH_WARNING = re.compile(r"^Scene \d+: the (voice|clip|selected clip) \(")


def is_clip_length_warning(text: str) -> bool:
    """Whether `text` is one of this service's per-render notes about a clip's length."""

    return bool(_CLIP_LENGTH_WARNING.match(text))


@dataclass(frozen=True, slots=True)
class ClipDurationReconciliationResult:
    """
    Outcome of reconciling one job's clips against their scenes' real
    narration durations.

    clips is always the full, ordered input list (trimmed clips
    replaced in place, everything else passed through unchanged) - a
    caller can always safely assign it straight back onto
    VideoJob.video_clips. warnings are non-blocking (a mild shortfall);
    errors are severe shortfalls a caller should treat as a stage
    failure, matching this codebase's existing StageResult convention.
    """

    clips: list[VideoClip]
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


class ClipDurationReconciliationService:
    """
    Reconciles stock/manual clip durations against real narration.

    Deliberately separate from DurationMismatchPolicyService, which
    compares a scene's word-count PLAN (estimated_duration_seconds)
    against a clip's real duration for Quality Center's own advisory
    display - a genuinely different, still-valid question. This
    service compares the scene's REAL, measured narration duration
    against the clip's real duration, and - unlike that service -
    actually executes a fix rather than only recommending one.
    """

    def __init__(
        self,
        *,
        frame_extraction_service: FrameExtractionService | None = None,
        provenance_service: AssetProvenanceService | None = None,
        tolerance_seconds: float = _TOLERANCE_SECONDS,
        severe_shortfall_ratio: float = _SEVERE_SHORTFALL_RATIO,
    ) -> None:
        if tolerance_seconds < 0:
            raise ValueError("Tolerance cannot be negative.")

        if not 0 < severe_shortfall_ratio <= 1:
            raise ValueError("Severe shortfall ratio must be between 0 and 1.")

        self._frame_extraction_service = (
            frame_extraction_service or FrameExtractionService()
        )
        self._provenance_service = provenance_service or AssetProvenanceService()
        self._tolerance_seconds = tolerance_seconds
        self._severe_shortfall_ratio = severe_shortfall_ratio

    def reconcile(
        self,
        *,
        scenes: list[Scene],
        clips: list[VideoClip],
        hold_seconds: float = 0.0,
        fixes: dict[int, ClipLengthFix] | None = None,
    ) -> ClipDurationReconciliationResult:
        """Trim over-long stock/manual clips; flag ones that run short, or fit them with the fix the
        operator chose (slow down / hold the last frame)."""

        scenes_by_number = {scene.scene_number: scene for scene in scenes}

        updated_clips: list[VideoClip] = []
        warnings: list[str] = []
        errors: list[str] = []

        clips_per_scene: dict[int, int] = {}
        judged_multi_part_scenes: set[int] = set()

        for clip in clips:
            clips_per_scene[clip.scene_number] = (
                clips_per_scene.get(clip.scene_number, 0) + 1
            )

        for clip in clips:
            if clip.source_type == SceneSourceType.AI_GENERATE:
                updated_clips.append(
                    self._hold_short_ai_clip(
                        clip=clip,
                        scene=scenes_by_number.get(clip.scene_number),
                        single_clip=clips_per_scene[clip.scene_number] == 1,
                        warnings=warnings,
                        hold_seconds=hold_seconds,
                    )
                )
                continue

            if clip.source_type not in _RECONCILABLE_SOURCE_TYPES:
                updated_clips.append(clip)
                continue

            scene = scenes_by_number.get(clip.scene_number)

            # A visual-only scene has no narration to measure: its fixed length is the target.
            target = (
                float(scene.estimated_duration_seconds)
                if scene is not None and scene.silent
                else (scene.real_narration_duration_seconds if scene else None)
            )

            if scene is None or target is None:
                updated_clips.append(clip)
                continue

            narration_seconds = target
            clip_seconds = float(clip.duration_seconds)

            if clips_per_scene[clip.scene_number] > 1:
                # A scene made of several clips (parts) is sized together: each part is only a piece
                # of the narration, so judge the parts' total once, and never trim a single part.
                updated_clips.append(clip)

                if clip.scene_number not in judged_multi_part_scenes:
                    judged_multi_part_scenes.add(clip.scene_number)
                    self._judge_parts_total(
                        scene_number=clip.scene_number,
                        total_seconds=sum(
                            float(other.duration_seconds)
                            for other in clips
                            if other.scene_number == clip.scene_number
                        ),
                        narration_seconds=narration_seconds,
                        warnings=warnings,
                        errors=errors,
                    )

                continue

            difference = clip_seconds - narration_seconds

            if difference > self._tolerance_seconds:
                if (
                    clip.source_type == SceneSourceType.MANUAL_UPLOAD
                    and not scene.silent
                ):
                    # The operator chose this file and its length (a visual-only scene's fixed length still applies); the voice follows the picture
                    # (it starts where the scene starts), so a longer clip is only a silent tail.
                    updated_clips.append(clip)
                    continue

                # Leave room for the crossfade into the next scene: its picture - and voice - starts
                # that long BEFORE this clip ends, so a clip cut to exactly the narration made the two
                # voices overlap (live, 2026-10-25, Radium scene 1: an 8 s upload cut to 6 s).
                limit = (
                    narration_seconds
                    if scene.silent
                    else math.ceil(
                        narration_seconds
                        + _TRANSITION_ALLOWANCE_SECONDS
                        + max(0.0, hold_seconds)
                    )
                )

                if clip_seconds <= limit + self._tolerance_seconds:
                    updated_clips.append(clip)
                else:
                    updated_clips.append(
                        self._trim(clip=clip, target_seconds=float(limit))
                    )

                continue

            if difference < -self._tolerance_seconds:
                shortfall = -difference
                chosen_fix = (fixes or {}).get(clip.scene_number)

                if chosen_fix is not None and not scene.silent:
                    fitted = self._apply_length_fix(
                        clip=clip,
                        narration_seconds=narration_seconds,
                        hold_seconds=hold_seconds,
                        fix=chosen_fix,
                        warnings=warnings,
                    )

                    if fitted is not None:
                        updated_clips.append(fitted)
                        continue

                message = (
                    f"Scene {clip.scene_number}: the selected clip "
                    f"({clip_seconds:.1f}s) is {shortfall:.1f}s shorter "
                    f"than its real narration ({narration_seconds:.1f}s)"
                )

                if shortfall > narration_seconds * self._severe_shortfall_ratio:
                    errors.append(
                        message + " - choose a longer clip or shorten "
                        "the narration before rendering."
                    )
                else:
                    warnings.append(
                        message + " - narration may run past this "
                        "scene's video into the next scene."
                    )

                updated_clips.append(clip)
                continue

            updated_clips.append(clip)

        return ClipDurationReconciliationResult(
            clips=updated_clips,
            warnings=warnings,
            errors=errors,
        )

    def _judge_parts_total(
        self,
        *,
        scene_number: int,
        total_seconds: float,
        narration_seconds: float,
        warnings: list[str],
        errors: list[str],
    ) -> None:
        shortfall = narration_seconds - total_seconds

        if shortfall <= self._tolerance_seconds:
            return

        message = (
            f"Scene {scene_number}: its clips together ({total_seconds:.1f}s) are "
            f"{shortfall:.1f}s shorter than its real narration ({narration_seconds:.1f}s)"
        )

        if shortfall > narration_seconds * self._severe_shortfall_ratio:
            errors.append(
                message + " - add or choose longer clips or shorten the narration "
                "before rendering."
            )
        else:
            warnings.append(
                message + " - narration may run past this scene's video into the "
                "next scene."
            )

    def _trim_long_ai_clip(
        self,
        *,
        clip: VideoClip,
        limit_seconds: float,
        warnings: list[str],
        reason: str,
    ) -> VideoClip:
        """Muse makes a 10 s clip whatever length the prompt states, and its own trim can fail. A clip
        longer than its scene needs (its voice + the pause + the crossfade, or a visual-only scene's
        planned length + 2 s) is cut down to that - never below it. Best effort: a failure keeps the clip.
        """

        if float(clip.duration_seconds) <= limit_seconds + _AI_TRIM_TOLERANCE_SECONDS:
            return clip

        trimmed = self._trim(clip=clip, target_seconds=limit_seconds)

        # Cutting a clip down to its voice is the normal case now; only a big cut is worth a note.
        if trimmed is not clip and float(clip.duration_seconds) - limit_seconds > 2.0:
            warnings.append(
                f"Scene {clip.scene_number}: the clip ({float(clip.duration_seconds):.0f}s) was longer "
                f"than {reason}, so it was cut to {limit_seconds:.1f}s."
            )

        return trimmed

    def _hold_short_ai_clip(
        self,
        *,
        clip: VideoClip,
        scene: Scene | None,
        single_clip: bool,
        warnings: list[str],
        hold_seconds: float = 0.0,
    ) -> VideoClip:
        """
        An AI clip is sized to the narration when it is generated, but the voice can be made
        again afterwards (another voice, edited text) and come out longer. The voice then runs
        past the end of its picture - into the next scene's voice (two voices at once) and out
        of step with every picture after it. Hold the clip's last frame for the missing seconds
        so the scene is as long as its voice. Best effort, like _trim: a failure keeps the clip.
        A scene made of several clips is left alone (its parts are sized together).
        """

        if scene is None or not single_clip or clip.local_file is None:
            return clip

        if scene.silent:
            return self._trim_long_ai_clip(
                clip=clip,
                limit_seconds=float(scene.estimated_duration_seconds)
                + _SILENT_SCENE_SLACK_SECONDS,
                warnings=warnings,
                reason="a visual-only scene's planned length",
            )

        narration = scene.real_narration_duration_seconds

        if narration is None:
            return clip

        limit = round(
            narration + _TRANSITION_ALLOWANCE_SECONDS + max(0.0, hold_seconds), 2
        )

        if float(clip.duration_seconds) > limit + _AI_TRIM_TOLERANCE_SECONDS:
            return self._trim_long_ai_clip(
                clip=clip,
                limit_seconds=limit,
                warnings=warnings,
                reason="its voice, the pause and the crossfade",
            )

        needed = narration + _TRANSITION_ALLOWANCE_SECONDS + hold_seconds
        shortfall = needed - float(clip.duration_seconds)

        if shortfall <= self._tolerance_seconds:
            return clip

        source = Path(clip.local_file)
        target_seconds = round(needed, 2)
        held_path = source.with_name(f"{source.stem}_held{source.suffix}")

        try:
            self._frame_extraction_service.hold_to_duration(
                video_path=str(source),
                target_duration_seconds=float(target_seconds),
                output_path=str(held_path),
            )
        except Exception as error:
            logger.warning(
                "Holding the last frame failed for scene %s (clip %.1fs, narration %.1fs): "
                "%s - keeping the clip as it is.",
                clip.scene_number,
                float(clip.duration_seconds),
                narration,
                type(error).__name__,
            )
            warnings.append(
                f"Scene {clip.scene_number}: the clip ({float(clip.duration_seconds):.1f}s) is shorter "
                f"than its voice ({narration:.1f}s) plus the pause and the crossfade and could not be "
                "extended - the voice may run into the next scene."
            )

            return clip

        warnings.append(
            f"Scene {clip.scene_number}: the clip ({float(clip.duration_seconds):.1f}s) is shorter than "
            f"its voice ({narration:.1f}s) plus the pause and the crossfade, so its last picture is "
            f"held for {shortfall:.1f}s. Generate this clip again to fill the time with new motion."
        )

        return clip.model_copy(
            update={
                "local_file": str(held_path),
                "duration_seconds": target_seconds,
                "checksum": self._provenance_service.compute_checksum(str(held_path)),
            }
        )

    def _apply_length_fix(
        self,
        *,
        clip: VideoClip,
        narration_seconds: float,
        hold_seconds: float,
        fix: ClipLengthFix,
        warnings: list[str],
    ) -> VideoClip | None:
        """Make the operator's chosen fix on a COPY of a too-short clip. None when it cannot be applied (the
        clip no longer fits the fix's limit, or ffmpeg failed): the normal short-clip warning/error then stands.
        """

        if clip.local_file is None:
            return None

        clip_seconds = float(clip.duration_seconds)
        needed = round(
            narration_seconds + _TRANSITION_ALLOWANCE_SECONDS + max(0.0, hold_seconds),
            2,
        )
        options = fix_options(clip_seconds, needed)
        source = Path(clip.local_file)

        try:
            if fix == ClipLengthFix.SLOW and options.slow_possible:
                output = source.with_name(f"{source.stem}_slowed{source.suffix}")
                self._frame_extraction_service.slow_to_duration(
                    video_path=str(source),
                    source_duration_seconds=clip_seconds,
                    target_duration_seconds=needed,
                    output_path=str(output),
                )
                done = f"slowed to {options.slow_speed_percent}% speed"
            elif fix == ClipLengthFix.HOLD and options.hold_possible:
                output = source.with_name(f"{source.stem}_held{source.suffix}")
                self._frame_extraction_service.hold_to_duration(
                    video_path=str(source),
                    target_duration_seconds=needed,
                    output_path=str(output),
                )
                done = f"its last frame held for {options.hold_seconds:.1f}s"
            else:
                warnings.append(
                    f"Scene {clip.scene_number}: the fix you chose no longer fits this clip "
                    f"({clip_seconds:.1f}s for {needed:.1f}s) - choose another fix or a longer clip."
                )

                return None
        except (
            Exception
        ) as error:  # noqa: BLE001 - a failed fix falls back to the normal warning
            logger.warning(
                "Clip length fix %s failed for scene %s: %s",
                fix.value,
                clip.scene_number,
                type(error).__name__,
            )
            warnings.append(
                f"Scene {clip.scene_number}: the chosen fix could not be applied "
                f"({type(error).__name__}) - the clip stays as it is."
            )

            return None

        warnings.append(
            f"Scene {clip.scene_number}: this clip was fitted to its voice - {done}."
        )

        return clip.model_copy(
            update={
                "local_file": str(output),
                "duration_seconds": needed,
                "checksum": self._provenance_service.compute_checksum(str(output)),
            }
        )

    def _trim(self, *, clip: VideoClip, target_seconds: float) -> VideoClip:
        """
        Best-effort trim: a failure is logged and the untrimmed clip is
        kept rather than failing the whole render, matching
        MuseSceneVideoGenerationService._apply_safety_net_trim's own
        resilience pattern.
        """

        if clip.local_file is None:
            return clip

        source = Path(clip.local_file)
        trimmed_path = source.with_name(f"{source.stem}_trimmed{source.suffix}")

        try:
            self._frame_extraction_service.trim_to_duration(
                video_path=str(source),
                target_duration_seconds=target_seconds,
                output_path=str(trimmed_path),
            )
        except Exception as error:
            logger.warning(
                "Duration reconciliation trim failed for scene %s "
                "(clip %.1fs, target %.1fs): %s - keeping the "
                "untrimmed clip.",
                clip.scene_number,
                float(clip.duration_seconds),
                target_seconds,
                type(error).__name__,
            )

            return clip

        checksum = self._provenance_service.compute_checksum(str(trimmed_path))

        return clip.model_copy(
            update={
                "local_file": str(trimmed_path),
                "duration_seconds": max(1.0, round(target_seconds, 2)),
                "checksum": checksum,
            }
        )
