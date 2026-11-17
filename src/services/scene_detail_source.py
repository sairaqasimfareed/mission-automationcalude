"""What a scene's detail text is written from, as one short fingerprint.

The detail text describes a particular scene: its narration, its shot and its setting. If any of
those change, the text no longer fits and must not be sent. The look of the whole video is
deliberately NOT part of the fingerprint - it is added to every prompt on its own, and editing a
lighting word must not throw away every scene's description.
"""

from __future__ import annotations

import hashlib
import json

from src.models.scene import Scene
from src.models.shot_planning import ShotSpecification
from src.models.visual_continuity import ClipContinuityEntry

# Bumped when the way the text is written changes, so old text is rewritten.
# 2: each paragraph states the one place and era its scene is in (a story with a present-day
# frame had a museum cue in an Egyptian scene).
# 3: action first - who or what is in the shot and what they do, beat by beat; light, camera and
# sound only as a short closing (the clips showed props and atmosphere, not the narration's action).
# 4: the shot plan's action and the bible's location are no longer sent (they were invented
# upstream); the neighbouring beats are, and the writer may name only what the script or brief names.
# 6: one small prop from the scene visual is allowed.
# 5: a room is never dated, and writing on a map or sheet is described as unreadable lettering.
# 7: each beat of the shot gets its own text (setting, one text per beat, closing) instead of one paragraph.
DETAIL_WRITING_REVISION = 7


def scene_detail_source_hash(
    *,
    scene: Scene,
    shot: ShotSpecification | None,
    continuity: ClipContinuityEntry | None,
) -> str:
    parts: dict[str, object] = {
        "narration": " ".join(scene.narration.split()),
        "writing": DETAIL_WRITING_REVISION,
    }

    if shot is not None:
        parts["shot"] = [
            shot.shot_size.value,
            shot.shot_angle.value,
            shot.movement.value,
            shot.lens,
            shot.composition,
            shot.action,
            shot.lighting,
        ]
        # The detail has one text per planned beat, so a different number of beats makes it stale.
        parts["beat_count"] = len(shot.temporal_action_beats)

    if continuity is not None:
        outgoing = continuity.outgoing_state
        parts["setting"] = [
            outgoing.location,
            outgoing.lighting,
            outgoing.wardrobe,
            outgoing.condition,
            outgoing.time_of_day,
            outgoing.weather,
        ]
        parts["on_screen"] = sorted(continuity.on_screen_entity_names)

    encoded = json.dumps(parts, sort_keys=True, ensure_ascii=True).encode("utf-8")

    return hashlib.sha256(encoded).hexdigest()[:16]
