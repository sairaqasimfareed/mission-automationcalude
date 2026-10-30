"""
`[SHOW: ...]` in an imported script (2026-10-29, operator idea): the operator writes what each beat
should show right after its narration. The tag leaves the script text at import (so the voice, subtitles
and timing never see it) and, once scenes are planned, becomes each scene's visual - the operator's own
words, instead of a model's guess. See src/services/show_cues.py.
"""

from __future__ import annotations

from src.models.scene import Scene
from src.models.scene_visual import SceneVisual, SceneVisualPlan, narration_key
from src.models.script_show_cue import ScriptShowCue
from src.services.show_cues import (
    WARNING_PREFIX,
    extract_show_cues,
    plan_from_show_cues,
)
from tests.test_content_intelligence_pipeline import _job, _pipeline

# ------------------------------------------------------------------------ the parser


def test_a_tag_after_a_line_leaves_the_text_and_becomes_a_cue() -> None:
    clean, cues = extract_show_cues(
        "This map is wrong. Can you spot it? [SHOW: A hand over a sepia map.]"
    )

    assert clean == "This map is wrong. Can you spot it?"
    assert [(cue.narration, cue.visual) for cue in cues] == [
        ("This map is wrong. Can you spot it?", "A hand over a sepia map.")
    ]


def test_a_text_without_tags_is_unchanged() -> None:
    text = "One line.\n\nAnother line. [stern] And more."

    assert extract_show_cues(text) == (text, [])


def test_a_tag_alone_on_its_line_belongs_to_the_line_above_and_leaves_no_blank_line() -> (
    None
):
    clean, cues = extract_show_cues(
        "Paris, presented in 1750.\n[SHOW: The whole sheet.]\nPrinted in 1752."
    )

    assert clean == "Paris, presented in 1750.\nPrinted in 1752."
    assert cues[0].narration == "Paris, presented in 1750."


def test_a_blank_line_between_beats_survives() -> None:
    clean, _ = extract_show_cues("One. [SHOW: a]\n\nTwo. [SHOW: b]")

    assert clean == "One.\n\nTwo."


def test_a_tag_after_each_sentence_gets_its_own_sentence() -> None:
    clean, cues = extract_show_cues("One is here. [SHOW: a] Two is here. [SHOW: b]")

    assert clean == "One is here. Two is here."
    assert [(c.narration, c.visual) for c in cues] == [
        ("One is here.", "a"),
        ("Two is here.", "b"),
    ]


def test_an_emotion_tag_and_a_speaker_name_are_not_part_of_the_cues_narration() -> None:
    clean, cues = extract_show_cues("JUDGE: [stern] The court will hear it. [SHOW: x]")

    assert clean == "JUDGE: [stern] The court will hear it."
    assert cues[0].narration == "The court will hear it."


def test_a_tag_with_no_closing_bracket_runs_to_the_end_of_its_line() -> None:
    clean, cues = extract_show_cues("Spoken line. [SHOW: an open visual\nNext line.")

    assert clean == "Spoken line.\nNext line."
    assert cues[0].visual == "an open visual"


def test_an_empty_tag_or_one_after_nothing_is_dropped_but_still_removed() -> None:
    clean, cues = extract_show_cues("[SHOW: nothing before]\nA line. [SHOW: ]")

    assert "SHOW" not in clean
    assert cues == []


def test_the_tag_is_case_insensitive_and_a_visual_shot_marker_is_left_alone() -> None:
    clean, cues = extract_show_cues(
        "A line. [show: lower]\n[VISUAL 4s] A candle flame."
    )

    assert len(cues) == 1
    assert "[VISUAL 4s] A candle flame." in clean


# -------------------------------------------------------------------------- intake


def test_intake_keeps_the_show_text_out_of_the_script_and_stores_the_cues() -> None:
    pipeline, _ = _pipeline()

    job = pipeline.run_script_intake(
        _job(target_duration_seconds=10),
        raw_text=(
            "This map is wrong. [SHOW: A hand over a sepia map.]\n\n"
            "Paris printed it in 1752. [SHOW: The whole sheet under the lamp.]"
        ),
    )

    assert job.generated_script is not None
    assert "SHOW" not in job.generated_script.full_narration
    assert "sepia" not in job.generated_script.full_narration
    assert [cue.visual for cue in job.script_show_cues] == [
        "A hand over a sepia map.",
        "The whole sheet under the lamp.",
    ]


def test_importing_a_script_without_tags_clears_the_old_cues() -> None:
    pipeline, _ = _pipeline()
    job = _job(target_duration_seconds=10)
    job.script_show_cues = [ScriptShowCue(narration="Old line.", visual="Old visual.")]

    job = pipeline.run_script_intake(job, raw_text="A fresh script.")

    assert job.script_show_cues == []


def test_a_project_saved_before_show_cues_existed_loads_with_none() -> None:
    assert _job().script_show_cues == []


# ----------------------------------------------------------------- scene planning


def _scenes(*narrations: str) -> list[Scene]:
    return [
        Scene(
            scene_number=number,
            title=f"Scene {number}",
            narration=text,
            visual_prompt="v",
            estimated_duration_seconds=4,
        )
        for number, text in enumerate(narrations, start=1)
    ]


def test_each_cue_becomes_the_visual_of_the_scene_holding_its_narration() -> None:
    scenes = _scenes("This map is wrong.", "Paris printed it in 1752.")
    cues = [
        ScriptShowCue(narration="This map is wrong.", visual="A hand over a map."),
        ScriptShowCue(narration="Paris printed it in 1752.", visual="The whole sheet."),
    ]

    plan, warnings = plan_from_show_cues(cues, scenes)

    assert plan is not None
    assert plan.current_texts(scenes) == {
        1: "A hand over a map.",
        2: "The whole sheet.",
    }
    assert warnings == []


def test_one_beat_split_into_two_scenes_gives_both_the_visual_and_says_so() -> None:
    scenes = _scenes("It was a long night.", "Nobody slept at all.")
    cues = [
        ScriptShowCue(
            narration="It was a long night. Nobody slept at all.", visual="A lamp."
        )
    ]

    plan, warnings = plan_from_show_cues(cues, scenes)

    assert plan is not None
    assert plan.current_texts(scenes) == {1: "A lamp.", 2: "A lamp."}
    assert len(warnings) == 1
    assert warnings[0].startswith(WARNING_PREFIX)
    assert "scenes 1, 2 share one [SHOW] visual" in warnings[0]
    assert "after each sentence" in warnings[0]


def test_a_tag_after_each_sentence_gives_each_split_scene_its_own_visual() -> None:
    scenes = _scenes("It was a long night.", "Nobody slept at all.")
    cues = [
        ScriptShowCue(narration="It was a long night.", visual="A lamp."),
        ScriptShowCue(narration="Nobody slept at all.", visual="An open eye."),
    ]

    plan, warnings = plan_from_show_cues(cues, scenes)

    assert plan is not None
    assert plan.current_texts(scenes) == {1: "A lamp.", 2: "An open eye."}
    assert warnings == []


def test_two_beats_folded_into_one_scene_have_their_visuals_joined() -> None:
    scenes = _scenes("One. Two.")
    cues = [
        ScriptShowCue(narration="One.", visual="First"),
        ScriptShowCue(narration="Two.", visual="Second"),
    ]

    plan, _ = plan_from_show_cues(cues, scenes)

    assert plan is not None
    assert plan.current_texts(scenes) == {1: "First. Then Second."}


def test_three_beats_in_one_scene_are_flagged_as_crowded() -> None:
    scenes = _scenes("One. Two. Three.")
    cues = [
        ScriptShowCue(narration="One.", visual="a"),
        ScriptShowCue(narration="Two.", visual="b"),
        ScriptShowCue(narration="Three.", visual="c"),
    ]

    _plan, warnings = plan_from_show_cues(cues, scenes)

    assert any("scene 1 joins three or more" in warning for warning in warnings)


def test_a_cue_that_matches_no_scene_is_reported_not_guessed() -> None:
    scenes = _scenes("This map is wrong.")
    cues = [
        ScriptShowCue(narration="This map is wrong.", visual="A map."),
        ScriptShowCue(narration="Words nobody ever wrote.", visual="Lost."),
    ]

    plan, warnings = plan_from_show_cues(cues, scenes)

    assert plan is not None and plan.current_texts(scenes) == {1: "A map."}
    assert len(warnings) == 1
    assert "Words nobody ever wrote." in warnings[0]


def test_no_cues_means_no_plan_and_no_warnings() -> None:
    assert plan_from_show_cues([], _scenes("A line.")) == (None, [])


def test_a_visual_the_operator_edited_by_hand_survives_a_new_plan() -> None:
    scenes = _scenes("This map is wrong.", "Paris printed it in 1752.")
    existing = SceneVisualPlan(
        visuals=[
            SceneVisual(
                scene_number=1,
                text="My own wording.",
                narration_key=narration_key("This map is wrong."),
                hand_edited=True,
            )
        ]
    )
    cues = [
        ScriptShowCue(narration="This map is wrong.", visual="From the script."),
        ScriptShowCue(narration="Paris printed it in 1752.", visual="The sheet."),
    ]

    plan, _ = plan_from_show_cues(cues, scenes, existing)

    assert plan is not None
    assert plan.current_texts(scenes) == {1: "My own wording.", 2: "The sheet."}


def test_a_hand_edit_for_narration_that_changed_is_not_kept() -> None:
    scenes = _scenes("This map is wrong now.")
    existing = SceneVisualPlan(
        visuals=[
            SceneVisual(
                scene_number=1,
                text="Old wording.",
                narration_key=narration_key("This map is wrong."),
                hand_edited=True,
            )
        ]
    )
    cues = [ScriptShowCue(narration="This map is wrong now.", visual="New.")]

    plan, _ = plan_from_show_cues(cues, scenes, existing)

    assert plan is not None and plan.current_texts(scenes) == {1: "New."}


def test_planning_scenes_stores_the_scripts_visuals_and_replans_cleanly() -> None:
    pipeline, _ = _pipeline()
    job = pipeline.run_script_intake(
        _job(target_duration_seconds=10),
        raw_text=(
            "This map is wrong. [SHOW: A hand over a sepia map.]\n\n"
            "Paris printed it in 1752. [SHOW: The whole sheet under the lamp.]"
        ),
    )

    job = pipeline.run_scene_planning(job)

    assert job.scene_visual_plan is not None
    shown = " ".join(job.scene_visual_plan.current_texts(job.scenes).values())
    assert "sepia map" in shown or "whole sheet" in shown
    assert all(
        "SHOW" not in warning for warning in job.warnings
    ), job.warnings  # the script's own text is never reported back as a tag

    # planning again replaces this feature's warnings instead of piling them up
    job.warnings.append(f"{WARNING_PREFIX}an old one")
    job = pipeline.run_scene_planning(job)

    assert not any(w == f"{WARNING_PREFIX}an old one" for w in job.warnings)


def test_a_script_with_no_tags_leaves_the_scene_visuals_alone() -> None:
    pipeline, _ = _pipeline()
    job = pipeline.run_script_intake(
        _job(target_duration_seconds=10), raw_text="Just narration here."
    )
    job = pipeline.run_scene_planning(job)

    assert job.scene_visual_plan is None
    assert job.script_show_cues == []


def test_a_voice_line_and_a_caps_speaker_are_not_part_of_the_cues_narration() -> None:
    clean, cues = extract_show_cues(
        "VOICE (Joan of Arc): [somber] All I said, I said for fear. [SHOW: A candle.]\n"
        "JUDGE: The court will hear it. [SHOW: A gavel.]"
    )

    assert "SHOW" not in clean
    assert [cue.narration for cue in cues] == [
        "All I said, I said for fear.",
        "The court will hear it.",
    ]


def test_a_narrator_line_with_a_colon_keeps_its_first_words() -> None:
    _, cues = extract_show_cues("Charge: heresy. May 24th, 1431: life. [SHOW: x]")

    assert cues[0].narration == "Charge: heresy. May 24th, 1431: life."
