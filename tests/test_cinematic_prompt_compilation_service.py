from __future__ import annotations

import pytest

from src.models.scene import Scene
from src.models.shot_planning import (
    CinematicShotPlan,
    ShotAngle,
    ShotMovement,
    ShotSize,
    ShotSpecification,
    TemporalActionBeat,
)
from src.models.visual_continuity import (
    CanonicalEntityIdentity,
    CanonicalEntityType,
    ClipContinuityEntry,
    VisualContinuityBible,
    VisualState,
)
from src.services.cinematic_prompt_compilation_service import (
    CinematicPromptCompilationService,
)


def _scene(number: int) -> Scene:
    return Scene(
        scene_number=number,
        title=f"Scene {number}",
        narration="The captain surveys the horizon.",
        visual_prompt="A ship at sea.",
        estimated_duration_seconds=8,
    )


def _shot_plan() -> CinematicShotPlan:
    return CinematicShotPlan(
        script_lock_hash="hash123",
        shots=[
            ShotSpecification(
                scene_number=1,
                shot_size=ShotSize.MEDIUM,
                shot_angle=ShotAngle.EYE_LEVEL,
                movement=ShotMovement.STATIC,
                lens="35mm",
                composition="Rule of thirds.",
                blocking="Center frame.",
                lighting="Soft morning light.",
                action="The captain surveys the horizon.",
                transition_in="cut",
                transition_out="cut",
                duration_seconds=8.0,
            )
        ],
    )


def _bible() -> VisualContinuityBible:
    return VisualContinuityBible(
        script_lock_hash="hash123",
        identities=[
            CanonicalEntityIdentity(
                entity_type=CanonicalEntityType.PERSON,
                name="Captain Briggs",
                canonical_description="Captain of the Mary Celeste.",
                reference_asset_ids=["asset-1"],
            )
        ],
        clip_entries=[
            ClipContinuityEntry(
                scene_number=1,
                incoming_state=VisualState(),
                shot_action="The captain surveys.",
                outgoing_state=VisualState(location="The deck", lighting="Bright"),
                entity_names=["Captain Briggs"],
            )
        ],
    )


def test_compile_produces_one_prompt_per_scene() -> None:
    service = CinematicPromptCompilationService()

    package = service.compile(
        scenes=[_scene(1)],
        shot_plan=_shot_plan(),
        visual_continuity_bible=_bible(),
        production_semantic_brief=None,
        script_lock_hash="hash123",
    )

    assert len(package.prompts) == 1
    assert package.script_lock_hash == "hash123"


def test_compile_includes_identity_environment_and_lighting() -> None:
    service = CinematicPromptCompilationService()

    package = service.compile(
        scenes=[_scene(1)],
        shot_plan=_shot_plan(),
        visual_continuity_bible=_bible(),
        production_semantic_brief=None,
        script_lock_hash="hash123",
    )

    prompt = package.prompt_for_scene(1)
    assert prompt is not None
    assert "Captain of the Mary Celeste" in prompt.prompt_text
    assert "The deck" in prompt.prompt_text
    assert "Bright" in prompt.prompt_text


def test_compile_carries_reference_asset_ids_from_identities() -> None:
    service = CinematicPromptCompilationService()

    package = service.compile(
        scenes=[_scene(1)],
        shot_plan=_shot_plan(),
        visual_continuity_bible=_bible(),
        production_semantic_brief=None,
        script_lock_hash="hash123",
    )

    prompt = package.prompt_for_scene(1)
    assert prompt is not None
    assert prompt.reference_asset_ids == ["asset-1"]


def test_compile_includes_standard_negative_constraints() -> None:
    service = CinematicPromptCompilationService()

    package = service.compile(
        scenes=[_scene(1)],
        shot_plan=_shot_plan(),
        visual_continuity_bible=_bible(),
        production_semantic_brief=None,
        script_lock_hash="hash123",
    )

    prompt = package.prompt_for_scene(1)
    assert prompt is not None
    assert len(prompt.negative_constraints) == 4


def test_compile_is_reproducible_from_unchanged_inputs() -> None:
    service = CinematicPromptCompilationService()

    package_a = service.compile(
        scenes=[_scene(1)],
        shot_plan=_shot_plan(),
        visual_continuity_bible=_bible(),
        production_semantic_brief=None,
        script_lock_hash="hash123",
    )
    package_b = service.compile(
        scenes=[_scene(1)],
        shot_plan=_shot_plan(),
        visual_continuity_bible=_bible(),
        production_semantic_brief=None,
        script_lock_hash="hash123",
    )

    prompt_a = package_a.prompt_for_scene(1)
    prompt_b = package_b.prompt_for_scene(1)
    assert prompt_a is not None and prompt_b is not None
    assert prompt_a.prompt_text == prompt_b.prompt_text


def test_compile_requires_at_least_one_scene() -> None:
    service = CinematicPromptCompilationService()

    with pytest.raises(ValueError, match="at least one scene"):
        service.compile(
            scenes=[],
            shot_plan=_shot_plan(),
            visual_continuity_bible=_bible(),
            production_semantic_brief=None,
            script_lock_hash="hash123",
        )


def test_compile_handles_a_scene_with_no_shot_or_continuity_gracefully() -> None:
    service = CinematicPromptCompilationService()

    package = service.compile(
        scenes=[_scene(2)],
        shot_plan=_shot_plan(),  # only has scene 1
        visual_continuity_bible=_bible(),  # only has scene 1
        production_semantic_brief=None,
        script_lock_hash="hash123",
    )

    prompt = package.prompt_for_scene(2)
    assert prompt is not None
    assert "unspecified" in prompt.prompt_text


def _shot_plan_with_beats(
    beats: list[TemporalActionBeat], duration_seconds: float = 8.0
) -> CinematicShotPlan:
    return CinematicShotPlan(
        script_lock_hash="hash123",
        shots=[
            ShotSpecification(
                scene_number=1,
                shot_size=ShotSize.MEDIUM,
                shot_angle=ShotAngle.EYE_LEVEL,
                movement=ShotMovement.STATIC,
                lens="35mm",
                composition="Rule of thirds.",
                blocking="Center frame.",
                lighting="Soft morning light.",
                action="The captain surveys the horizon.",
                transition_in="cut",
                transition_out="cut",
                duration_seconds=duration_seconds,
                temporal_action_beats=beats,
            )
        ],
    )


def test_compile_renders_shot_by_shot_beats_when_present() -> None:
    service = CinematicPromptCompilationService()
    beats = [
        TemporalActionBeat(
            start_offset_seconds=0.0, end_offset_seconds=2.0, description="establish"
        ),
        TemporalActionBeat(
            start_offset_seconds=2.0, end_offset_seconds=8.0, description="reveal"
        ),
    ]

    package = service.compile(
        scenes=[_scene(1)],
        shot_plan=_shot_plan_with_beats(beats),
        visual_continuity_bible=_bible(),
        production_semantic_brief=None,
        script_lock_hash="hash123",
    )

    prompt = package.prompt_for_scene(1)
    assert prompt is not None
    assert "Shot progression: [0-2s] establish; [2-8s] reveal." in prompt.prompt_text
    assert "Action progression:" not in prompt.prompt_text


def test_compile_falls_back_to_flat_action_line_with_no_beats() -> None:
    service = CinematicPromptCompilationService()

    package = service.compile(
        scenes=[_scene(1)],
        shot_plan=_shot_plan(),  # no temporal_action_beats
        visual_continuity_bible=_bible(),
        production_semantic_brief=None,
        script_lock_hash="hash123",
    )

    prompt = package.prompt_for_scene(1)
    assert prompt is not None
    assert "Action progression: The captain surveys the horizon." in prompt.prompt_text
    assert "Shot progression:" not in prompt.prompt_text


def test_compile_can_disable_shot_by_shot_beats_as_a_kill_switch() -> None:
    service = CinematicPromptCompilationService()
    beats = [
        TemporalActionBeat(
            start_offset_seconds=0.0, end_offset_seconds=8.0, description="establish"
        ),
    ]

    package = service.compile(
        scenes=[_scene(1)],
        shot_plan=_shot_plan_with_beats(beats),
        visual_continuity_bible=_bible(),
        production_semantic_brief=None,
        script_lock_hash="hash123",
        use_shot_by_shot_beats=False,
    )

    prompt = package.prompt_for_scene(1)
    assert prompt is not None
    assert "Shot progression:" not in prompt.prompt_text
    assert "Action progression: The captain surveys the horizon." in prompt.prompt_text


def test_compile_rescales_beats_instead_of_dropping_them_past_the_resolved_duration() -> (
    None
):
    """
    Real-world finding, 2026-09-26: beats starting at or past a
    clamped duration used to be dropped outright, not shortened -
    confirmed live on a 13s scene planned across six beats (one per
    infographic icon), compiled down to a prompt describing only the
    first four once clamped to Flow's 8s cap. Every beat's real
    content must survive compilation, proportionally rescaled to fit
    the resolved duration rather than silently lost - continuity is
    still respected (no beat's rendered end time can exceed the
    resolved duration, since every offset is scaled by the same
    factor), but nothing the shot plan described disappears.
    """

    service = CinematicPromptCompilationService()
    beats = [
        TemporalActionBeat(
            start_offset_seconds=0.0, end_offset_seconds=6.0, description="establish"
        ),
        TemporalActionBeat(
            start_offset_seconds=6.0, end_offset_seconds=8.0, description="reveal"
        ),
    ]

    package = service.compile(
        scenes=[_scene(1)],
        shot_plan=_shot_plan_with_beats(beats, duration_seconds=8.0),
        visual_continuity_bible=_bible(),
        production_semantic_brief=None,
        script_lock_hash="hash123",
        duration_seconds_resolver=lambda _seconds: 6.0,
    )

    prompt = package.prompt_for_scene(1)
    assert prompt is not None
    # scale = 6.0 / 8.0 = 0.75: [0-6s]->[0-4.5s], [6-8s]->[4.5-6s].
    assert (
        "Shot progression: [0-4.5s] establish; [4.5-6s] reveal." in prompt.prompt_text
    )
    assert "Duration: 6 seconds" in prompt.prompt_text


def test_compile_clamps_a_beats_end_offset_to_the_resolved_duration() -> None:
    service = CinematicPromptCompilationService()
    beats = [
        TemporalActionBeat(
            start_offset_seconds=0.0, end_offset_seconds=8.0, description="establish"
        ),
    ]

    package = service.compile(
        scenes=[_scene(1)],
        shot_plan=_shot_plan_with_beats(beats, duration_seconds=8.0),
        visual_continuity_bible=_bible(),
        production_semantic_brief=None,
        script_lock_hash="hash123",
        duration_seconds_resolver=lambda _seconds: 6.0,
    )

    prompt = package.prompt_for_scene(1)
    assert prompt is not None
    assert "Shot progression: [0-6s] establish." in prompt.prompt_text


def test_compile_uses_the_duration_resolver_for_the_stated_duration() -> None:
    service = CinematicPromptCompilationService()

    package = service.compile(
        scenes=[_scene(1)],
        shot_plan=_shot_plan(),  # shot.duration_seconds = 8.0
        visual_continuity_bible=_bible(),
        production_semantic_brief=None,
        script_lock_hash="hash123",
        duration_seconds_resolver=lambda _seconds: 6.0,
    )

    prompt = package.prompt_for_scene(1)
    assert prompt is not None
    assert "Duration: 6 seconds" in prompt.prompt_text


def test_compile_still_rescales_a_beat_that_starts_very_late_in_the_original_plan() -> (
    None
):
    """
    Companion to the rescale test above: even a beat whose original
    start time is most of the way through the shot's own planned
    duration must still survive compilation once rescaled - there is
    no longer a "so late it gets dropped/falls back to flat action"
    threshold, since every beat is rescaled by the same factor rather
    than filtered by an absolute start-time comparison.
    """

    service = CinematicPromptCompilationService()
    beats = [
        TemporalActionBeat(
            start_offset_seconds=6.0, end_offset_seconds=8.0, description="reveal"
        ),
    ]

    package = service.compile(
        scenes=[_scene(1)],
        shot_plan=_shot_plan_with_beats(beats, duration_seconds=8.0),
        visual_continuity_bible=_bible(),
        production_semantic_brief=None,
        script_lock_hash="hash123",
        duration_seconds_resolver=lambda _seconds: 4.0,
    )

    prompt = package.prompt_for_scene(1)
    assert prompt is not None
    # scale = 4.0 / 8.0 = 0.5: [6-8s] -> [3-4s].
    assert "Shot progression: [3-4s] reveal." in prompt.prompt_text
    assert "Action progression:" not in prompt.prompt_text


# --- compile_sub_clip_prompts (Phase 5: multi-clip scene splitting) ---


def test_compile_sub_clip_prompts_divides_beats_across_windows_without_duplicating() -> (
    None
):
    """
    Real-world finding, 2026-09-26: before this method existed, every
    sub-clip of a split scene got the identical whole-scene prompt
    text - sub-clip 2 was never told to show anything different from
    sub-clip 1. Each sub-clip's own window must describe only its own
    real slice, re-based to start at 0.
    """

    service = CinematicPromptCompilationService()
    beats = [
        TemporalActionBeat(
            start_offset_seconds=0.0, end_offset_seconds=8.0, description="icons A+B"
        ),
        TemporalActionBeat(
            start_offset_seconds=8.0, end_offset_seconds=13.0, description="icons C+D"
        ),
    ]

    prompts = service.compile_sub_clip_prompts(
        scene=_scene(1),
        shot_plan=_shot_plan_with_beats(beats, duration_seconds=13.0),
        visual_continuity_bible=_bible(),
        production_semantic_brief=None,
        script_lock_hash="hash123",
        sub_clip_durations=[8.0, 5.0],
    )

    assert len(prompts) == 2
    assert "Shot progression: [0-8s] icons A+B." in prompts[0].prompt_text
    assert "icons C+D" not in prompts[0].prompt_text

    assert "Shot progression: [0-5s] icons C+D." in prompts[1].prompt_text
    assert "icons A+B" not in prompts[1].prompt_text


def test_compile_sub_clip_prompts_sets_clip_sequence_index() -> None:
    service = CinematicPromptCompilationService()

    prompts = service.compile_sub_clip_prompts(
        scene=_scene(1),
        shot_plan=_shot_plan(),
        visual_continuity_bible=_bible(),
        production_semantic_brief=None,
        script_lock_hash="hash123",
        sub_clip_durations=[8.0, 5.0],
    )

    assert [p.clip_sequence_index for p in prompts] == [0, 1]
    assert all(p.scene_number == 1 for p in prompts)


def test_compile_sub_clip_prompts_only_notes_continuation_from_the_second_clip() -> (
    None
):
    service = CinematicPromptCompilationService()

    prompts = service.compile_sub_clip_prompts(
        scene=_scene(1),
        shot_plan=_shot_plan(),
        visual_continuity_bible=_bible(),
        production_semantic_brief=None,
        script_lock_hash="hash123",
        sub_clip_durations=[8.0, 5.0, 3.0],
    )

    assert "continues directly from the previous" not in prompts[0].prompt_text
    assert "continues directly from the previous" in prompts[1].prompt_text
    assert "continues directly from the previous" in prompts[2].prompt_text


def test_compile_sub_clip_prompts_states_which_part_out_of_how_many() -> None:
    service = CinematicPromptCompilationService()

    prompts = service.compile_sub_clip_prompts(
        scene=_scene(1),
        shot_plan=_shot_plan(),
        visual_continuity_bible=_bible(),
        production_semantic_brief=None,
        script_lock_hash="hash123",
        sub_clip_durations=[8.0, 5.0],
    )

    assert "part 1 of 2" in prompts[0].prompt_text
    assert "Duration: 8 seconds" in prompts[0].prompt_text
    assert "part 2 of 2" in prompts[1].prompt_text
    assert "Duration: 5 seconds" in prompts[1].prompt_text


def test_compile_sub_clip_prompts_shares_identity_and_references_across_all_sub_clips() -> (
    None
):
    service = CinematicPromptCompilationService()

    prompts = service.compile_sub_clip_prompts(
        scene=_scene(1),
        shot_plan=_shot_plan(),
        visual_continuity_bible=_bible(),
        production_semantic_brief=None,
        script_lock_hash="hash123",
        sub_clip_durations=[8.0, 5.0],
    )

    for prompt in prompts:
        assert "Captain of the Mary Celeste." in prompt.prompt_text
        assert prompt.reference_asset_ids == ["asset-1"]


def test_compile_sub_clip_prompts_falls_back_to_flat_action_with_no_overlap() -> None:
    """
    A window that no beat overlaps at all (a real gap in the shot
    plan) falls back to the same safe flat action line the whole-scene
    path uses, rather than an empty or nonsensical shot progression.
    """

    service = CinematicPromptCompilationService()
    beats = [
        TemporalActionBeat(
            start_offset_seconds=0.0, end_offset_seconds=3.0, description="only early"
        ),
    ]

    prompts = service.compile_sub_clip_prompts(
        scene=_scene(1),
        shot_plan=_shot_plan_with_beats(beats, duration_seconds=13.0),
        visual_continuity_bible=_bible(),
        production_semantic_brief=None,
        script_lock_hash="hash123",
        sub_clip_durations=[3.0, 10.0],
    )

    assert "Shot progression:" not in prompts[1].prompt_text
    assert "Action progression: The captain surveys the horizon." in (
        prompts[1].prompt_text
    )


def test_beat_times_are_whole_or_half_seconds_never_long_fractions() -> None:
    """Live, 2026-10-06: split windows came out as "[0-1.51914s]" and
    "[2.66667-5.33333s]" - meaningless precision for a video generator."""

    from src.services.cinematic_prompt_compilation_service import (
        _beat_time,
        _beat_window,
    )

    assert _beat_time(1.51914) == "1.5"
    assert _beat_time(2.66667) == "2.5"
    assert _beat_time(7.0) == "7"
    assert _beat_time(0.0) == "0"
    assert _beat_window(0, 1.51914) == "[0-1.5s]"
    assert _beat_window(1.51914, 7) == "[1.5-7s]"


def test_a_window_that_rounds_to_nothing_still_has_a_length() -> None:
    from src.services.cinematic_prompt_compilation_service import _beat_window

    assert _beat_window(2.1, 2.2) == "[2-2.5s]"


# ------------------------------------------------- the art style inside every beat (2026-11-17)


def test_every_beat_ends_with_the_art_style_so_the_video_model_keeps_it() -> None:
    # Live, 2026-11-17 (Richard 3, clips 7 and 8): the style named once at the front did not hold the clip;
    # the same few words inside each beat did.
    from src.models.shot_planning import TemporalActionBeat

    beats = [
        TemporalActionBeat(
            start_offset_seconds=0.0,
            end_offset_seconds=2.0,
            description="the camera rushes toward the table.",
        ),
        TemporalActionBeat(
            start_offset_seconds=2.0,
            end_offset_seconds=5.0,
            description="the book springs open",
        ),
    ]

    line = CinematicPromptCompilationService._render_shot_progression(  # noqa: SLF001
        beats,
        5.0,
        raw_duration_seconds=5.0,
        style_phrase="Hand-inked anime illustration",
    )
    window = CinematicPromptCompilationService._render_shot_progression_window(  # noqa: SLF001
        beats,
        window_start_seconds=0.0,
        window_end_seconds=5.0,
        style_phrase="Hand-inked anime illustration",
    )
    plain = CinematicPromptCompilationService._render_shot_progression(  # noqa: SLF001
        beats, 5.0, raw_duration_seconds=5.0
    )

    for text in (line, window):
        assert text is not None
        assert text.count("Hand-inked anime illustration") == 2
        assert (
            "[0-2s] the camera rushes toward the table, Hand-inked anime illustration;"
            in text
        )
    assert plain is not None and "Hand-inked" not in plain


def test_a_beat_that_already_names_the_style_is_not_repeated() -> None:
    from src.services.cinematic_prompt_compilation_service import _beat_with_style

    assert (
        _beat_with_style(
            "a hand-inked anime illustration of a door", "Hand-inked anime"
        )
        == "a hand-inked anime illustration of a door"
    )


# ------------------------------------------- the description split across the beats (2026-11-17)


def _beats() -> list[TemporalActionBeat]:
    return [
        TemporalActionBeat(
            start_offset_seconds=0.0,
            end_offset_seconds=4.0,
            description="the push begins",
        ),
        TemporalActionBeat(
            start_offset_seconds=4.0,
            end_offset_seconds=8.0,
            description="his hand lifts it",
        ),
    ]


def _split_detail_plan(plan: CinematicShotPlan, **overrides: object):  # type: ignore[no-untyped-def]
    from src.models.scene_detail import SceneDetail, SceneDetailPlan
    from src.services.scene_detail_source import scene_detail_source_hash

    source = scene_detail_source_hash(
        scene=_scene(1),
        shot=plan.shot_for_scene(1),
        continuity=_bible().entry_for_scene(1),
    )
    fields: dict[str, object] = {
        "scene_number": 1,
        "text": "Richard stands. The camera pushes in. He lifts the crown. Sepia light",
        "source_hash": source,
        "setting": "In a candlelit chamber, Richard stands at a long table",
        "beats": [
            "the camera pushes in until his shoulders fill the frame",
            "he lifts the crown from the cushion and turns it",
        ],
        "closing": "Sepia low-key light, 50mm",
    }
    fields.update(overrides)

    return SceneDetailPlan(details=[SceneDetail(**fields)])  # type: ignore[arg-type]


def _compile_with(plan: CinematicShotPlan, detail_plan, look=None):  # type: ignore[no-untyped-def]
    package = CinematicPromptCompilationService().compile(
        scenes=[_scene(1)],
        shot_plan=plan,
        visual_continuity_bible=_bible(),
        production_semantic_brief=None,
        script_lock_hash="hash123",
        scene_detail_plan=detail_plan,
        project_look=look,
    )
    prompt = package.prompt_for_scene(1)
    assert prompt is not None

    return prompt.prompt_text


def test_a_split_detail_puts_each_beats_own_text_inside_that_beat() -> None:
    # The paragraph after the progression repeated what the beats said and sometimes contradicted them
    # ("leaning" in one, "stands" in the other); now each beat carries its own detail.
    plan = _shot_plan_with_beats(_beats())

    text = _compile_with(plan, _split_detail_plan(plan))

    assert (
        "Scene: In a candlelit chamber, Richard stands at a long table. "
        "Shot progression: [0-4s] the camera pushes in until his shoulders fill the frame; "
        "[4-8s] he lifts the crown from the cushion and turns it. "
        "Look and sound: Sepia low-key light, 50mm. Lens/camera:" in text
    )
    assert "Scene detail:" not in text
    assert "the push begins" not in text  # the plan's short text is replaced, not added
    assert (
        text.index("Identity:") < text.index("Scene:") < text.index("Shot progression")
    )


def test_the_art_style_ends_every_beat_that_carries_its_own_detail() -> None:
    from src.models.project_look import ProjectLook

    plan = _shot_plan_with_beats(_beats())
    look = ProjectLook(art_style="Hand-inked anime illustration, never photorealistic")

    text = _compile_with(plan, _split_detail_plan(plan), look)

    assert (
        "[0-4s] the camera pushes in until his shoulders fill the frame, "
        "Hand-inked anime illustration;" in text
    )
    assert "turns it, Hand-inked anime illustration." in text


def test_a_split_detail_with_the_wrong_number_of_beats_falls_back_to_the_paragraph() -> (
    None
):
    plan = _shot_plan_with_beats(_beats())
    detail = _split_detail_plan(plan, beats=["only one beat"])

    text = _compile_with(plan, detail)

    assert "Scene detail: Richard stands. The camera pushes in" in text
    assert "Shot progression: [0-4s] the push begins; [4-8s] his hand lifts it" in text
    assert "Look and sound:" not in text


def test_a_detail_with_only_a_paragraph_is_built_exactly_as_before() -> None:
    plan = _shot_plan_with_beats(_beats())
    detail = _split_detail_plan(plan, setting="", beats=[], closing="")

    text = _compile_with(plan, detail)

    assert "Scene detail: Richard stands." in text
    assert "Shot progression: [0-4s] the push begins; [4-8s] his hand lifts it" in text
    assert "Scene: " not in text.replace("Scene detail:", "")


def test_a_split_clip_gets_only_its_own_beats_text_and_the_shared_setting() -> None:
    plan = _shot_plan_with_beats(_beats())
    detail = _split_detail_plan(plan)

    prompts = CinematicPromptCompilationService().compile_sub_clip_prompts(
        scene=_scene(1),
        shot_plan=plan,
        visual_continuity_bible=_bible(),
        production_semantic_brief=None,
        script_lock_hash="hash123",
        sub_clip_durations=[4.0, 4.0],
        scene_detail_plan=detail,
    )

    first, second = (prompt.prompt_text for prompt in prompts)
    assert (
        "Scene: In a candlelit chamber" in first
        and "Scene: In a candlelit chamber" in second
    )
    assert "[0-4s] the camera pushes in" in first and "lifts the crown" not in first
    assert "[0-4s] he lifts the crown" in second and "pushes in" not in second
    assert "Look and sound: Sepia low-key light, 50mm." in first
