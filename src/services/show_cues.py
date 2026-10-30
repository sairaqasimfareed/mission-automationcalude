"""Scene visuals written inside the script: `The map is wrong. [SHOW: A hand over a sepia map.]`

The tag is taken OUT of the script text when the script is imported, so the voice, subtitles, word
counts, timing and scene planning only ever read the clean narration. It is kept as a ScriptShowCue
that remembers the narration it followed. Scenes do not exist yet at import; once they are planned
the cues are matched to them with the same matcher the pasted "narration | on screen" table uses
(`SceneVisualMatchingService`) and become the scenes' visuals - the operator's own words, which every
later step treats as an instruction.

A tag with no closing bracket runs to the end of its line. `[VISUAL 8s]` and lowercase emotion tags
such as `[stern]` are different things and are left alone.
"""

from __future__ import annotations

import re

from src.models.scene import Scene
from src.models.scene_visual import SceneVisualPlan, narration_key
from src.models.script_show_cue import ScriptShowCue
from src.services.delivery_cues import _TAG as _EMOTION_TAG
from src.services.scene_visual_matching_service import (
    RowStatus,
    SceneVisualMatchingService,
    VisualRow,
)

# "[SHOW: ...]" up to the first "]", or to the end of the line when there is none.
_SHOW_TAG = re.compile(
    r"\[\s*SHOW\s*:(?P<visual>[^\]\n]*)(?:\]|(?=\n)|$)", re.IGNORECASE
)
_SPEAKER_PREFIX = re.compile(
    r"^(?:(?i:VOICE)\s*\([^)]{1,60}\)|[A-Z][A-Z0-9 _.'\-]{0,30})\s*:\s*"
)

# Prefix of every warning this feature puts on the job (so a re-run replaces them).
WARNING_PREFIX = "Script visuals: "


def _narration_of(text: str) -> str:
    """A line of script as the narration a scene will hold: no emotion tags, no speaker name."""

    plain = " ".join(_EMOTION_TAG.sub("", text).split())

    return _SPEAKER_PREFIX.sub("", plain).strip()


def extract_show_cues(raw_text: str) -> tuple[str, list[ScriptShowCue]]:
    """`raw_text` without its `[SHOW: ...]` tags, and a cue for each tag that has a visual and
    follows some narration. A tag that follows nothing is dropped (nothing to match it to).
    """

    cues: list[ScriptShowCue] = []
    clean = ""
    position = 0
    last_cut = 0

    for match in _SHOW_TAG.finditer(raw_text):
        clean += raw_text[position : match.start()]
        position = match.end()
        line_start = clean.rfind("\n") + 1
        before = _narration_of(clean[max(line_start, last_cut) :])
        own_line = not clean[line_start:].strip()

        if not before:
            lines = [_narration_of(line) for line in clean.splitlines()]
            before = next((line for line in reversed(lines) if line), "")

        visual = " ".join(match.group("visual").split())

        if visual and before:
            cues.append(ScriptShowCue(narration=before, visual=visual))

        if own_line and raw_text[position : position + 1] == "\n":
            # a tag alone on its line leaves no empty line behind: a blank line splits segments
            position += 1
        else:
            clean = clean.rstrip(" \t")

        last_cut = len(clean)

    clean += raw_text[position:]

    return clean, cues


def plan_from_show_cues(
    cues: list[ScriptShowCue],
    scenes: list[Scene],
    existing: SceneVisualPlan | None = None,
) -> tuple[SceneVisualPlan | None, list[str]]:
    """The scene visuals the script's cues give these scenes, and the warnings to show the operator.

    A cue is matched to the scene holding its narration. A visual the operator edited by hand in
    the boxes stays, when its scene's narration is unchanged. Returns (None, []) without cues.
    """

    if not cues:
        return None, []

    rows = [
        VisualRow(index=number, narration=cue.narration, visual=cue.visual)
        for number, cue in enumerate(cues, start=1)
    ]
    result = SceneVisualMatchingService().match(rows, scenes)
    plan = result.to_plan()
    warnings: list[str] = []

    if existing is not None:
        by_number = {scene.scene_number: scene for scene in scenes}
        kept = {
            visual.scene_number: visual
            for visual in existing.visuals
            if visual.hand_edited
            and visual.scene_number in by_number
            and visual.narration_key
            == narration_key(by_number[visual.scene_number].narration)
        }
        plan = SceneVisualPlan(
            visuals=sorted(
                [
                    *kept.values(),
                    *(v for v in plan.visuals if v.scene_number not in kept),
                ],
                key=lambda visual: visual.scene_number,
            )
        )

    for item in result.unplaced:
        warnings.append(
            f'{WARNING_PREFIX}the [SHOW] after "{item.row.narration[:60]}" could not be '
            "matched to a scene, so it was not used."
        )

    for item in result.results:
        if item.status == RowStatus.SPANS or len(item.scene_numbers) > 1:
            numbers = ", ".join(str(number) for number in item.scene_numbers)
            warnings.append(
                f"{WARNING_PREFIX}scenes {numbers} share one [SHOW] visual - write one "
                "[SHOW: ...] after each sentence so they show different things."
            )

    for number in result.crowded_scenes:
        warnings.append(
            f"{WARNING_PREFIX}scene {number} joins three or more [SHOW] visuals - one clip "
            "cannot show that many beats."
        )

    return (plan if plan.visuals else None), warnings
