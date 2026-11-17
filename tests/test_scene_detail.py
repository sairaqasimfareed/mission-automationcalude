"""
The detailed prompt pieces (Phase 2, 2026-10-09). Lake Nyos prompts were 380-500 characters of labels;
a clip generated from that has nothing to be faithful to. Two batched writing passes lift them:
`SceneDetailService` writes the scene-specific paragraph for each live-action scene, and
`IdentityDetailService` expands the thin place and character descriptions the bible generated. Both
write only what is missing or stale, never touch what the operator wrote, and a failed batch loses
only that batch.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from src.models.project_look import ProjectLook
from src.models.scene import Scene
from src.models.scene_detail import SceneDetail, SceneDetailPlan
from src.models.video_job import VideoJob
from src.models.visual_continuity import (
    CanonicalEntityIdentity,
    CanonicalEntityType,
    ClipContinuityEntry,
    VisualContinuityBible,
    VisualState,
)
from src.services.identity_detail_service import (
    THIN_BELOW_CHARACTERS,
    IdentityDetailService,
)
from src.services.scene_detail_service import SceneDetailService
from src.services.scene_detail_source import scene_detail_source_hash
from src.shared.llm.models import LLMCallResult, LLMCallStatus, LLMProvider
from src.shared.llm.request import LLMRequest
from tests.test_cinematic_prompt_compilation_service import _shot_plan

_LONG = (
    "A low, wide view across the village from the track: thatched huts with red earth "
    "walls fill the middle ground, banana trees frame the left edge and misty green hills "
    "sit behind. Flat grey light from above, damp ground, a slow push-in, still air and "
    "distant birdsong."
)


class _ScriptedLLM:
    """Answers each call from a queue; None fails that call."""

    def __init__(self, replies: list[str | None]) -> None:
        self._replies = list(replies)
        self.requests: list[LLMRequest] = []

    def generate(self, request, *, estimated_cost_usd=0.0, profile_ids=None):  # type: ignore[no-untyped-def]
        from src.services.llm.llm_service import LLMServiceResult

        self.requests.append(request)
        reply = self._replies.pop(0) if self._replies else None
        ok = reply is not None
        result = LLMCallResult(
            status=LLMCallStatus.SUCCESS if ok else LLMCallStatus.PROVIDER_ERROR,
            provider=LLMProvider.OPENAI,
            model="test-model",
            content=reply if ok else None,
            error_message=None if ok else "Provider unavailable.",
        )

        return LLMServiceResult(
            result=result,
            selected_profile_id="p" if ok else None,
            all_providers_failed=not ok,
        )


def _block(number: int, text: str = _LONG) -> str:
    return f"SCENE: {number}\nDETAIL: {text}"


def _job(scene_count: int = 3) -> VideoJob:
    job = VideoJob(
        project_name="Lake Nyos",
        channel_name="Channel",
        niche="documentary",
        topic="Lake Nyos",
    )
    job.scenes = [
        Scene(
            scene_number=n,
            title=f"Scene {n}",
            narration=f"Narration {n}.",
            visual_prompt=f"Visual {n}.",
            estimated_duration_seconds=8,
        )
        for n in range(1, scene_count + 1)
    ]
    job.cinematic_shot_plan = _shot_plan()
    job.visual_continuity_bible = VisualContinuityBible(
        script_lock_hash="hash123",
        identities=[
            CanonicalEntityIdentity(
                entity_type=CanonicalEntityType.LOCATION,
                name="The village",
                canonical_description="A hillside village of thatched huts.",
            )
        ],
        clip_entries=[
            ClipContinuityEntry(
                scene_number=n,
                incoming_state=VisualState(),
                shot_action=f"Shot {n}.",
                outgoing_state=VisualState(location="The village", lighting="Overcast"),
                entity_names=["The village"],
                on_screen_entity_names=["The village"],
            )
            for n in range(1, scene_count + 1)
        ],
    )

    return job


def _service(llm: _ScriptedLLM, **kwargs) -> SceneDetailService:  # type: ignore[no-untyped-def]
    return SceneDetailService(llm_service=llm, **kwargs)  # type: ignore[arg-type]


# ------------------------------------------------------------------------- model


def test_a_detail_cleans_its_text() -> None:
    detail = SceneDetail(scene_number=1, text="  A  wide view.  ", source_hash="h")

    assert detail.text == "A wide view"


def test_a_detail_cannot_be_empty_or_huge() -> None:
    with pytest.raises(ValidationError):
        SceneDetail(scene_number=1, text="", source_hash="h")

    with pytest.raises(ValidationError):
        SceneDetail(scene_number=1, text="x" * 1201, source_hash="h")


def test_the_plan_returns_a_detail_only_while_its_source_is_unchanged() -> None:
    plan = SceneDetailPlan(
        details=[SceneDetail(scene_number=2, text="A wide view", source_hash="abc")]
    )

    assert plan.current_text_for(2, "abc") == "A wide view"
    assert plan.current_text_for(2, "changed") == ""
    assert plan.current_text_for(3, "abc") == ""
    assert plan.detail_for(2) is not None and plan.detail_for(9) is None


# --------------------------------------------------------------------- the source


def test_the_source_hash_follows_the_narration_the_shot_and_the_setting() -> None:
    job = _job()
    scene = job.scenes[0]
    shot = job.cinematic_shot_plan.shot_for_scene(1)  # type: ignore[union-attr]
    entry = job.visual_continuity_bible.entry_for_scene(1)  # type: ignore[union-attr]
    base = scene_detail_source_hash(scene=scene, shot=shot, continuity=entry)

    assert base == scene_detail_source_hash(scene=scene, shot=shot, continuity=entry)

    scene.narration = "A different line."
    assert scene_detail_source_hash(scene=scene, shot=shot, continuity=entry) != base

    scene.narration = "Narration 1."
    entry.outgoing_state.location = "The quarry"
    assert scene_detail_source_hash(scene=scene, shot=shot, continuity=entry) != base


def test_the_project_look_is_not_part_of_the_source() -> None:
    job = _job()
    service = _service(_ScriptedLLM([]))
    before = service.source_hash(job, job.scenes[0])

    job.project_look = ProjectLook(lighting="A new lighting word")

    assert service.source_hash(job, job.scenes[0]) == before


# ------------------------------------------------------------------ writing scenes


def test_every_live_scene_gets_a_detail_from_one_batched_call() -> None:
    llm = _ScriptedLLM(["\n---\n".join(_block(n) for n in (1, 2, 3))])
    job = _job()

    plan = _service(llm).draft(job)

    assert [d.scene_number for d in plan.details] == [1, 2, 3]
    assert len(llm.requests) == 1
    assert plan.details[0].text.startswith("A low, wide view across the village")


def test_scenes_are_sent_in_batches() -> None:
    llm = _ScriptedLLM(
        [
            "\n---\n".join(_block(n) for n in (1, 2)),
            "\n---\n".join(_block(n) for n in (3, 4)),
            _block(5),
        ]
    )
    job = _job(5)

    plan = _service(llm, batch_size=2).draft(job)

    assert len(llm.requests) == 3
    assert len(plan.details) == 5


def test_a_graphic_scene_is_not_written() -> None:
    job = _job()
    job.visual_continuity_bible.clip_entries[1].outgoing_state = VisualState(  # type: ignore[union-attr]
        location="Map overlay of the region"
    )
    job.visual_continuity_bible.clip_entries[1].incoming_state = VisualState(  # type: ignore[union-attr]
        location="Map overlay of the region"
    )
    llm = _ScriptedLLM([_block(1) + "\n---\n" + _block(3)])

    plan = _service(llm).draft(job)

    assert [d.scene_number for d in plan.details] == [1, 3]
    assert "SCENE 2" not in llm.requests[0].prompt


def test_a_scene_with_a_current_detail_is_kept_without_a_call() -> None:
    job = _job()
    service = _service(_ScriptedLLM([]))
    job.scene_detail_plan = SceneDetailPlan(
        details=[
            SceneDetail(
                scene_number=n, text=_LONG, source_hash=service.source_hash(job, s)
            )
            for n, s in ((1, job.scenes[0]), (2, job.scenes[1]), (3, job.scenes[2]))
        ]
    )
    llm = _ScriptedLLM([])

    plan = _service(llm).draft(job)

    assert llm.requests == []
    assert [d.scene_number for d in plan.details] == [1, 2, 3]


def test_a_scene_whose_inputs_changed_is_written_again_and_the_rest_kept() -> None:
    job = _job()
    service = _service(_ScriptedLLM([]))
    old = "An old description of a scene that has since changed " * 3
    job.scene_detail_plan = SceneDetailPlan(
        details=[
            SceneDetail(
                scene_number=n, text=_LONG, source_hash=service.source_hash(job, s)
            )
            for n, s in ((1, job.scenes[0]), (2, job.scenes[1]), (3, job.scenes[2]))
        ]
    )
    job.scenes[1].narration = "The narration was rewritten."
    llm = _ScriptedLLM([_block(2, "New: " + _LONG)])

    plan = _service(llm).draft(job)

    assert len(llm.requests) == 1
    assert (
        "SCENE 2" in llm.requests[0].prompt and "SCENE 1" not in llm.requests[0].prompt
    )
    assert [d.scene_number for d in plan.details] == [1, 2, 3]
    assert plan.detail_for(2).text.startswith("New:")  # type: ignore[union-attr]
    assert old not in [d.text for d in plan.details]


def test_a_failed_batch_loses_only_that_batch() -> None:
    llm = _ScriptedLLM([None, "\n---\n".join(_block(n) for n in (3, 4))])
    job = _job(4)

    plan = _service(llm, batch_size=2).draft(job)

    assert [d.scene_number for d in plan.details] == [3, 4]


def test_every_batch_failing_raises_a_plain_error() -> None:
    llm = _ScriptedLLM([None, None])

    with pytest.raises(RuntimeError, match="Writing scene details failed"):
        _service(llm, batch_size=2).draft(_job(4))


def test_a_detail_too_short_to_use_or_for_an_unknown_scene_is_dropped() -> None:
    llm = _ScriptedLLM(
        ["\n---\n".join([_block(1, "A view."), _block(2), _block(99), "garbage"])]
    )

    plan = _service(llm).draft(_job())

    assert [d.scene_number for d in plan.details] == [2]


def test_markdown_around_the_labels_is_read() -> None:
    reply = f"**SCENE:** 1\n**DETAIL:** {_LONG}"

    plan = _service(_ScriptedLLM([reply])).draft(_job(1))

    assert [d.scene_number for d in plan.details] == [1]


def test_the_prompt_carries_the_scene_the_shot_the_identity_and_the_rules() -> None:
    llm = _ScriptedLLM([_block(1)])
    job = _job(1)
    job.project_look = ProjectLook(lighting="Overcast", setting="Highland village")

    _service(llm).draft(job)

    prompt = llm.requests[0].prompt
    assert "Narration: Narration 1." in prompt
    assert "Camera: " in prompt
    # the shot plan's own action was invented upstream, so it is not sent (2026-10-29)
    assert "The captain surveys the horizon" not in prompt
    assert "On screen - The village: A hillside village of thatched huts." in prompt
    assert "setting: Highland village" in prompt
    assert "ONE line" in prompt and "never the words 'same'" in prompt


def test_a_project_with_no_shot_plan_cannot_be_written() -> None:
    job = _job()
    job.cinematic_shot_plan = None

    with pytest.raises(ValueError, match="shot plan"):
        _service(_ScriptedLLM([])).draft(job)


def test_scenes_needing_detail_lists_the_live_scenes_without_a_current_one() -> None:
    job = _job()
    service = _service(_ScriptedLLM([]))
    assert [s.scene_number for s in service.scenes_needing_detail(job)] == [1, 2, 3]

    job.scene_detail_plan = SceneDetailPlan(
        details=[
            SceneDetail(
                scene_number=1,
                text=_LONG,
                source_hash=service.source_hash(job, job.scenes[0]),
            )
        ]
    )

    assert [s.scene_number for s in service.scenes_needing_detail(job)] == [2, 3]


# --------------------------------------------------------------- identity details


def _identity_job() -> VideoJob:
    job = _job()
    bible = job.visual_continuity_bible
    assert bible is not None
    bible.identities = [
        CanonicalEntityIdentity(
            entity_type=CanonicalEntityType.LOCATION,
            name="Lake Nyos",
            canonical_description="A crater lake.",
        ),
        CanonicalEntityIdentity(
            entity_type=CanonicalEntityType.LOCATION,
            name="The village",
            canonical_description="A hillside village of thatched huts.",
            is_manual=True,
        ),
        CanonicalEntityIdentity(
            entity_type=CanonicalEntityType.PERSON,
            name="Elder",
            canonical_description="x" * THIN_BELOW_CHARACTERS,
        ),
        CanonicalEntityIdentity(
            entity_type=CanonicalEntityType.LOCATION,
            name="Never shown",
            canonical_description="A cave.",
        ),
    ]
    for entry in bible.clip_entries:
        entry.on_screen_entity_names = ["Lake Nyos", "The village", "Elder"]

    return job


def _identity_service(llm: _ScriptedLLM) -> IdentityDetailService:
    return IdentityDetailService(llm_service=llm)  # type: ignore[arg-type]


def test_only_generated_short_descriptions_that_appear_on_screen_are_thin() -> None:
    thin = IdentityDetailService.thin_identities(_identity_job())

    assert [i.name for i in thin] == ["Lake Nyos"]  # not manual, not long, not unseen


def test_a_thin_description_is_expanded_and_the_rest_left_alone() -> None:
    job = _identity_job()
    reply = f"NAME: Lake Nyos\nDESCRIPTION: {_LONG}"
    llm = _ScriptedLLM([reply])

    expanded = _identity_service(llm).enrich(job)

    by_name = {i.name: i for i in job.visual_continuity_bible.identities}  # type: ignore[union-attr]
    assert expanded == ["Lake Nyos"]
    assert by_name["Lake Nyos"].canonical_description.startswith("A low, wide view")
    assert by_name["The village"].canonical_description == (
        "A hillside village of thatched huts."
    )
    assert by_name["Never shown"].canonical_description == "A cave."
    assert "CURRENT DESCRIPTION: A crater lake." in llm.requests[0].prompt


def test_nothing_is_called_when_nothing_is_thin() -> None:
    job = _identity_job()
    job.visual_continuity_bible.identities[0].canonical_description = "y" * 300  # type: ignore[union-attr]
    llm = _ScriptedLLM([])

    assert _identity_service(llm).enrich(job) == []
    assert llm.requests == []


def test_an_answer_that_adds_nothing_is_ignored() -> None:
    job = _identity_job()
    llm = _ScriptedLLM(
        [
            "NAME: Lake Nyos\nDESCRIPTION: A lake.\n---\nNAME: Ghost\nDESCRIPTION: "
            + _LONG
        ]
    )

    assert _identity_service(llm).enrich(job) == []
    assert job.visual_continuity_bible.identities[0].canonical_description == (  # type: ignore[union-attr]
        "A crater lake."
    )


def test_a_none_answer_changes_nothing() -> None:
    job = _identity_job()

    assert _identity_service(_ScriptedLLM(["NONE"])).enrich(job) == []


def test_a_failing_call_raises_a_plain_error() -> None:
    with pytest.raises(RuntimeError, match="Expanding the descriptions failed"):
        _identity_service(_ScriptedLLM([None])).enrich(_identity_job())


def test_a_very_long_expansion_is_cut_at_a_word_boundary() -> None:
    reply = "NAME: Lake Nyos\nDESCRIPTION: " + "word " * 400
    job = _identity_job()

    _identity_service(_ScriptedLLM([reply])).enrich(job)

    text = job.visual_continuity_bible.identities[0].canonical_description  # type: ignore[union-attr]
    assert 160 < len(text) <= 901


# ------------------------------------------------- the compiler uses a current detail


def _compile_with(plan: SceneDetailPlan | None, *, sub_clips: bool = False):  # type: ignore[no-untyped-def]
    from src.services.cinematic_prompt_compilation_service import (
        CinematicPromptCompilationService,
    )
    from tests.test_cinematic_prompt_compilation_service import _bible, _scene

    service = CinematicPromptCompilationService()
    shots = _shot_plan()
    bible = _bible()
    common = dict(
        shot_plan=shots,
        visual_continuity_bible=bible,
        production_semantic_brief=None,
        script_lock_hash="hash123",
        scene_detail_plan=plan,
    )

    if sub_clips:
        return [
            p.prompt_text
            for p in service.compile_sub_clip_prompts(
                scene=_scene(1), sub_clip_durations=[6.0, 6.0], **common  # type: ignore[arg-type]
            )
        ]

    package = service.compile(scenes=[_scene(1)], **common)  # type: ignore[arg-type]
    prompt = package.prompt_for_scene(1)
    assert prompt is not None

    return prompt.prompt_text


def _plan_for_scene_one(text: str = _LONG, *, hash_override: str | None = None):  # type: ignore[no-untyped-def]
    from tests.test_cinematic_prompt_compilation_service import _bible, _scene

    shots, bible = _shot_plan(), _bible()
    source = hash_override or scene_detail_source_hash(
        scene=_scene(1),
        shot=shots.shot_for_scene(1),
        continuity=bible.entry_for_scene(1),
    )

    return SceneDetailPlan(
        details=[SceneDetail(scene_number=1, text=text, source_hash=source)]
    )


def test_a_current_detail_is_in_the_prompt_before_the_camera_line() -> None:
    text = _compile_with(_plan_for_scene_one())

    assert "Scene detail: A low, wide view across the village" in text
    assert (
        text.index("Identity:")
        < text.index("Scene detail:")
        < text.index("Lens/camera:")
    )


def test_a_stale_detail_is_left_out() -> None:
    text = _compile_with(_plan_for_scene_one(hash_override="not-the-current-source"))

    assert "Scene detail:" not in text


def test_no_plan_means_no_detail_sentence() -> None:
    assert "Scene detail:" not in _compile_with(None)


def test_every_sub_clip_of_a_split_scene_carries_the_detail() -> None:
    texts = _compile_with(_plan_for_scene_one(), sub_clips=True)

    assert len(texts) == 2
    assert all("Scene detail: A low, wide view" in t for t in texts)


def test_the_detail_makes_a_prompt_long_enough_for_the_completeness_check() -> None:
    from src.services.prompt_completeness_service import (
        MIN_LIVE_PROMPT_CHARACTERS,
        check_prompt_text,
    )

    thin = _compile_with(None)
    detailed = _compile_with(_plan_for_scene_one(_LONG * 2))

    assert len(detailed) > len(thin) + len(_LONG)
    assert len(detailed) >= MIN_LIVE_PROMPT_CHARACTERS
    assert not [f for f in check_prompt_text(detailed) if f.code.value == "too_short"]


# ---------------------------------------------------------------------- the pipeline


def _pipeline(replies: list[str | None], *, identity_replies: list[str | None] | None = None):  # type: ignore[no-untyped-def]
    from src.services.cinematic_prompt_compilation_service import (
        CinematicPromptCompilationService,
    )
    from src.services.content_intelligence_pipeline import ContentIntelligencePipeline

    pipeline = ContentIntelligencePipeline.__new__(ContentIntelligencePipeline)
    pipeline.scene_detail_service = SceneDetailService(
        llm_service=_ScriptedLLM(replies)  # type: ignore[arg-type]
    )
    pipeline.identity_detail_service = IdentityDetailService(
        llm_service=_ScriptedLLM(identity_replies or [])  # type: ignore[arg-type]
    )
    pipeline.cinematic_prompt_compilation_service = CinematicPromptCompilationService()

    class _Gate:
        def record_event(self, **kwargs):  # type: ignore[no-untyped-def]
            return None

    pipeline.approval_gate_service = _Gate()  # type: ignore[assignment]

    return pipeline


def test_the_stage_stores_the_plan_on_the_project() -> None:
    job = _job(2)
    pipeline = _pipeline(["\n---\n".join(_block(n) for n in (1, 2))])

    pipeline.run_scene_detail(job)

    assert job.scene_detail_plan is not None
    assert [d.scene_number for d in job.scene_detail_plan.details] == [1, 2]


def test_a_failing_stage_raises_but_the_unattended_wrapper_does_not() -> None:
    job = _job(2)

    with pytest.raises(RuntimeError, match="Writing scene details failed"):
        _pipeline([None]).run_scene_detail(job)

    assert job.scene_detail_plan is None  # still None, so a later run tries again

    result = _pipeline([None])._scene_detail_best_effort(job)  # noqa: SLF001

    assert result is job
    assert job.scene_detail_plan is None


def test_the_identity_stage_expands_a_thin_description() -> None:
    job = _identity_job()
    pipeline = _pipeline(
        [], identity_replies=[f"NAME: Lake Nyos\nDESCRIPTION: {_LONG}"]
    )

    pipeline.run_identity_detail(job)

    lake = next(
        i
        for i in job.visual_continuity_bible.identities  # type: ignore[union-attr]
        if i.name == "Lake Nyos"
    )
    assert lake.canonical_description.startswith("A low, wide view")


def test_a_project_saved_before_the_plan_existed_loads_without_one() -> None:
    data = _job(0).model_dump(mode="json")
    data.pop("scene_detail_plan")

    assert VideoJob.model_validate(data).scene_detail_plan is None


def test_the_plan_survives_saving_the_project() -> None:
    job = _job(0)
    job.scene_detail_plan = SceneDetailPlan(
        details=[SceneDetail(scene_number=1, text=_LONG, source_hash="h")]
    )

    reloaded = VideoJob.model_validate_json(job.model_dump_json())

    assert reloaded.scene_detail_plan is not None
    assert reloaded.scene_detail_plan.detail_for(1) is not None


# ---------------------------------------------------------------------------- the GUI

from tests.test_suggestions import (  # noqa: E402
    qapp as qapp,  # noqa: PLC0414 - fixture
)


def test_the_prompts_section_offers_the_detail_button_and_it_works(qapp) -> None:  # type: ignore[no-untyped-def]
    from PySide6.QtWidgets import QVBoxLayout, QWidget

    from src.models.cinematic_prompt import (
        CinematicPromptPackage,
        ResolvedCinematicPrompt,
    )
    from tests.test_suggestions import _studio, _texts

    view, studio_job, errors = _studio(_job(2))
    studio_job.cinematic_shot_plan = _shot_plan()
    studio_job.cinematic_prompt_package = CinematicPromptPackage(
        script_lock_hash="hash123",
        prompts=[
            ResolvedCinematicPrompt(
                scene_number=1, script_lock_hash="hash123", prompt_text="x"
            )
        ],
    )
    holder = QWidget()
    layout = QVBoxLayout(holder)

    view._render_cinematic_prompt_section(layout, studio_job)  # noqa: SLF001

    assert "Write detailed scene text" in _texts(holder)

    class _Pipeline:
        def run_scene_detail(self, job):  # type: ignore[no-untyped-def]
            job.scene_detail_plan = SceneDetailPlan(
                details=[SceneDetail(scene_number=1, text=_LONG, source_hash="h")]
            )

            return job

    view._content_intelligence_pipeline = _Pipeline()  # type: ignore[assignment]  # noqa: SLF001

    view._handle_write_scene_details()  # noqa: SLF001

    assert errors == []
    assert studio_job.scene_detail_plan is not None


def test_the_detail_button_is_offered_before_the_first_compile_too(qapp) -> None:  # type: ignore[no-untyped-def]
    """Live, 2026-10-10: the button showed only after prompts existed, so the first compile
    could not carry the detail. It is offered next to "Compile cinematic prompts"."""

    from PySide6.QtWidgets import QVBoxLayout, QWidget

    from tests.test_suggestions import _studio, _texts

    view, studio_job, _errors = _studio(_job(2))
    studio_job.cinematic_shot_plan = _shot_plan()
    studio_job.cinematic_prompt_package = None
    holder = QWidget()
    layout = QVBoxLayout(holder)

    view._render_cinematic_prompt_section(layout, studio_job)  # noqa: SLF001

    texts = _texts(holder)
    assert "Compile cinematic prompts" in texts
    assert "Write detailed scene text" in texts


def test_the_prompt_asks_for_one_stated_place_and_era_per_scene() -> None:
    """Live, 2026-10-10 (Haunted wife): the style sheet named an Egyptian past AND a
    present-day museum frame, and a papyrus close-up was generated inside a modern museum.
    The writer must pick the one setting the scene is in and say it."""

    job = _job(2)
    job.cinematic_shot_plan = _shot_plan()

    prompt = SceneDetailService._build_prompt(job, job.scenes[:1])  # noqa: SLF001

    assert "which ONE of them this scene is in" in prompt
    assert "the place and the era" in prompt
    assert "belong to the other one" in prompt


def test_detail_written_before_the_setting_rule_counts_as_stale() -> None:
    from src.services import scene_detail_source as source

    job = _job(2)
    job.cinematic_shot_plan = _shot_plan()
    scene = job.scenes[0]
    kwargs = {"scene": scene, "shot": None, "continuity": None}

    current = source.scene_detail_source_hash(**kwargs)  # type: ignore[arg-type]
    original = source.DETAIL_WRITING_REVISION
    try:
        source.DETAIL_WRITING_REVISION = original + 1
        assert source.scene_detail_source_hash(**kwargs) != current  # type: ignore[arg-type]
    finally:
        source.DETAIL_WRITING_REVISION = original


def test_the_prompt_asks_for_who_does_what_first_and_light_and_camera_last() -> None:
    """2026-10-24 (Radium): the paragraph was mostly light, textures, camera and mood, so a
    scene about "five painters sued" showed five still silhouettes and "researchers examined the
    plant" showed a table of tools with no researcher. The writer is told the order: place, who
    or what is in the frame, what they do and how beat by beat, and only then two short sentences
    of light, camera and sound."""

    job = _job(2)
    job.cinematic_shot_plan = _shot_plan()

    prompt = SceneDetailService._build_prompt(job, job.scenes[:1])  # noqa: SLF001

    assert "WHO or WHAT is in the shot" in prompt
    assert "what the subject DOES in the first window and HOW" in prompt
    assert "in the order it happens" in prompt
    assert "at most TWO short sentences: the light, the camera and the sound" in prompt
    assert "The narration's own subject must be visible" in prompt
    # (2026-11-17: the form is now SETTING, one BEAT line per planned beat, CLOSING)
    assert prompt.index("BEAT 1:") < prompt.index("CLOSING:")
    assert prompt.index("SETTING:") < prompt.index("BEAT 1:")
    # the old atmosphere-first wording is gone
    assert "foreground, middle and background" not in prompt


def test_text_written_with_the_old_atmosphere_first_instruction_is_rewritten() -> None:
    """The writing revision moved to 3 with the action-first instruction, so a detail written
    before it is no longer current and the button writes it again."""

    from src.services import scene_detail_source as source

    assert source.DETAIL_WRITING_REVISION >= 3


def test_the_prompt_carries_the_neighbouring_beats_and_the_name_only_rule() -> None:
    llm = _ScriptedLLM([_block(2)])
    job = _job(3)

    _service(llm).draft(job)

    prompt = llm.requests[0].prompt
    assert "Beat before: Narration 1." in prompt
    assert "Beat after: Narration 3." in prompt
    assert (
        "Never name a city, country or year the narration and style brief do not"
        in prompt
    )


def test_the_prompt_never_dates_a_room_and_keeps_map_writing_unreadable() -> None:
    """Live, 2026-10-29: "a dim chart room of the 1840s" and "the word DESERT in pale capitals"."""

    llm = _ScriptedLLM([_block(1)])

    _service(llm).draft(_job(1))

    prompt = llm.requests[0].prompt
    assert "never date it" in prompt
    assert "never say a label is legible or in capitals" in prompt
    assert "no legible words or lettering" in prompt


def test_the_prompt_allows_only_the_one_small_prop_the_scene_visual_names() -> None:
    llm = _ScriptedLLM([_block(1)])

    _service(llm).draft(_job(1))

    prompt = llm.requests[0].prompt
    assert "names ONE small prop" in prompt
    assert "add no other" in prompt


def test_the_prompt_demands_one_visible_action_not_only_ambient_motion() -> None:
    # Live, 2026-11-17 (Richard 3, scene 2): a candle flickered and a robe breathed, and the clip looked like a
    # still painting. The writer must ask for an action the subject performs.
    llm = _ScriptedLLM([_block(1)])

    _service(llm).draft(_job(1))

    prompt = llm.requests[0].prompt
    assert "ONE clear action of that subject" in prompt
    assert "never count as it" in prompt
    assert "start pose and a different end pose" in prompt
    assert "Never write that the frame freezes" in prompt
    assert "how the framing ENDS" in prompt
    assert llm.requests[0].prompt_version == "scene_detail_prompt_v1.8.0"


# ------------------------------------------- the description split across the beats (2026-11-17)


_SETTING = (
    "In a candlelit chamber of the Tower of London, in 1483, Richard, a lean man in a dark cap "
    "and heavy robe, stands at a long table with a plain crown on a cushion beside his hand"
)
_BEAT_1 = "the camera pushes in over the table until his shoulders fill the frame"
_BEAT_2 = "he lifts the crown from the cushion and turns it slowly in both hands"
_CLOSING = (
    "Sepia low-key light with a flickering candle pool, shot at eye level on 50mm"
)


def _job_with_beats() -> VideoJob:
    from src.models.shot_planning import TemporalActionBeat

    job = _job(2)
    assert job.cinematic_shot_plan is not None
    job.cinematic_shot_plan.shots[0].temporal_action_beats = [
        TemporalActionBeat(
            start_offset_seconds=0.0,
            end_offset_seconds=2.0,
            description="the push begins",
        ),
        TemporalActionBeat(
            start_offset_seconds=2.0,
            end_offset_seconds=8.0,
            description="his hand lifts it",
        ),
    ]

    return job


def _split_reply(number: int, *, beats: tuple[str, ...] = (_BEAT_1, _BEAT_2)) -> str:
    lines = [f"SCENE: {number}", f"SETTING: {_SETTING}"]
    lines += [f"BEAT {index}: {text}" for index, text in enumerate(beats, start=1)]
    lines.append(f"CLOSING: {_CLOSING}")

    return "\n".join(lines)


def test_the_prompt_tells_the_writer_how_many_beats_each_scene_has_and_their_windows() -> (
    None
):
    job = _job_with_beats()

    prompt = SceneDetailService._build_prompt(job, job.scenes)  # noqa: SLF001

    assert "Beats to write: 2 - BEAT 1 is seconds 0-2" in prompt
    assert "BEAT 2 is seconds 2-8" in prompt
    assert "the plan's own note, a hint only" in prompt
    # the second scene's shot has no shot plan beats: it gets the single paragraph
    assert "Beats to write: none - write the single DETAIL paragraph." in prompt


def test_a_reply_with_a_setting_every_beat_and_a_closing_is_kept_in_split_form() -> (
    None
):
    job = _job_with_beats()

    plan = _service(_ScriptedLLM([_split_reply(1) + "\n---\n" + _block(2)])).draft(job)

    first = plan.detail_for(1)
    assert first is not None and first.is_structured
    assert first.setting == _SETTING
    assert first.beats == [_BEAT_1, _BEAT_2]
    assert first.closing == _CLOSING
    # `text` is still the whole description in one piece
    assert first.text == f"{_SETTING} {_BEAT_1} {_BEAT_2} {_CLOSING}"
    # a scene with no planned beats keeps the one-paragraph form
    second = plan.detail_for(2)
    assert second is not None and not second.is_structured


def test_a_beat_that_repeats_its_time_window_has_the_window_removed() -> None:
    job = _job_with_beats()
    reply = _split_reply(1, beats=(f"[0-2s] {_BEAT_1}", f"[2-8s] {_BEAT_2}"))

    plan = _service(_ScriptedLLM([reply + "\n---\n" + _block(2)])).draft(job)

    first = plan.detail_for(1)
    assert first is not None and first.beats == [_BEAT_1, _BEAT_2]


def test_a_reply_missing_a_beat_is_not_used_for_that_scene() -> None:
    # a partial set would put one beat's text on the other beat
    job = _job_with_beats()

    plan = _service(
        _ScriptedLLM([_split_reply(1, beats=(_BEAT_1,)) + "\n---\n" + _block(2)])
    ).draft(job)

    assert plan.detail_for(1) is None
    assert plan.detail_for(2) is not None


def test_a_reply_missing_a_beat_still_uses_a_single_paragraph_when_it_gave_one() -> (
    None
):
    job = _job_with_beats()
    reply = f"SCENE: 1\nSETTING: {_SETTING}\nBEAT 1: {_BEAT_1}\nDETAIL: {_LONG}"

    plan = _service(_ScriptedLLM([reply + "\n---\n" + _block(2)])).draft(job)

    first = plan.detail_for(1)
    assert first is not None and not first.is_structured
    assert first.text == _LONG.rstrip(".")


def test_a_split_detail_is_stale_when_the_shot_gets_a_different_number_of_beats() -> (
    None
):
    from src.models.shot_planning import TemporalActionBeat

    job = _job_with_beats()
    scene = job.scenes[0]
    service = _service(_ScriptedLLM([]))
    before = service.source_hash(job, scene)

    assert job.cinematic_shot_plan is not None
    job.cinematic_shot_plan.shots[0].temporal_action_beats.append(
        TemporalActionBeat(
            start_offset_seconds=6.0, end_offset_seconds=8.0, description="a third beat"
        )
    )

    assert service.source_hash(job, scene) != before


def test_the_split_detail_models_clean_their_parts_and_refuse_empty_or_huge_beats() -> (
    None
):
    detail = SceneDetail(
        scene_number=1,
        text="A whole description",
        source_hash="h",
        setting="  A room.  ",
        beats=["he walks; she waits.", "  the door opens  "],
        closing="Dim light.",
    )

    assert detail.setting == "A room"
    assert detail.beats == ["he walks, she waits", "the door opens"]
    assert detail.is_structured
    with pytest.raises(ValidationError):
        SceneDetail(scene_number=1, text="x", source_hash="h", beats=[" "])
    with pytest.raises(ValidationError):
        SceneDetail(scene_number=1, text="x", source_hash="h", beats=["x" * 301])


def test_a_detail_saved_before_the_split_form_has_no_parts() -> None:
    detail = SceneDetail.model_validate(
        {"scene_number": 1, "text": "An old paragraph", "source_hash": "h"}
    )

    assert not detail.is_structured
    assert detail.beats == [] and detail.setting == "" and detail.closing == ""
    plan = SceneDetailPlan(details=[detail])
    assert plan.current_for(1, "h") is detail
    assert plan.current_for(1, "other") is None
