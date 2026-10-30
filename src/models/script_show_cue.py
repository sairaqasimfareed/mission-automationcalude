from __future__ import annotations

from src.models.base import MissionBaseModel


class ScriptShowCue(MissionBaseModel):
    """One `[SHOW: ...]` written into the operator's script after a line of narration: what that
    line should show on screen. The script itself is stored WITHOUT the tag; the cue remembers the
    narration it followed (`narration`) so it can be matched to a scene once scenes are planned,
    which is when it becomes that scene's visual (see src/services/show_cues.py)."""

    narration: str
    visual: str
