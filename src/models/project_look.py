from __future__ import annotations

import re

from pydantic import ValidationInfo, field_validator

from src.models.base import MissionBaseModel

_MAX_FIELD_LENGTH = 200
# The art style repeated inside every beat stays short: it is added to each of 2-3 beats.
_MAX_BEAT_STYLE_CHARACTERS = 90
# The descriptive fields hold a sentence or two of concrete detail.
_MAX_SETTING_FIELD_LENGTH = 300

_HEX_CODE = re.compile(r"\s*#(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{3})\b")


def _without_hex_codes(text: str) -> str:
    """`text` with colour codes like #0E1A2B removed. A video model cannot read a hex code
    as a colour - it is noise at best and drawn as text at worst - so only the colour
    name beside it is kept ("Navy #0E1A2B table" -> "Navy table")."""

    return " ".join(_HEX_CODE.sub("", text).split()).replace(" ,", ",")


_STYLE_FIELDS = ("art_style", "lighting", "color_palette", "camera_feel")
_SETTING_FIELDS = ("setting", "architecture", "climate", "sound")


class ProjectLook(MissionBaseModel):
    """
    The video-wide visual style, written once and repeated word for word in every
    scene's prompt.

    Live, 2026-10-06 (Lake Nyos): scene 1 came out overcast and muted and scene 2
    sunny and saturated, because each prompt carried only its own vague lighting
    phrase ("Soft, natural daylight" / "Natural daylight") and nothing anchored the
    look across scenes. These fields are the anchor. They are separate on purpose -
    lighting, colour and camera feel are the three things that drift independently -
    and any may be left empty.

    The project style sheet (2026-10-09) adds the world the video is set in: where and
    when (`setting`), what is built there (`architecture`), the weather and plants
    (`climate`) and what is heard (`sound`). Each is optional and only ever filled from
    what the script itself supports - a script that names no place or era leaves them
    empty, and empty adds nothing to any prompt.

    `art_style` (2026-11-17) is the drawing or rendering MEDIUM every clip must keep ("hand-inked anime
    illustration, heavy linework, flat shading, never photorealistic"). Live, on the Ivan project: the
    operator's style brief said "Anime courtroom, ink-heavy linework", every writer read it, but none had a
    place to put the medium, so no clip prompt named it - and while the camera and light words in the prompt
    were photographic, clips that moved away from their illustrated reference drifted to realistic renders.
    It comes first in the sentence below and is never dropped, for any genre.

    Deliberately not a per-scene setting: a scene that is genuinely at night keeps
    its own "Lighting:" line; this is the style the whole video is graded in.
    """

    art_style: str = ""
    lighting: str = ""
    color_palette: str = ""
    camera_feel: str = ""
    setting: str = ""
    architecture: str = ""
    climate: str = ""
    sound: str = ""

    @field_validator(*_STYLE_FIELDS, *_SETTING_FIELDS)
    @classmethod
    def clean_field(cls, value: str, info: ValidationInfo) -> str:
        cleaned = " ".join(value.split())

        if info.field_name == "color_palette":
            cleaned = _without_hex_codes(cleaned)

        limit = (
            _MAX_SETTING_FIELD_LENGTH
            if info.field_name in _SETTING_FIELDS
            else _MAX_FIELD_LENGTH
        )

        if len(cleaned) > limit:
            raise ValueError(f"A look field can be at most {limit} characters.")

        return cleaned.rstrip(".")

    @property
    def beat_style_phrase(self) -> str:
        """The art style in a few words, for the end of every shot-progression beat ("" when none is set).

        Live, 2026-11-17 (Richard 3, clips 7 and 8): naming the style once at the front of the prompt did
        not hold a clip to it - the video model weights the words nearest the action - but the same few
        words at the end of each beat did. The first clause of the art style is that phrase ("Hand-inked
        anime graphic-novel illustration"); the rest of the field ("never photorealistic", shading) stays
        in the one sentence at the front."""

        first = self.art_style.split(";")[0].split(",")[0].strip()

        if not first or first.lower().startswith("never"):
            return ""

        if len(first) > _MAX_BEAT_STYLE_CHARACTERS:
            first = first[:_MAX_BEAT_STYLE_CHARACTERS].rsplit(" ", 1)[0]

        return first

    @property
    def is_empty(self) -> bool:
        return not any(
            getattr(self, name) for name in (*_STYLE_FIELDS, *_SETTING_FIELDS)
        )

    def as_prompt_sentence(self, *, universal_only: bool = False) -> str:
        """The one sentence added to every prompt, or "" when nothing is set.

        `universal_only` leaves out what belongs to a place and time (setting, buildings,
        climate, lighting, sound) and keeps the colour palette and camera feel. It is used
        for a scene that has its own written paragraph: that paragraph already says which
        place, light and sound the scene has, while these fields describe EVERY setting of
        the video - and a video set in the past with a present-day museum frame has both,
        so a clip in ancient Egypt was generated inside a museum (live, 2026-10-10).
        """

        parts = [
            f"{label}: {value}"
            for label, value in (
                # The medium belongs to every clip of the video, so it is kept even when only the
                # universal fields are asked for.
                ("art style", self.art_style),
                ("setting", "" if universal_only else self.setting),
                (
                    "buildings and materials",
                    "" if universal_only else self.architecture,
                ),
                ("climate and plants", "" if universal_only else self.climate),
                ("lighting", "" if universal_only else self.lighting),
                ("colour palette", self.color_palette),
                ("camera feel", self.camera_feel),
                ("background sound", "" if universal_only else self.sound),
            )
            if value
        ]

        if not parts:
            return ""

        return "Visual style for the whole video - " + "; ".join(parts) + "."
