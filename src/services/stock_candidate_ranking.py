"""Ranking stock footage candidates for one scene (2026-12-09).

The stock providers return results in their own order and give every result the same score, so the app used to
take whatever came first: a clip of the wrong shape, one far too short, or the same clip another scene already
uses. This ranks the candidates a search found by how well each really fits THIS scene in THIS video, and
explains each score in plain words so an operator can see why a clip is first, or why it is weak.

What is judged (100 points; nothing here looks at the picture itself, only at what the provider reports):
- shape (30): the clip is the same orientation as the video;
- length (25): long enough to cover the scene without being so long that most of it is thrown away;
- sharpness (15): at least as large as the video;
- order (10): the provider's own relevance order, so a provider's best match is not thrown away;
- words (20): how many of the search words the clip's title or tags contain (most providers give no real title,
  so this only separates clips when the provider does).
A clip another scene of the same video already uses loses 40 points: repeated footage is the first thing viewers
notice in a long stock-based video. It is demoted, not hidden, because it may still be the only fit.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from src.models.asset_state import AssetCandidate, SceneAssetState
from src.models.scene import Scene
from src.models.specification_enums import AspectRatio
from src.models.video_job import VideoJob
from src.services.clip_length_fix import needed_clip_seconds

SHAPE_POINTS = 30.0
LENGTH_POINTS = 25.0
SHARPNESS_POINTS = 15.0
ORDER_POINTS = 10.0
WORDS_POINTS = 20.0
REPEAT_PENALTY = 40.0

# A clip longer than this many times the scene is mostly wasted, and the part kept may not be its best part.
LONG_CLIP_RATIO = 2.5

# Below this score a clip is called a weak match and listed for the operator to review.
WEAK_SCORE = 55.0

# A clip may be trimmed to this many times the scene before it is called "needs a big trim".
BIG_TRIM_RATIO = 4.0

_WORD = re.compile(r"[a-z0-9]+")


def _words(text: str) -> set[str]:
    return {word for word in _WORD.findall(text.lower()) if len(word) > 2}


@dataclass(frozen=True)
class RankingContext:
    """What the scene and the video need. Every field is optional: what is not known is not judged."""

    portrait: bool | None = None
    needed_seconds: float | None = None
    query: str = ""
    # (provider, asset id) -> the scene number that already uses it.
    used_elsewhere: dict[tuple[str, str], int] = field(default_factory=dict)
    video_short_side: int = 1080


@dataclass(frozen=True)
class RankedCandidate:
    candidate: AssetCandidate
    score: float
    notes: list[str]
    weak: bool


def _asset_key(candidate: AssetCandidate) -> tuple[str, str] | None:
    if not candidate.provider or not candidate.provider_asset_id:
        return None

    return (candidate.provider, candidate.provider_asset_id)


def _shape_points(
    candidate: AssetCandidate, context: RankingContext
) -> tuple[float, str]:
    if context.portrait is None:
        return SHAPE_POINTS / 2, ""

    if not candidate.width or not candidate.height:
        return SHAPE_POINTS / 2, "shape not reported"

    clip_portrait = candidate.height > candidate.width

    if clip_portrait == context.portrait:
        return SHAPE_POINTS, "right shape"

    return (
        0.0,
        "wrong shape ("
        + ("landscape" if not clip_portrait else "vertical")
        + " clip, will be cropped)",
    )


def _length_points(
    candidate: AssetCandidate, context: RankingContext
) -> tuple[float, str]:
    needed = context.needed_seconds
    seconds = candidate.duration_seconds

    if not needed or needed <= 0:
        return LENGTH_POINTS / 2, ""

    if seconds <= 0:
        return LENGTH_POINTS / 2, "length not reported"

    if seconds < needed:
        # Shorter than the scene: it cannot cover it, and the app never stretches a clip.
        share = seconds / needed

        return (
            LENGTH_POINTS * 0.4 * share,
            f"too short ({seconds:.0f}s, scene needs {needed:.0f}s)",
        )

    if seconds <= needed * LONG_CLIP_RATIO:
        return LENGTH_POINTS, f"length fits ({seconds:.0f}s for {needed:.0f}s)"

    if seconds <= needed * BIG_TRIM_RATIO:
        return (
            LENGTH_POINTS * 0.7,
            f"long ({seconds:.0f}s, will be trimmed to {needed:.0f}s)",
        )

    return (
        LENGTH_POINTS * 0.5,
        f"much longer than needed ({seconds:.0f}s for {needed:.0f}s) - check which part is used",
    )


def _sharpness_points(
    candidate: AssetCandidate, context: RankingContext
) -> tuple[float, str]:
    if not candidate.width or not candidate.height:
        return SHARPNESS_POINTS / 2, ""

    short_side = min(candidate.width, candidate.height)
    target = context.video_short_side

    if short_side >= target:
        return SHARPNESS_POINTS, ""

    if short_side >= target * 0.65:
        return (
            SHARPNESS_POINTS * 0.6,
            f"lower resolution ({candidate.width}x{candidate.height})",
        )

    return (
        SHARPNESS_POINTS * 0.2,
        f"low resolution ({candidate.width}x{candidate.height}), will look soft",
    )


def rank_candidates(
    candidates: list[AssetCandidate], context: RankingContext
) -> list[RankedCandidate]:
    """The candidates best first. The sort is stable, so equal scores keep the provider's own order."""

    query_words = _words(context.query)
    ranked: list[RankedCandidate] = []
    total = max(len(candidates), 1)

    for position, candidate in enumerate(candidates):
        notes: list[str] = []
        score = 0.0

        for points, note in (
            _shape_points(candidate, context),
            _length_points(candidate, context),
            _sharpness_points(candidate, context),
        ):
            score += points

            if note:
                notes.append(note)

        score += ORDER_POINTS * (1 - position / total)

        if query_words:
            title_words = _words(candidate.title)
            share = len(query_words & title_words) / len(query_words)
            score += WORDS_POINTS * share

        key = _asset_key(candidate)
        used_by = context.used_elsewhere.get(key) if key is not None else None

        if used_by is not None:
            score -= REPEAT_PENALTY
            notes.append(f"already used in scene {used_by}")

        score = max(0.0, min(100.0, score))
        needed = context.needed_seconds
        seconds = candidate.duration_seconds
        # A clip shorter than the scene cannot cover it (the app never stretches a clip), and one far longer
        # than the scene is mostly thrown away: both are always listed for review, whatever else they score.
        too_short = bool(needed and 0 < seconds < needed)
        too_long = bool(needed and seconds > needed * BIG_TRIM_RATIO)
        weak = score < WEAK_SCORE or used_by is not None or too_short or too_long
        ranked.append(RankedCandidate(candidate, round(score, 1), notes, weak))

    return sorted(ranked, key=lambda item: item.score, reverse=True)


def apply_ranking(
    candidates: list[AssetCandidate], context: RankingContext
) -> list[AssetCandidate]:
    """The candidates best first, each with its score set. This is what the workflow stores."""

    ordered: list[AssetCandidate] = []

    for item in rank_candidates(candidates, context):
        item.candidate.score = item.score
        item.candidate.ranking_notes = list(item.notes)
        item.candidate.weak_match = item.weak
        ordered.append(item.candidate)

    return ordered


def context_for_scene(
    job: VideoJob, scene: Scene, states: dict[int, SceneAssetState]
) -> RankingContext:
    """What this scene and this video need from a stock clip, and which clips other scenes already use."""

    used: dict[tuple[str, str], int] = {}

    for number, state in states.items():
        chosen = state.selected_candidate

        if number == scene.scene_number or chosen is None:
            continue

        key = _asset_key(chosen)

        if key is not None:
            used[key] = number

    return RankingContext(
        portrait=job.aspect_ratio == AspectRatio.PORTRAIT,
        needed_seconds=needed_clip_seconds(job, scene, estimate_ok=True),
        used_elsewhere=used,
    )
