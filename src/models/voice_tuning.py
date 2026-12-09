from __future__ import annotations

from pydantic import Field

from src.models.base import MissionBaseModel
from src.models.voice_directives import VoiceDeliveryMode


class VoiceTuning(MissionBaseModel):
    """A project's own ElevenLabs voice settings (2026-12-09).

    Every voiceover is sent with settings that come from the project's genre (a documentary voice is steadier
    and slower than a top-10 voice; see the voice profiles). A value left empty (None) keeps the genre's own, so
    a project that sets nothing sounds exactly as it always did; a value that is set replaces the genre's for
    this project only. The project's Pace still scales the speed on top, as it does for the genre's own.

    ElevenLabs' ranges: speed 0.7 - 1.2; stability, similarity and style 0 - 1. `delivery_mode` chooses the
    model: continuity stitching = Eleven Multilingual v2 (steady, neighbouring lines are given as context), emotion
    tags = Eleven v3 (an emotion tag in front of each line)."""

    speed: float | None = Field(default=None, ge=0.7, le=1.2)
    stability: float | None = Field(default=None, ge=0.0, le=1.0)
    similarity_boost: float | None = Field(default=None, ge=0.0, le=1.0)
    style_strength: float | None = Field(default=None, ge=0.0, le=1.0)
    delivery_mode: VoiceDeliveryMode | None = None

    @property
    def is_genre_default(self) -> bool:
        """True when nothing is overridden (the genre's own settings are used)."""

        return (
            self.speed is None
            and self.stability is None
            and self.similarity_boost is None
            and self.style_strength is None
            and self.delivery_mode is None
        )
