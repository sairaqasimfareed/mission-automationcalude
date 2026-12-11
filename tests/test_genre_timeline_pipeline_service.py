from __future__ import annotations

from src.models.editing_directives import (
    CameraDirective,
    SceneEditingDirectives,
)
from src.models.genre_timeline_pipeline import (
    GenreTimelinePipelineStatus,
)
from src.models.media_strategy import (
    SceneSourceStatus,
    SceneSourceType,
)
from src.models.scene import (
    Scene,
    SceneStatus,
)
from src.models.video_clip import (
    VideoClip,
    VideoClipStatus,
)
from src.services.editing_directive_resolution_service import (
    EditingDirectiveResolutionService,
)
from src.services.effect_registry_service import (
    EffectRegistryService,
)
from src.services.genre_directive_generation_service import (
    GenreDirectiveGenerationService,
)
from src.services.genre_profile_registry_service import (
    GenreProfileRegistryService,
)
from src.services.genre_timeline_pipeline_service import (
    GenreTimelinePipelineService,
)


def build_scene(
    *,
    scene_number: int,
    duration_seconds: int,
) -> Scene:
    return Scene(
        scene_number=scene_number,
        title=f"Scene {scene_number}",
        narration=(f"Narration for scene {scene_number}."),
        visual_prompt=(f"Visual prompt for scene {scene_number}."),
        estimated_duration_seconds=(duration_seconds),
        status=SceneStatus.READY,
    )


def build_clip(
    *,
    scene_number: int,
    duration_seconds: int,
) -> VideoClip:
    return VideoClip(
        scene_number=scene_number,
        source_type=(SceneSourceType.MANUAL_UPLOAD),
        duration_seconds=duration_seconds,
        prompt=f"Scene {scene_number}",
        provider="Manual Upload",
        local_file=("assets/videos/manual/" f"scene_{scene_number:03}.mp4"),
        source_status=SceneSourceStatus.READY,
        status=VideoClipStatus.READY,
    )


genre_registry = GenreProfileRegistryService.with_default_profiles()

effect_registry = EffectRegistryService.with_default_presets()

genre_directive_service = GenreDirectiveGenerationService(
    genre_registry=genre_registry,
)

directive_resolution_service = EditingDirectiveResolutionService(
    effect_registry=effect_registry,
)

pipeline = GenreTimelinePipelineService(
    genre_directive_service=(genre_directive_service),
    directive_resolution_service=(directive_resolution_service),
)


scenes = [
    build_scene(
        scene_number=2,
        duration_seconds=10,
    ),
    build_scene(
        scene_number=1,
        duration_seconds=8,
    ),
]

clips = [
    build_clip(
        scene_number=1,
        duration_seconds=8,
    ),
    build_clip(
        scene_number=2,
        duration_seconds=10,
    ),
]


result = pipeline.build(
    scenes=scenes,
    clips=clips,
    genre_id="genre.horror",
)

print("Status:", result.status)
print("Scenes:", result.scene_count)
print(
    "Render ready:",
    result.is_render_ready,
)
print(
    "Duration:",
    result.timeline.total_duration_seconds,
)

assert result.is_successful is True
assert result.is_render_ready is True

assert result.status == GenreTimelinePipelineStatus.COMPLETED

assert result.scene_count == 2
assert result.fallback_count == 0

assert len(result.directives) == 2
assert len(result.blueprints) == 2
assert len(result.timeline.items) == 2

assert result.timeline.total_duration_seconds == 18.0

assert result.validation.all_enabled_items_render_ready is True

assert result.validation.render_ready_item_count == 2

assert all(item.editing_blueprint is not None for item in result.timeline.items)

assert [directive.scene_number for directive in result.directives] == [
    1,
    2,
]

assert [item.scene_number for item in result.timeline.items] == [
    1,
    2,
]


override_result = pipeline.build(
    scenes=scenes,
    clips=clips,
    genre_id="genre.horror",
    overrides_by_scene={
        2: SceneEditingDirectives(
            scene_number=2,
            camera=CameraDirective(
                preset_id=("camera.unknown_motion"),
            ),
        )
    },
)

assert override_result.is_successful is True
assert override_result.is_render_ready is True

assert override_result.status == GenreTimelinePipelineStatus.COMPLETED_WITH_WARNINGS

assert override_result.fallback_count == 1
assert override_result.warnings

scene_2_item = next(
    item for item in override_result.timeline.items if item.scene_number == 2
)

assert scene_2_item.editing_blueprint is not None

assert scene_2_item.editing_blueprint.camera.preset.resolved_preset_id == "camera.none"


unknown_genre_result = pipeline.build(
    scenes=scenes,
    clips=clips,
    genre_id="genre.not_registered",
)

assert unknown_genre_result.is_successful is True
assert unknown_genre_result.is_render_ready is True

assert (
    unknown_genre_result.status == GenreTimelinePipelineStatus.COMPLETED_WITH_WARNINGS
)

assert unknown_genre_result.warnings

assert all(
    (directive.metadata["genre_fallback_used"] is True)
    for directive in (unknown_genre_result.directives)
)


try:
    pipeline.build(
        scenes=scenes,
        clips=[
            clips[0],
        ],
        genre_id="genre.horror",
    )
except ValueError:
    print("Missing clip successfully blocked.")
else:
    raise AssertionError("Every scene must have a video clip.")


mismatched_duration_result = pipeline.build(
    scenes=scenes,
    clips=[
        build_clip(
            scene_number=1,
            duration_seconds=7,
        ),
        clips[1],
    ],
    genre_id="genre.horror",
)

assert mismatched_duration_result.is_successful is True
assert mismatched_duration_result.is_render_ready is True

print(
    "Scene/clip duration mismatch no longer blocks the render "
    "(real-duration-driven clip sizing)."
)


try:
    pipeline.build(
        scenes=[
            scenes[0],
            scenes[0],
        ],
        clips=clips,
        genre_id="genre.horror",
    )
except ValueError:
    print("Duplicate scenes successfully blocked.")
else:
    raise AssertionError("Duplicate scenes should fail.")


try:
    pipeline.build(
        scenes=scenes,
        clips=[
            clips[0],
            clips[0],
        ],
        genre_id="genre.horror",
    )
except ValueError:
    print("Duplicate clips successfully blocked.")
else:
    raise AssertionError("Duplicate clip scenes should fail.")


try:
    pipeline.build(
        scenes=scenes,
        clips=clips,
        genre_id="",
    )
except ValueError:
    print("Empty genre successfully blocked.")
else:
    raise AssertionError("Empty genre ID should fail.")


print("Genre Timeline Pipeline Service tests " "completed successfully.")


def test_a_scene_made_of_two_clips_builds_a_timeline() -> None:
    first = build_clip(scene_number=1, duration_seconds=6)
    second = build_clip(scene_number=1, duration_seconds=6).model_copy(
        update={"clip_sequence_index": 1}
    )

    multi = pipeline.build(
        scenes=[build_scene(scene_number=1, duration_seconds=12)],
        clips=[first, second],
        genre_id="genre.horror",
    )

    assert multi.is_successful is True
    assert len(multi.timeline.items) == 2
    assert [item.clip_sequence_index for item in multi.timeline.items] == [0, 1]


def test_the_same_clip_position_twice_is_still_rejected() -> None:
    import pytest

    with pytest.raises(ValueError, match="unique"):
        pipeline.build(
            scenes=[build_scene(scene_number=1, duration_seconds=12)],
            clips=[
                build_clip(scene_number=1, duration_seconds=6),
                build_clip(scene_number=1, duration_seconds=6),
            ],
            genre_id="genre.horror",
        )


def test_effects_are_timed_to_the_real_clip_not_the_word_count_estimate() -> None:
    # The scene was estimated at 8 s but its clip is only 5 s (and the second part of a split scene is
    # shorter than the first): nothing may be timed longer than its own clip.
    first = build_clip(scene_number=1, duration_seconds=7)
    second = build_clip(scene_number=1, duration_seconds=5).model_copy(
        update={"clip_sequence_index": 1}
    )

    result = pipeline.build(
        scenes=[build_scene(scene_number=1, duration_seconds=8)],
        clips=[first, second],
        genre_id="genre.mystery",
    )

    assert result.is_successful is True

    for item in result.timeline.items:
        blueprint = item.editing_blueprint
        assert blueprint is not None
        for animation in blueprint.animations:
            if animation.duration_seconds is not None:
                assert (
                    animation.start_offset_seconds + animation.duration_seconds
                    <= item.duration_seconds + 0.01
                )


def test_a_dip_to_black_genre_does_not_dip_on_every_cut() -> None:
    from src.services.genre_directive_generation_service import (
        GenreDirectiveGenerationService as Service,
    )

    scenes = [build_scene(scene_number=n, duration_seconds=4) for n in range(1, 15)]
    scenes[4].tension_level = 90
    scenes[5].tension_level = 95  # next to a dip: spacing keeps it a dissolve

    directives = genre_directive_service.generate_many(
        scenes=scenes, genre_id="genre.horror"
    )
    dips = [
        d.scene_number
        for d in directives[:-1]
        if d.transition_out.preset_id == Service.HEAVY_TRANSITION_ID
    ]

    assert 1 <= len(dips) <= 5
    assert len(dips) < len(directives) // 2
    assert directives[0].transition_in.preset_id == Service.HEAVY_TRANSITION_ID
    assert directives[-1].transition_out.preset_id == Service.HEAVY_TRANSITION_ID
    # both sides of a cut always agree
    for left, right in zip(directives, directives[1:], strict=False):
        assert left.transition_out.preset_id == right.transition_in.preset_id


def test_every_cut_keeps_the_genres_own_transition_length() -> None:
    """The render places voice, effects, music and subtitles assuming ONE transition length at every cut (the
    genre's default). A softened dip that was shorter made the picture run later than the voice.
    """

    for genre_id, expected in (
        ("genre.horror", 0.8),
        ("genre.mystery", 0.7),
        ("genre.survival", 0.7),
    ):
        scenes = [build_scene(scene_number=n, duration_seconds=4) for n in range(1, 15)]
        scenes[4].tension_level = 90
        directives = genre_directive_service.generate_many(
            scenes=scenes, genre_id=genre_id
        )

        for directive in directives[:-1]:
            assert directive.transition_out.duration_seconds == expected
        for directive in directives[1:]:
            assert directive.transition_in.duration_seconds == expected


def test_an_operator_override_keeps_its_own_transition() -> None:

    scenes = [build_scene(scene_number=n, duration_seconds=4) for n in range(1, 8)]
    base = genre_directive_service.generate(scene=scenes[2], genre_id="genre.horror")
    override: SceneEditingDirectives = base.model_copy(deep=True)
    directives = genre_directive_service.generate_many(
        scenes=scenes, genre_id="genre.horror", overrides_by_scene={3: override}
    )

    assert directives[2].transition_in.preset_id == "transition.fade_black"
    assert directives[2].transition_out.preset_id == "transition.fade_black"


def test_the_camera_move_varies_across_scenes_and_never_repeats_back_to_back() -> None:
    scenes = [build_scene(scene_number=n, duration_seconds=4) for n in range(1, 13)]
    scenes[6].tension_level = 90
    directives = genre_directive_service.generate_many(
        scenes=scenes, genre_id="genre.horror"
    )
    moves = [d.camera.preset_id for d in directives]

    assert len(set(moves)) >= 3
    assert all(a != b for a, b in zip(moves, moves[1:], strict=False))
    assert moves[6] == "camera.slow_zoom_in"


def test_a_genre_with_no_camera_move_stays_still() -> None:
    scenes = [build_scene(scene_number=n, duration_seconds=4) for n in range(1, 6)]
    directives = genre_directive_service.generate_many(
        scenes=scenes, genre_id="genre.medical"
    )

    assert {d.camera.preset_id for d in directives} == {"camera.none"}


def test_horror_shakes_only_on_high_tension_scenes_and_never_back_to_back() -> None:
    scenes = [build_scene(scene_number=n, duration_seconds=6) for n in range(1, 13)]

    for n, tension in {2: 40, 5: 85, 6: 95, 9: 92}.items():
        scenes[n - 1].tension_level = tension

    directives = genre_directive_service.generate_many(
        scenes=scenes, genre_id="genre.horror"
    )
    shaken = [
        d.scene_number
        for d in directives
        if any(a.preset_id == "animation.camera_shake" for a in d.animations)
    ]

    assert shaken == [
        5,
        9,
    ]  # 6 follows a shaken scene; 2 is calm; the rest have no tension value
    first = next(
        a for a in directives[4].animations if a.preset_id == "animation.camera_shake"
    )
    assert first.duration_seconds == 2.0 and first.start_offset_seconds == 0.0


def test_other_genres_and_scenes_without_tension_never_shake() -> None:
    scenes = [build_scene(scene_number=n, duration_seconds=6) for n in range(1, 6)]

    for scene in scenes:
        scene.tension_level = 99

    for genre in ("genre.history", "genre.documentary"):
        directives = genre_directive_service.generate_many(
            scenes=scenes, genre_id=genre
        )

        assert not any(
            a.preset_id == "animation.camera_shake"
            for d in directives
            for a in d.animations
        )
