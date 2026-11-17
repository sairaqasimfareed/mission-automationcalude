"""The "None" reference mode (2026-11-17): a project that does not use characters and places. Live: Richard 3,
where the operator uploads a picture to each clip by hand and the place "The courtroom", marked on scenes in a
monastery room, a night chamber and a stair passage, put its long description into those prompts. In None mode no
description of a character or place goes into a prompt, no picture of one is attached and the app takes no
reference frame itself - only the pictures uploaded to a clip are sent. Nothing is deleted.
"""

from __future__ import annotations

from pathlib import Path

from src.models.reference_mode import ReferenceMode
from src.services.cinematic_prompt_compilation_service import (
    CinematicPromptCompilationService,
)
from src.services.identity_use import bible_in_use
from src.services.reference_picture_service import automatic_references_enabled
from src.services.scene_detail_service import SceneDetailService
from src.services.scene_reference_override import UPLOAD_LABEL
from tests.test_reference_modes import _generate, _job_with_reference
from tests.test_scene_detail import _job as detail_job
from tests.test_scene_reference import _real_picture
from tests.test_scene_reference import _service as _reference_service

# ------------------------------------------------------------------------------- the view of the bible


def test_the_whole_bible_is_used_in_automatic_and_manual_mode() -> None:
    for mode in (ReferenceMode.AUTO, ReferenceMode.MANUAL):
        job = detail_job(2)
        job.reference_mode = mode

        assert bible_in_use(job) is job.visual_continuity_bible


def test_in_none_mode_the_bible_has_no_characters_or_places_but_is_not_changed() -> (
    None
):
    job = detail_job(2)
    job.reference_mode = ReferenceMode.NONE
    original = job.visual_continuity_bible
    assert original is not None
    before = original.model_dump()

    view = bible_in_use(job)

    assert view is not None and view is not original
    assert view.identities == []
    assert all(
        not entry.entity_names and not entry.on_screen_entity_names
        for entry in view.clip_entries
    )
    # the place a scene is set in is a fact about the scene and stays
    assert view.clip_entries[0].outgoing_state.location == "The village"
    # nothing was deleted: switching back restores everything
    assert original.model_dump() == before
    assert original.identities and original.clip_entries[0].on_screen_entity_names


def test_a_job_without_a_bible_has_none_in_every_mode() -> None:
    job = detail_job(1)
    job.visual_continuity_bible = None
    job.reference_mode = ReferenceMode.NONE

    assert bible_in_use(job) is None


def test_only_automatic_mode_takes_reference_frames_by_itself() -> None:
    job = detail_job(1)

    for mode, expected in (
        (ReferenceMode.AUTO, True),
        (ReferenceMode.MANUAL, False),
        (ReferenceMode.NONE, False),
    ):
        job.reference_mode = mode

        assert automatic_references_enabled(job) is expected


# --------------------------------------------------------------------------------- the prompts


def _compiled(job) -> str:  # type: ignore[no-untyped-def]
    package = CinematicPromptCompilationService().compile(
        scenes=job.scenes[:1],
        shot_plan=job.cinematic_shot_plan,
        visual_continuity_bible=bible_in_use(job),
        production_semantic_brief=None,
        script_lock_hash="hash123",
    )
    prompt = package.prompt_for_scene(1)
    assert prompt is not None

    return prompt.prompt_text


def test_a_places_description_is_in_the_prompt_unless_the_mode_is_none() -> None:
    job = detail_job(2)

    assert "A hillside village of thatched huts" in _compiled(job)

    job.reference_mode = ReferenceMode.NONE
    text = _compiled(job)

    assert "A hillside village of thatched huts" not in text
    assert "Identity: no recurring identity present" in text


def test_the_scene_writer_is_not_given_the_places_description_in_none_mode() -> None:
    job = detail_job(2)
    with_places = SceneDetailService._build_prompt(job, job.scenes[:1])  # noqa: SLF001

    job.reference_mode = ReferenceMode.NONE
    without = SceneDetailService._build_prompt(job, job.scenes[:1])  # noqa: SLF001

    assert "On screen - The village: A hillside village of thatched huts" in with_places
    assert "On screen -" not in without
    assert "A hillside village of thatched huts" not in without


def test_a_written_scene_description_is_stale_when_the_mode_changes() -> None:
    job = detail_job(2)
    service = SceneDetailService(llm_service=None)  # type: ignore[arg-type]
    scene = job.scenes[0]
    automatic = service.source_hash(job, scene)

    job.reference_mode = ReferenceMode.NONE

    assert service.source_hash(job, scene) != automatic

    job.reference_mode = ReferenceMode.MANUAL

    assert service.source_hash(job, scene) == automatic


# ---------------------------------------------------------------------------------- the pictures


def test_none_mode_attaches_no_picture_of_a_character_or_place(tmp_path: Path) -> None:
    job = _job_with_reference(tmp_path, mode=ReferenceMode.NONE, operator=True)

    request = _generate(tmp_path, job)

    assert request.reference_assets == []


def test_none_mode_still_sends_the_pictures_uploaded_to_the_clip(
    tmp_path: Path,
) -> None:
    job = _job_with_reference(tmp_path, mode=ReferenceMode.NONE, operator=True)
    _reference_service(tmp_path).add_uploaded_reference(
        job, 2, _real_picture(tmp_path, "mine.png", 70)
    )

    request = _generate(tmp_path, job)

    assert [asset.identity_name for asset in request.reference_assets] == [UPLOAD_LABEL]


def test_manual_mode_with_the_same_job_still_attaches_the_characters_picture(
    tmp_path: Path,
) -> None:
    # the difference between Manual (the operator's pictures for characters and places are used) and None
    job = _job_with_reference(tmp_path, mode=ReferenceMode.MANUAL, operator=True)

    request = _generate(tmp_path, job)

    assert len(request.reference_assets) == 1


# ------------------------------------------------------------------ characters only (2026-11-17)


def _job_with_a_person_and_a_place():  # type: ignore[no-untyped-def]
    from src.models.visual_continuity import (
        CanonicalEntityIdentity,
        CanonicalEntityType,
    )

    job = detail_job(2)
    bible = job.visual_continuity_bible
    assert bible is not None
    bible.identities.append(
        CanonicalEntityIdentity(
            entity_type=CanonicalEntityType.PERSON,
            name="The Judge",
            canonical_description="A stern woman in black robes with silver hair.",
        )
    )

    for entry in bible.clip_entries:
        entry.entity_names.append("The Judge")
        entry.on_screen_entity_names.append("The Judge")

    return job


def test_characters_only_keeps_the_people_and_drops_the_places() -> None:
    from src.services.identity_use import identity_scope

    job = _job_with_a_person_and_a_place()
    job.reference_mode = ReferenceMode.CHARACTERS_ONLY

    view = bible_in_use(job)

    assert view is not None
    assert [i.name for i in view.identities] == ["The Judge"]
    assert all(
        entry.entity_names == ["The Judge"]
        and entry.on_screen_entity_names == ["The Judge"]
        for entry in view.clip_entries
    )
    # nothing was deleted
    original = job.visual_continuity_bible
    assert original is not None and len(original.identities) == 2
    assert [
        identity_scope(mode)
        for mode in (
            ReferenceMode.AUTO,
            ReferenceMode.MANUAL,
            ReferenceMode.CHARACTERS_ONLY,
            ReferenceMode.NONE,
        )
    ] == ["all", "all", "characters", "none"]


def test_characters_only_prompts_keep_the_person_and_lose_the_place() -> None:
    job = _job_with_a_person_and_a_place()
    job.reference_mode = ReferenceMode.CHARACTERS_ONLY

    text = _compiled(job)

    assert "A stern woman in black robes with silver hair" in text
    assert "A hillside village of thatched huts" not in text

    job.reference_mode = ReferenceMode.NONE
    assert "A stern woman" not in _compiled(job)


def test_characters_only_scene_writer_is_told_the_person_but_not_the_place() -> None:
    job = _job_with_a_person_and_a_place()
    job.reference_mode = ReferenceMode.CHARACTERS_ONLY

    prompt = SceneDetailService._build_prompt(job, job.scenes[:1])  # noqa: SLF001

    assert "On screen - The Judge: A stern woman in black robes" in prompt
    assert "A hillside village of thatched huts" not in prompt


def test_characters_only_takes_no_reference_frame_by_itself_and_changes_the_hash_once() -> (
    None
):
    job = _job_with_a_person_and_a_place()
    service = SceneDetailService(llm_service=None)  # type: ignore[arg-type]
    scene = job.scenes[0]
    automatic = service.source_hash(job, scene)

    job.reference_mode = ReferenceMode.CHARACTERS_ONLY

    assert automatic_references_enabled(job) is False
    assert service.source_hash(job, scene) != automatic
