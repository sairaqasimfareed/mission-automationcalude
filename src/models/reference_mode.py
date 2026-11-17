from __future__ import annotations

from enum import Enum


class ReferenceMode(str, Enum):
    """How a project gets its reference pictures (the images that keep a character or place looking the
    same from clip to clip).

    AUTO: the app takes the best frame from the clips it has generated and attaches it to later scenes.
    MANUAL: the app never takes one by itself. Only pictures the operator uploaded (in the References tab, or
    one chosen for a single scene) are attached, to the scenes each character or place is marked in.
    NONE: the project does not use characters and places at all (2026-11-17). No description of one goes into a
    prompt and no picture of one is attached; only the pictures the operator uploads to each clip are sent.
    Nothing is deleted, so switching back restores them (see src/services/identity_use.py).
    CHARACTERS_ONLY: like None for places - no place's description or picture is used - but characters are kept:
    their descriptions go into the prompts of the scenes they are marked in, and the pictures the operator
    uploaded for them are attached (the app takes no reference frame by itself, as in Manual).
    """

    AUTO = "auto"
    MANUAL = "manual"
    CHARACTERS_ONLY = "characters_only"
    NONE = "none"
