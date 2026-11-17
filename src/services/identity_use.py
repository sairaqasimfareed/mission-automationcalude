"""The "None" and "Characters only" reference modes: a project that does not use characters and places, or
only its characters (2026-11-17).

Live, Richard 3: the operator never gives pictures to characters and places - they upload a picture to each clip
by hand - yet the place "The courtroom" was marked on scenes in a monastery room, a night chamber and a stair
passage, and its long description opened those prompts ("Identity: An interior chamber with a raised black oak
bench ...") and pulled the clips toward it. Manual picture mode only stopped the PICTURES; the descriptions still
went into every prompt.

`ReferenceMode.NONE` turns the whole feature off for a project: no description of a character or place goes into
a prompt, no picture of one is attached, and the app takes no reference frame by itself; only the pictures the
operator uploads to a clip are sent. `ReferenceMode.CHARACTERS_ONLY` does the same for places only: characters
keep their descriptions and operator pictures. The bible is left exactly as it is (nothing is deleted, so
switching back restores everything). Every place that reads the bible to build a prompt or to choose a picture
reads it through `bible_in_use`.
"""

from __future__ import annotations

from src.models.reference_mode import ReferenceMode
from src.models.video_job import VideoJob
from src.models.visual_continuity import CanonicalEntityType, VisualContinuityBible


def identity_scope(mode: ReferenceMode) -> str:
    """Which identities a mode lets into prompts and pictures: "all" (Automatic, Manual), "characters"
    (Characters only) or "none"."""

    if mode == ReferenceMode.NONE:
        return "none"

    return "characters" if mode == ReferenceMode.CHARACTERS_ONLY else "all"


def bible_in_use(job: VideoJob) -> VisualContinuityBible | None:
    """The job's continuity bible as prompts and pictures should see it: whole in Automatic and Manual mode;
    in Characters only mode a copy with the places (and every scene's mention of them) removed; in mode None a
    copy with every character and place removed. The place a scene is set in stays in its continuity state -
    that is a fact about the scene, not an identity."""

    bible = job.visual_continuity_bible
    scope = identity_scope(job.reference_mode)

    if bible is None or scope == "all":
        return bible

    kept = (
        [
            identity
            for identity in bible.identities
            if identity.entity_type == CanonicalEntityType.PERSON
        ]
        if scope == "characters"
        else []
    )
    kept_names = {identity.name for identity in kept}

    return bible.model_copy(
        update={
            "identities": kept,
            "clip_entries": [
                entry.model_copy(
                    update={
                        "entity_names": [
                            name for name in entry.entity_names if name in kept_names
                        ],
                        "on_screen_entity_names": [
                            name
                            for name in entry.on_screen_entity_names
                            if name in kept_names
                        ],
                    }
                )
                for entry in bible.clip_entries
            ],
        }
    )
