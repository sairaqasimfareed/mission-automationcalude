"""Smart editing: per-scene picks, restraint, operator choice wins, one transition length (2026-12-12)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from src.models.editing_directives import (
    SceneEditingDirectives,
    TransitionDirective,
    VisualEffectDirective,
)
from src.models.scene import Scene
from src.models.smart_edit import SceneEditChoice, SmartEditPlan
from src.models.video_job import VideoJob
from src.pipeline.timeline_stage import TimelinePipelineStage
from src.services.effect_registry_service import EffectRegistryService
from src.services.genre_directive_generation_service import (
    GenreDirectiveGenerationService,
)
from src.services.genre_profile_registry_service import GenreProfileRegistryService
from src.services.llm.llm_service import LLMServiceResult
from src.services.smart_edit_service import (
    EFFECTS,
    FILTERS,
    TRANSITIONS,
    SmartEditService,
    active_plan,
    restrain,
)
from src.shared.llm.models import LLMCallResult, LLMCallStatus, LLMProvider

_GENRES = GenreDirectiveGenerationService(
    genre_registry=GenreProfileRegistryService.with_default_profiles()
)


def _scenes(count: int = 4) -> list[Scene]:
    return [
        Scene(
            scene_number=n,
            title=f"Scene {n}",
            narration=f"Line number {n}.",
            visual_prompt=f"Picture {n}.",
            estimated_duration_seconds=5,
        )
        for n in range(1, count + 1)
    ]


def test_every_name_the_ai_may_pick_is_a_registered_preset() -> None:
    registry = EffectRegistryService.with_default_presets()

    for preset_id in [*TRANSITIONS.values(), *FILTERS.values(), *EFFECTS.values()]:
        assert registry.get(preset_id) is not None, preset_id


def test_the_answer_is_read_and_unknown_names_are_ignored() -> None:
    found = SmartEditService._parse(
        "SCENE: 1\nTRANSITION: smooth left\nFILTER: faded_photo\nEFFECT: vignette\nWHY: the past\n"
        "SCENE: 2\nTRANSITION: star_wipe\nFILTER: [warm_film]\nEFFECT: none\n",
        _scenes(2),
    )

    assert (found[1].transition, found[1].filter, found[1].effect) == (
        "smooth_left",
        "faded_photo",
        "vignette",
    )
    assert found[1].reason == "the past"
    assert found[2].transition is None and found[2].filter == "warm_film"


def test_restraint_keeps_show_off_cuts_apart_and_effects_rare() -> None:
    choices = [
        SceneEditChoice(
            scene_number=n, transition="zoom_in", filter=None, effect="camera_shake"
        )
        for n in range(1, 11)
    ]
    choices[0].filter = "warm_film"

    result = restrain(choices)

    assert all(c.filter == "warm_film" for c in result)
    for left, right in zip(result, result[1:], strict=False):
        assert not (left.transition == "zoom_in" and right.transition == "zoom_in")
        assert not (left.effect == "camera_shake" and right.effect == "camera_shake")
    assert sum(c.effect == "camera_shake" for c in result) <= 3


def _generate(plan: SmartEditPlan | None = None, genre: str = "genre.history", **kw):  # type: ignore[no-untyped-def]
    return _GENRES.generate_many(scenes=_scenes(), genre_id=genre, edit_plan=plan, **kw)


def test_the_picks_change_each_scene_but_never_the_transition_length() -> None:
    plan = SmartEditPlan(
        choices=[
            SceneEditChoice(
                scene_number=1,
                transition="white_flash",
                filter="faded_photo",
                effect="soft_glow",
            ),
            SceneEditChoice(scene_number=2, transition="smooth_left", filter="noir"),
        ]
    )

    directives = _generate(plan)
    first, second = directives[0], directives[1]

    assert first.transition_out.preset_id == "transition.white_flash"
    assert second.transition_in.preset_id == "transition.white_flash"
    assert second.transition_out.preset_id == "transition.smooth_left"
    visual = [d.preset_id for d in first.visual_effects]
    assert "visual.faded_photo" in visual and "visual.soft_glow" in visual
    assert not any(p.startswith("visual.lut_") for p in visual)  # grade replaced
    for scene in directives:
        for side in (scene.transition_in, scene.transition_out):
            assert side.duration_seconds == 0.6


def test_the_operators_own_choice_beats_the_picks() -> None:
    plan = SmartEditPlan(
        choices=[
            SceneEditChoice(scene_number=1, transition="zoom_in", filter="noir"),
        ]
    )
    override = SceneEditingDirectives(
        scene_number=1,
        transition_out=TransitionDirective(
            preset_id="transition.wipe_up", duration_seconds=2.0
        ),
        visual_effects=[
            VisualEffectDirective(
                preset_id="visual.sepia_tone", metadata={"slot": "filter"}
            )
        ],
    )

    first = _generate(plan, overrides_by_scene={1: override})[0]

    assert first.transition_out.preset_id == "transition.wipe_up"
    assert first.transition_out.duration_seconds == 0.6  # the genre's length
    visual = [d.preset_id for d in first.visual_effects]
    assert "visual.sepia_tone" in visual and "visual.noir" not in visual


def test_a_genre_that_only_hard_cuts_stays_hard_cut() -> None:
    plan = SmartEditPlan(
        choices=[SceneEditChoice(scene_number=1, transition="zoom_in")]
    )

    first = _generate(plan, genre="genre.medical")[0]

    assert first.transition_out.preset_id == "transition.cut"
    assert first.transition_out.duration_seconds == 0.0


class _StubLLM:
    def __init__(self, content: str, *, success: bool = True) -> None:
        self.content, self.success, self.calls = content, success, 0

    def generate(self, request, **_: object):  # type: ignore[no-untyped-def]
        self.calls += 1
        result = LLMCallResult(
            status=(
                LLMCallStatus.SUCCESS if self.success else LLMCallStatus.PROVIDER_ERROR
            ),
            provider=LLMProvider.OPENAI,
            model="m",
            content=self.content if self.success else None,
            error_message=None if self.success else "No connection.",
        )

        return LLMServiceResult(
            result=result,
            selected_profile_id="p" if self.success else None,
            all_providers_failed=not self.success,
        )


def _job(**values: object) -> VideoJob:
    job = VideoJob(
        project_name="P", channel_name="C", niche="n", topic="t", **values  # type: ignore[arg-type]
    )
    job.scenes = _scenes(2)

    return job


def test_picks_are_made_once_and_again_only_when_the_scenes_change() -> None:
    llm = _StubLLM("SCENE: 1\nTRANSITION: blur\nFILTER: warm_film\nEFFECT: none\n")
    service = SmartEditService(llm_service=llm)  # type: ignore[arg-type]
    job = _job()

    assert service.refresh(job) is True
    assert job.smart_edit_plan is not None and active_plan(job) is not None
    assert service.refresh(job) is False and llm.calls == 1

    job.scenes[0].narration = "A different line."
    assert active_plan(job) is None  # out of date picks are not applied
    assert service.refresh(job) is True and llm.calls == 2


def test_switched_off_nothing_is_asked_or_applied() -> None:
    llm = _StubLLM("SCENE: 1\nTRANSITION: blur\n")
    service = SmartEditService(llm_service=llm)  # type: ignore[arg-type]
    job = _job(smart_editing_enabled=False)

    assert service.refresh(job) is False and llm.calls == 0
    assert active_plan(job) is None


def test_a_failed_call_says_why() -> None:
    service = SmartEditService(llm_service=_StubLLM("", success=False))  # type: ignore[arg-type]

    with pytest.raises(RuntimeError, match="No connection"):
        service.refresh(_job())


def test_a_failed_pick_never_stops_the_render() -> None:
    stage = TimelinePipelineStage.__new__(TimelinePipelineStage)
    stage._smart_edit_service = SmartEditService(
        llm_service=_StubLLM("", success=False)  # type: ignore[arg-type]
    )

    warning = stage._make_smart_picks(SimpleNamespace(job=_job()))  # type: ignore[arg-type]

    assert "genre's usual edit" in warning and "No connection" in warning
