from __future__ import annotations

from enum import Enum

from pydantic import Field, field_validator

from src.models.base import MissionBaseModel


class SuggestedSource(str, Enum):
    """Where a scene's clip could come from (2026-12-09).

    STOCK: generic real-world footage that exists in stock libraries. AI: needs a generated clip (a specific
    person, event or place, something impossible, a story-specific action, or a look stock cannot match).
    EITHER: generic enough for stock but would also be better as a generated clip if there is budget.
    """

    STOCK = "stock"
    AI = "ai"
    EITHER = "either"


class SceneSourceSuggestion(MissionBaseModel):
    """The planner's advice for ONE scene: which kind of clip it can use and what to search for.

    `source_hash` records what the advice was made from (the scene's narration, its visual, the project's
    art style and video shape); when any of them changes, the advice is out of date and is not shown as current.
    `stock_match_count` is the number of fitting stock clips the search found for the best query, or None when no
    real stock source was searched (nothing is claimed about availability in that case).
    """

    scene_number: int = Field(ge=1)
    source: SuggestedSource
    reason: str = Field(default="", max_length=400)
    queries: list[str] = Field(default_factory=list, max_length=4)
    best_query: str = Field(default="", max_length=120)
    stock_match_count: int | None = Field(default=None, ge=0)
    checked: bool = False
    style_mismatch: bool = False
    source_hash: str = Field(min_length=1)

    @field_validator("reason", "best_query")
    @classmethod
    def clean_text(cls, value: str) -> str:
        return " ".join(value.split())

    @field_validator("queries")
    @classmethod
    def clean_queries(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []

        for query in value:
            text = " ".join(query.split())[:120].strip(" .,;|")

            if text and text.lower() not in (item.lower() for item in cleaned):
                cleaned.append(text)

        return cleaned


class SceneSourcePlan(MissionBaseModel):
    """Every scene's suggestion, kept on the VideoJob so it survives a restart."""

    suggestions: list[SceneSourceSuggestion] = Field(default_factory=list)

    def suggestion_for(self, scene_number: int) -> SceneSourceSuggestion | None:
        for suggestion in self.suggestions:
            if suggestion.scene_number == scene_number:
                return suggestion

        return None

    def current_for(
        self, scene_number: int, source_hash: str
    ) -> SceneSourceSuggestion | None:
        """The scene's suggestion, or None when there is none or it was made from something that changed."""

        suggestion = self.suggestion_for(scene_number)

        if suggestion is None or suggestion.source_hash != source_hash:
            return None

        return suggestion

    def upsert(self, suggestions: list[SceneSourceSuggestion]) -> None:
        """Add the suggestions, replacing any earlier one for the same scene."""

        replaced = {suggestion.scene_number for suggestion in suggestions}
        self.suggestions = sorted(
            [s for s in self.suggestions if s.scene_number not in replaced]
            + list(suggestions),
            key=lambda s: s.scene_number,
        )
