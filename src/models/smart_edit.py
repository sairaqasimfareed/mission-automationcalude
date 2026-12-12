"""The per-scene editing picks "Smart editing" makes (2026-12-12)."""

from __future__ import annotations

from pydantic import Field

from src.models.base import MissionBaseModel


class SceneEditChoice(MissionBaseModel):
    """What one scene gets. None = keep the genre's own default for that slot."""

    scene_number: int = Field(ge=1)
    # The transition from this scene INTO the next one (ignored for the last scene).
    transition: str | None = None
    filter: str | None = None
    effect: str | None = None
    reason: str = ""


class SmartEditPlan(MissionBaseModel):
    """The picks for a whole video, made for one version of the scenes (see `scenes_hash`)."""

    choices: list[SceneEditChoice] = Field(default_factory=list)
    scenes_hash: str = ""
    genre_id: str = ""

    def choice_for(self, scene_number: int) -> SceneEditChoice | None:
        return next((c for c in self.choices if c.scene_number == scene_number), None)
