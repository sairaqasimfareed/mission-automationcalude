from __future__ import annotations

from pydantic import Field, field_validator

from src.models.base import MissionBaseModel

MAX_SCENE_DETAIL_CHARACTERS = 1200
MAX_DETAIL_SETTING_CHARACTERS = 400
MAX_DETAIL_BEAT_CHARACTERS = 300
MAX_DETAIL_CLOSING_CHARACTERS = 300


class SceneDetail(MissionBaseModel):
    """
    The scene-specific part of one clip's prompt, written in concrete visual words
    (2026-10-09): where things stand in the frame, the direction and quality of the
    light, textures and objects, how the camera moves through the shot, the mood and
    the sound of the place.

    The compiler assembles everything that repeats from the project (style sheet, place
    and character descriptions) and the shot plan; this is the one part only a writer
    can supply per scene. `source_hash` records what it was written from (see
    `scene_detail_source_hash`): when the narration, shot or setting changes, the text
    is stale and the compiler stops using it rather than send a description of a scene
    that no longer exists.
    """

    scene_number: int = Field(ge=1)
    text: str = Field(min_length=1, max_length=MAX_SCENE_DETAIL_CHARACTERS)
    source_hash: str = Field(min_length=1)

    # The same description split the way the prompt is built (2026-11-17): what is true of the whole clip
    # (`setting`: place, era, who or what is in the frame), what happens in each beat of the shot plan, in
    # order (`beats`, one text per planned beat), and the closing light/camera/sound (`closing`). The compiler
    # puts each beat's own text inside that beat of "Shot progression" instead of one paragraph after it.
    # `text` is always the whole description in one piece (display, and a detail saved before these existed
    # has only that, which is then used as it always was).
    setting: str = Field(default="", max_length=MAX_DETAIL_SETTING_CHARACTERS)
    beats: list[str] = Field(default_factory=list)
    closing: str = Field(default="", max_length=MAX_DETAIL_CLOSING_CHARACTERS)

    @property
    def is_structured(self) -> bool:
        """True when the description came in the split form (a setting and at least one beat)."""

        return bool(self.setting) and bool(self.beats)

    @field_validator("setting", "closing")
    @classmethod
    def clean_part(cls, value: str) -> str:
        return " ".join(value.split()).rstrip(".")

    @field_validator("beats")
    @classmethod
    def clean_beats(cls, value: list[str]) -> list[str]:
        cleaned = [
            " ".join(beat.replace(";", ",").split()).rstrip(".") for beat in value
        ]

        if any(not beat for beat in cleaned):
            raise ValueError("A beat's text cannot be empty.")

        if any(len(beat) > MAX_DETAIL_BEAT_CHARACTERS for beat in cleaned):
            raise ValueError(
                f"A beat's text can be at most {MAX_DETAIL_BEAT_CHARACTERS} characters."
            )

        return cleaned

    @field_validator("text")
    @classmethod
    def clean_text(cls, value: str) -> str:
        return " ".join(value.split()).rstrip(".")


class SceneDetailPlan(MissionBaseModel):
    """Every scene's detail text, kept on the VideoJob so it survives a restart."""

    details: list[SceneDetail] = Field(default_factory=list)

    def detail_for(self, scene_number: int) -> SceneDetail | None:
        for detail in self.details:
            if detail.scene_number == scene_number:
                return detail

        return None

    def current_text_for(self, scene_number: int, source_hash: str) -> str:
        """The scene's detail text, or "" when there is none or it was written from
        something that has since changed."""

        detail = self.current_for(scene_number, source_hash)

        return detail.text if detail is not None else ""

    def current_for(self, scene_number: int, source_hash: str) -> SceneDetail | None:
        """The scene's detail, or None when there is none or it was written from something that has
        since changed."""

        detail = self.detail_for(scene_number)

        if detail is None or detail.source_hash != source_hash:
            return None

        return detail
