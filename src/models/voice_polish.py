from __future__ import annotations

from pydantic import Field, field_validator

from src.models.base import MissionBaseModel


class SpokenLinePolish(MissionBaseModel):
    """The spoken version of ONE scene's narration: the same words, with emotion tags and dashes/ellipses added.

    `spoken` may hold tags like `[curious]` (used only by a tag-aware voice model) and the punctuation that makes
    the voice pause or lower itself. `source_hash` records the narration it was made from; when the narration
    changes the entry is out of date and is ignored. `use` is the operator's tick in the review list.
    """

    scene_number: int = Field(ge=1)
    spoken: str = Field(min_length=1)
    source_hash: str = Field(min_length=1)
    use: bool = True
    edited: bool = False

    @field_validator("spoken")
    @classmethod
    def clean_spoken(cls, value: str) -> str:
        return " ".join(value.split())


class VoicePolishPlan(MissionBaseModel):
    """The spoken versions of a project's scenes (empty until the operator asks for them)."""

    entries: list[SpokenLinePolish] = Field(default_factory=list)

    def entry_for(self, scene_number: int) -> SpokenLinePolish | None:
        for entry in self.entries:
            if entry.scene_number == scene_number:
                return entry

        return None

    def upsert(self, entry: SpokenLinePolish) -> None:
        self.entries = [
            e for e in self.entries if e.scene_number != entry.scene_number
        ] + [entry]
        self.entries.sort(key=lambda e: e.scene_number)

    def remove(self, scene_number: int) -> None:
        self.entries = [e for e in self.entries if e.scene_number != scene_number]
