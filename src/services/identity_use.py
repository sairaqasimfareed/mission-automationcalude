"""The "None" reference mode: a project that does not use characters and places (2026-11-17).

Live, Richard 3: the operator never gives pictures to characters and places - they upload a picture to each clip
by hand - yet the place "The courtroom" was marked on scenes in a monastery room, a night chamber and a stair
passage, and its long description opened those prompts ("Identity: An interior chamber with a raised black oak
bench ...") and pulled the clips toward it. Manual picture mode only stopped the PICTURES; the descriptions still
went into every prompt.

`ReferenceMode.NONE` turns the whole feature off for a project: no description of a character or place goes into
a prompt, no picture of one is attached, and the app takes no reference frame by itself; only the pictures the
operator uploads to a clip are sent. The bible is left exactly as it is (nothing is deleted, so switching back
restores everything). Every place that reads the bible to build a prompt or to choose a picture reads it through
`bible_in_use`.
"""

from __future__ import annotations

from src.models.reference_mode import ReferenceMode
from src.models.video_job import VideoJob
from src.models.visual_continuity import VisualContinuityBible


def bible_in_use(job: VideoJob) -> VisualContinuityBible | None:
    """The job's continuity bible as prompts and pictures should see it: whole in Automatic and Manual mode,
    otherwise (mode None) a copy with every character and place and every scene's list of them emptied. The
    place a scene is set in stays in its continuity state - that is a fact about the scene, not an identity.
    """

    bible = job.visual_continuity_bible

    if bible is None or job.reference_mode != ReferenceMode.NONE:
        return bible

    return bible.model_copy(
        update={
            "identities": [],
            "clip_entries": [
                entry.model_copy(
                    update={"entity_names": [], "on_screen_entity_names": []}
                )
                for entry in bible.clip_entries
            ],
        }
    )
