"""Applies a project's own voice settings on top of its genre's (see src/models/voice_tuning.py)."""

from __future__ import annotations

from src.models.resolved_voice_blueprint import ResolvedVoiceBlueprint
from src.models.voice_tuning import VoiceTuning


def apply_voice_tuning(blueprint: ResolvedVoiceBlueprint, tuning: VoiceTuning) -> None:
    """Replace the blueprint's speed, stability, similarity, style and model mode with the project's own
    where it set one; a value it left empty keeps the genre's. Changes the blueprint in place, before the
    project's Pace scales the speed."""

    if tuning.speed is not None:
        blueprint.speed = tuning.speed

    if tuning.stability is not None:
        blueprint.stability = tuning.stability

    if tuning.similarity_boost is not None:
        blueprint.similarity_boost = tuning.similarity_boost

    if tuning.style_strength is not None:
        blueprint.style_strength = tuning.style_strength

    if tuning.delivery_mode is not None:
        blueprint.voice_delivery_mode = tuning.delivery_mode
