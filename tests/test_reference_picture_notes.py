"""Named reference pictures (2026-11-17): the prompt says which picture shows what, links the beat that is about a
picture, and warns about a picture the prompt never mentions. Live: Richard 3 clips 7 and 8.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from src.models.scene import Scene
from src.services.reference_picture_notes import (
    MAX_PICTURE_LABEL_CHARACTERS,
    PictureNote,
    picture_notes,
    picture_warnings,
    with_picture_notes,
)
from src.services.scene_reference_override import UploadedReference
from tests.test_scene_reference import (
    _job,
    _real_picture,
    _scene_of,
    _service,
)

_PROMPT = (
    "Visual style for the whole video - art style: Hand-inked anime illustration. "
    "Identity: no recurring identity present. "
    "Shot progression: [0-2s] carts roll past the boy standing in the crowded lane; "
    "[2-4s] the camera rises past the rooftops; "
    "[4-8s] the camera settles on the old man's hands turning the pages of the bound book. "
    "Composition: Tall vertical frame. Lens/camera: 24mm. Duration: 8 seconds. Do not show any text."
)


def _upload(asset_id: str, checksum: str) -> UploadedReference:
    return UploadedReference(asset_id=asset_id, source_path="x.png", checksum=checksum)


def _scene(**labels: str) -> Scene:
    scene = Scene(
        scene_number=7,
        title="S7",
        narration="N.",
        visual_prompt="V.",
        estimated_duration_seconds=8,
    )
    scene.extra_reference_asset_ids = list(labels)
    scene.extra_reference_labels = dict(labels)

    return scene


# -------------------------------------------------------------------- which picture is which


def test_a_named_picture_is_numbered_by_its_place_among_the_attached_pictures() -> None:
    scene = _scene(a1="the lane", a2="the old man's hands")
    uploads = [_upload("a1", "c1"), _upload("a2", "c2")]

    # an automatic reference (c0) was attached first, then the two uploads
    notes = picture_notes(scene, uploads, ["c0", "c1", "c2"])

    assert notes == [PictureNote(2, "the lane"), PictureNote(3, "the old man's hands")]


def test_an_unnamed_or_non_uploaded_picture_gets_no_note() -> None:
    scene = _scene(a1="the lane")
    scene.extra_reference_asset_ids.append("a2")  # uploaded but never named
    uploads = [_upload("a1", "c1"), _upload("a2", "c2")]

    assert picture_notes(scene, uploads, ["c9", "c1", "c2"]) == [
        PictureNote(2, "the lane")
    ]
    assert picture_notes(_scene(), [], ["c1"]) == []


# ------------------------------------------------------------------------- the prompt


def test_each_beat_is_told_to_use_the_picture_that_it_is_about() -> None:
    notes = [PictureNote(1, "the crowded lane"), PictureNote(2, "the old man's hands")]

    text = with_picture_notes(_PROMPT, notes)

    assert "[0-2s] use reference image 1: carts roll past the boy" in text
    assert (
        "[4-8s] use reference image 2: the camera settles on the old man's hands"
        in text
    )
    assert "[2-4s] the camera rises" in text  # a beat about neither is left alone
    assert (
        "Reference image 1 shows the crowded lane; reference image 2 shows the old man's hands."
        in text
    )
    # the sentence sits before the duration statement, which the submit step rewrites later
    assert text.index("Reference image 1 shows") < text.index("Duration: 8 seconds")


def test_the_notes_are_added_only_once() -> None:
    notes = [PictureNote(1, "the crowded lane"), PictureNote(2, "the old man's hands")]
    once = with_picture_notes(_PROMPT, notes)

    assert with_picture_notes(once, notes) == once


def test_a_prompt_with_no_notes_is_unchanged() -> None:
    assert with_picture_notes(_PROMPT, []) == _PROMPT


def test_a_picture_that_matches_no_beat_is_still_named_but_no_beat_is_linked() -> None:
    text = with_picture_notes(_PROMPT, [PictureNote(1, "a red dragon")])

    assert "use reference image" not in text
    assert "Reference image 1 shows a red dragon." in text


def test_a_prompt_without_a_shot_progression_still_gets_the_sentence() -> None:
    text = with_picture_notes(
        "Action progression: a boy waits. Duration: 4 seconds.",
        [PictureNote(1, "the boy")],
    )

    assert text == (
        "Action progression: a boy waits. Reference image 1 shows the boy. "
        "Duration: 4 seconds."
    )


# ------------------------------------------------------------------------- the warnings


def test_a_picture_the_prompt_never_mentions_is_warned_about() -> None:
    # Live, 2026-11-17: a hooded figure appeared in a clip about a book.
    scene = _scene(a1="the bound book", a2="hooded figure writing")
    uploads = [_upload("a1", "c1"), _upload("a2", "c2")]

    warnings = picture_warnings(scene, uploads, _PROMPT)

    assert len(warnings) == 1
    assert "'hooded figure writing'" in warnings[0]
    assert "not mentioned" in warnings[0]


def test_no_warning_when_every_named_picture_is_in_the_prompt() -> None:
    scene = _scene(a1="the lane", a2="the old man's hands")
    uploads = [_upload("a1", "c1"), _upload("a2", "c2")]

    assert picture_warnings(scene, uploads, _PROMPT) == []


def test_with_several_pictures_an_unnamed_one_is_warned_about_but_a_single_one_is_not() -> (
    None
):
    scene = _scene(a1="the lane")
    scene.extra_reference_asset_ids.append("a2")

    two = picture_warnings(scene, [_upload("a1", "c1"), _upload("a2", "c2")], _PROMPT)
    one = picture_warnings(_scene(), [_upload("a2", "c2")], _PROMPT)

    assert len(two) == 1 and "Uploaded picture 2 has no name" in two[0]
    assert one == []


def test_without_a_compiled_prompt_there_is_nothing_to_compare_against() -> None:
    scene = _scene(a1="hooded figure")

    assert picture_warnings(scene, [_upload("a1", "c1")], None) == []


# ----------------------------------------------------- naming through the scene service


def test_a_picture_can_be_named_and_the_name_is_cleaned(tmp_path: Path) -> None:
    job = _job()
    service = _service(tmp_path)
    service.add_uploaded_reference(job, 3, _real_picture(tmp_path))
    scene = _scene_of(job, 3)
    asset_id = scene.extra_reference_asset_ids[0]

    service.set_uploaded_label(job, 3, asset_id, "  the   lane. ")

    assert scene.extra_reference_labels == {asset_id: "the lane"}


def test_a_name_is_cut_to_the_limit_and_an_empty_name_removes_it(
    tmp_path: Path,
) -> None:
    job = _job()
    service = _service(tmp_path)
    service.add_uploaded_reference(job, 3, _real_picture(tmp_path))
    scene = _scene_of(job, 3)
    asset_id = scene.extra_reference_asset_ids[0]

    service.set_uploaded_label(job, 3, asset_id, "x" * 200)
    assert len(scene.extra_reference_labels[asset_id]) == MAX_PICTURE_LABEL_CHARACTERS

    service.set_uploaded_label(job, 3, asset_id, "  ")
    assert scene.extra_reference_labels == {}


def test_only_a_picture_uploaded_to_the_scene_can_be_named(tmp_path: Path) -> None:
    job = _job()

    with pytest.raises(ValueError, match="no such uploaded picture"):
        _service(tmp_path).set_uploaded_label(job, 3, "not-an-asset", "the lane")

    with pytest.raises(ValueError, match="does not exist"):
        _service(tmp_path).set_uploaded_label(job, 99, "x", "the lane")


def test_removing_a_picture_removes_its_name(tmp_path: Path) -> None:
    job = _job()
    service = _service(tmp_path)
    service.add_uploaded_reference(job, 3, _real_picture(tmp_path, "a.png", 40))
    service.add_uploaded_reference(job, 3, _real_picture(tmp_path, "b.png", 90))
    scene = _scene_of(job, 3)
    first, second = scene.extra_reference_asset_ids
    service.set_uploaded_label(job, 3, first, "the lane")
    service.set_uploaded_label(job, 3, second, "the hands")

    service.remove_uploaded_reference(job, 3, first)

    assert scene.extra_reference_labels == {second: "the hands"}


def test_a_scene_saved_before_names_existed_loads_without_any() -> None:
    scene = Scene.model_validate(
        {
            "scene_number": 1,
            "title": "T",
            "narration": "N.",
            "visual_prompt": "V.",
            "estimated_duration_seconds": 4,
        }
    )

    assert scene.extra_reference_labels == {}


# ------------------------------------------------------------ Muse wording (attach order)


def test_the_ordinal_wording_names_pictures_by_the_order_they_are_attached() -> None:
    notes = [PictureNote(1, "the crowded lane"), PictureNote(2, "the old man's hands")]

    text = with_picture_notes(_PROMPT, notes, wording="ordinal")

    assert "[0-2s] use the first attached reference image: carts roll past" in text
    assert "[4-8s] use the second attached reference image: the camera settles" in text
    assert (
        "The first attached reference image shows the crowded lane; the second "
        "attached reference image shows the old man's hands." in text
    )
    assert "reference image 1" not in text
    assert with_picture_notes(text, notes, wording="ordinal") == text


def test_the_beat_finder_stops_at_the_look_and_sound_line_of_the_split_layout() -> None:
    prompt = (
        "Identity: none. Scene: A lane with carts. Shot progression: [0-4s] carts roll past the "
        "boy in the lane, Hand-inked anime illustration; [4-8s] the camera settles on the old "
        "man's hands turning pages, Hand-inked anime illustration. Look and sound: Sepia light, "
        "the lane noise fading. Lens/camera: 24mm. Duration: 8 seconds."
    )

    text = with_picture_notes(
        prompt, [PictureNote(1, "the lane"), PictureNote(2, "the old man's hands")]
    )

    assert "[0-4s] use reference image 1: carts roll past" in text
    assert "[4-8s] use reference image 2: the camera settles" in text
    # the closing line is not part of the last beat and is left whole
    assert "Look and sound: Sepia light, the lane noise fading." in text
