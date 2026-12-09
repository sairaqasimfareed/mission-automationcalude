"""A project's own ElevenLabs voice settings (2026-12-09): speed, stability, similarity, style and model mode, each
left on "Genre default" unless the project sets it. A project that sets nothing sounds exactly as it did.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from src.models.video_job import VideoJob
from src.models.voice_directives import VoiceDeliveryMode
from src.models.voice_tuning import VoiceTuning
from src.services.elevenlabs_voice_translation_service import (
    ElevenLabsVoiceTranslationService,
)
from src.services.voice_tuning_service import apply_voice_tuning
from tests.test_delivery_cues import _blueprint

# ----------------------------------------------------------------------------------------- the model


def test_nothing_is_overridden_by_default() -> None:
    tuning = VoiceTuning()

    assert tuning.is_genre_default is True
    assert VideoJob(
        project_name="P", channel_name="C", niche="n", topic="t"
    ).voice_tuning.is_genre_default


@pytest.mark.parametrize(
    "bad",
    [
        {"speed": 0.69},
        {"speed": 1.21},
        {"stability": -0.01},
        {"stability": 1.01},
        {"similarity_boost": 1.5},
        {"style_strength": -1},
    ],
)
def test_a_value_outside_elevenlabs_range_is_refused(bad: dict[str, float]) -> None:
    with pytest.raises(ValidationError):
        VoiceTuning(**bad)


def test_the_edges_of_the_ranges_are_allowed_and_zero_is_a_real_value() -> None:
    tuning = VoiceTuning(
        speed=0.7, stability=0.0, similarity_boost=1.0, style_strength=0.0
    )

    assert tuning.is_genre_default is False
    assert tuning.stability == 0.0 and tuning.style_strength == 0.0


def test_a_project_saved_before_voice_tuning_existed_loads_unchanged() -> None:
    job = VideoJob.model_validate(
        {"project_name": "P", "channel_name": "C", "niche": "n", "topic": "t"}
    )

    assert job.voice_tuning.is_genre_default is True


# --------------------------------------------------------------------------------------- applying it


def test_only_the_values_the_project_set_replace_the_genres() -> None:
    blueprint = _blueprint(
        speed=1.0,
        stability=0.75,
        similarity_boost=0.8,
        style_strength=0.3,
        voice_delivery_mode=VoiceDeliveryMode.CONTINUITY_STITCHING,
    )

    apply_voice_tuning(blueprint, VoiceTuning(stability=0.5, style_strength=0.12))

    assert (blueprint.stability, blueprint.style_strength) == (0.5, 0.12)
    assert (blueprint.speed, blueprint.similarity_boost) == (1.0, 0.8)  # genre's own
    assert blueprint.voice_delivery_mode == VoiceDeliveryMode.CONTINUITY_STITCHING


def test_a_default_tuning_changes_nothing() -> None:
    blueprint = _blueprint(speed=1.05, stability=0.6)
    before = blueprint.model_dump()

    apply_voice_tuning(blueprint, VoiceTuning())

    assert blueprint.model_dump() == before


def test_the_model_mode_can_be_switched_either_way() -> None:
    blueprint = _blueprint(voice_delivery_mode=VoiceDeliveryMode.EMOTION_TAGS)

    apply_voice_tuning(
        blueprint, VoiceTuning(delivery_mode=VoiceDeliveryMode.CONTINUITY_STITCHING)
    )

    assert blueprint.voice_delivery_mode == VoiceDeliveryMode.CONTINUITY_STITCHING


# --------------------------------------------- what ElevenLabs is then asked for (the real translation)


def test_the_overrides_reach_the_elevenlabs_request_and_the_model_follows_the_mode() -> (
    None
):
    service = ElevenLabsVoiceTranslationService()
    blueprint = _blueprint(
        speed=0.97,
        stability=0.65,
        similarity_boost=0.8,
        style_strength=0.35,
        voice_delivery_mode=VoiceDeliveryMode.EMOTION_TAGS,  # a mystery-style genre
    )

    apply_voice_tuning(
        blueprint,
        VoiceTuning(
            speed=0.95,
            stability=0.5,
            similarity_boost=0.75,
            style_strength=0.12,
            delivery_mode=VoiceDeliveryMode.CONTINUITY_STITCHING,
        ),
    )
    request = service.translate(blueprint, voice_id="voice-1")

    settings = request.voice_settings
    assert (settings.speed, settings.stability, settings.similarity_boost) == (
        0.95,
        0.5,
        0.75,
    )
    assert settings.style == 0.12
    assert request.model_id == "eleven_multilingual_v2"  # steady narration, not v3 tags
    assert not request.text.startswith("[")  # no emotion tag in front


def test_choosing_emotion_tags_uses_the_v3_model() -> None:
    blueprint = _blueprint(voice_delivery_mode=VoiceDeliveryMode.CONTINUITY_STITCHING)

    apply_voice_tuning(
        blueprint, VoiceTuning(delivery_mode=VoiceDeliveryMode.EMOTION_TAGS)
    )
    request = ElevenLabsVoiceTranslationService().translate(
        blueprint, voice_id="voice-1"
    )

    assert request.model_id == "eleven_v3"


# ----------------------------------------------------- the real hook both voice stages use


def test_the_hook_applies_the_projects_values_before_the_pace_scales_the_speed() -> (
    None
):
    from src.models.project_pace import ProjectPace
    from src.services.genre_profile_registry_service import GenreProfileRegistryService
    from src.services.genre_voice_directive_generation_service import (
        GenreVoiceDirectiveGenerationService,
    )
    from src.services.voice_cast_service import attach_line_blueprints
    from src.services.voice_profile_registry_service import VoiceProfileRegistryService
    from src.services.voice_resolution_runtime import VoiceResolutionRuntimeFactory
    from tests.test_scene_detail import _job

    registry = VoiceProfileRegistryService.with_default_profiles()
    runtime = VoiceResolutionRuntimeFactory().build(profiles=registry.list_all())
    directives = GenreVoiceDirectiveGenerationService(
        genre_registry=GenreProfileRegistryService.with_default_profiles(),
        voice_profile_registry=runtime.voice_profile_registry,
    )
    job = _job(2)
    job.voice_tuning = VoiceTuning(speed=1.0, stability=0.45)
    job.pace = ProjectPace.RELAXED  # x0.92
    blueprint = _blueprint(speed=1.15, stability=0.9)

    attach_line_blueprints(
        job=job,
        scenes=[job.scenes[0]],
        blueprints=[blueprint],
        directive_service=directives,
        resolution_runtime=runtime,
        genre_id=job.genre_id,
        language="English",
    )

    assert blueprint.stability == 0.45
    assert blueprint.speed == pytest.approx(0.92)  # the project's 1.0, then Pace x0.92
