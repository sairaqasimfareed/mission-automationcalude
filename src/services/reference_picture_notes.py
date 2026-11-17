"""Which uploaded picture is which, said in the prompt (and warned about when the prompt never mentions it).

Live, 2026-11-17 (Richard 3, scene 7): a clip with two pictures - a lane and an old man's hands - drifted to a
realistic render in its second half. The operator rewrote the last beat to say "use reference image 2" and
the whole clip stayed in the ink style. This is that edit, made the same way for every project: the operator
names each uploaded picture in a few words, the prompt then says which picture shows what, and the beat that
is about a picture is told to use it.

Scene 8 showed the opposite risk: a second picture of a hooded figure leaked a figure into a clip whose prompt
never mentions one. A picture whose name appears nowhere in the prompt is warned about on the Clips tab.

Image numbers are the order the pictures are attached to the clip (Flow shows them as reference image 1, 2 ...).
Everything here is deterministic text work: no model call and no credits.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from src.models.scene import Scene
from src.services.scene_reference_override import UploadedReference

MAX_PICTURE_LABEL_CHARACTERS = 60

# How a picture is called in the prompt. Flow shows its attached pictures as "reference image 1, 2 ..."
# (confirmed live, 2026-11-17). Muse's own numbering is not confirmed, so its prompts say "the first attached
# reference image" - which only relies on the order the pictures are attached in.
PictureWording = Literal["numbered", "ordinal"]
_ORDINALS = {1: "first", 2: "second", 3: "third", 4: "fourth", 5: "fifth", 6: "sixth"}

_STOP_WORDS = frozenset(
    {
        "the",
        "and",
        "with",
        "from",
        "that",
        "this",
        "into",
        "onto",
        "over",
        "for",
        "its",
        "his",
        "her",
        "their",
        "are",
        "was",
        "who",
        "picture",
        "image",
        "photo",
        "shot",
        "view",
        "scene",
    }
)

_PROGRESSION = re.compile(
    r"(Shot progression: )(.+?)"
    r"(?=\s(?:Scene detail|Look and sound|Composition|Lens/camera|Environment|On screen|Lighting|"
    r"Duration|Identity|Action progression):|$)",
    re.DOTALL,
)
_BEAT_SPLIT = re.compile(r";\s+(?=\[)")
_BEAT_WINDOW = re.compile(r"^(\[[^\]]*\]\s*)")


@dataclass(frozen=True)
class PictureNote:
    """One named picture: its place in the clip's attached pictures (1 = first) and its name."""

    image_number: int
    label: str


def _words(text: str) -> set[str]:
    """The meaningful words of `text`, lower case, without a plural s or a possessive 's."""

    words: set[str] = set()

    for word in re.findall(r"[a-z]+", text.lower().replace("'s", "")):
        if len(word) < 3 or word in _STOP_WORDS:
            continue

        words.add(word[:-1] if word.endswith("s") and len(word) > 3 else word)

    return words


def picture_notes(
    scene: Scene,
    uploads: Sequence[UploadedReference],
    attached_checksums: Sequence[str],
) -> list[PictureNote]:
    """The named pictures among those attached to the clip, numbered by their place in the attached list.

    `attached_checksums` is the content checksum of every picture sent with the clip, in the order sent
    (the characters' and places' references first, then the uploaded ones)."""

    label_by_checksum = {
        upload.checksum: scene.extra_reference_labels.get(upload.asset_id, "")
        for upload in uploads
    }

    return [
        PictureNote(number, label_by_checksum[checksum])
        for number, checksum in enumerate(attached_checksums, start=1)
        if label_by_checksum.get(checksum)
    ]


def _call(note: PictureNote, wording: PictureWording) -> str:
    """How the picture is named in the prompt, lower case: "reference image 2" or "the second attached
    reference image"."""

    if wording == "numbered":
        return f"reference image {note.image_number}"

    ordinal = _ORDINALS.get(note.image_number, f"number {note.image_number}")

    return f"the {ordinal} attached reference image"


def with_picture_notes(
    prompt: str,
    notes: Sequence[PictureNote],
    *,
    wording: PictureWording = "numbered",
) -> str:
    """`prompt` with each named picture linked to the beat that is about it, and one sentence saying which
    picture shows what. Idempotent; a prompt with no notes is returned unchanged."""

    if not notes:
        return prompt

    linked = _link_beats(prompt, notes, wording)
    fresh = [
        note
        for note in notes
        if f"{_call(note, wording)} shows".lower() not in linked.lower()
    ]

    if not fresh:
        return linked

    said = "; ".join(f"{_call(n, wording)} shows {n.label}" for n in fresh)
    sentence = said[:1].upper() + said[1:] + "."
    marker = linked.rfind(" Duration:")

    if marker == -1:
        return f"{linked.rstrip()} {sentence}"

    return f"{linked[:marker]} {sentence}{linked[marker:]}"


def _link_beats(
    prompt: str, notes: Sequence[PictureNote], wording: PictureWording
) -> str:
    """Put "use reference image N:" at the start of the beat that shares the most words with picture N's name.
    A picture whose name matches no beat is not linked (it is still named in the closing sentence).
    """

    match = _PROGRESSION.search(prompt)

    if match is None:
        return prompt

    body = match.group(2).rstrip()
    trailing = "." if body.endswith(".") else ""
    beats = _BEAT_SPLIT.split(body.rstrip("."))

    for note in notes:
        wanted = _words(note.label)
        marker = _call(note, wording)

        if not wanted or any(marker in beat.lower() for beat in beats):
            continue

        scores = [len(wanted & _words(beat)) for beat in beats]
        best = max(range(len(beats)), key=lambda index: scores[index])

        if scores[best] > 0:
            beats[best] = _prefix_link(beats[best], _call(note, wording))

    return (
        prompt[: match.start(2)] + "; ".join(beats) + trailing + prompt[match.end(2) :]
    )


def _prefix_link(beat: str, picture: str) -> str:
    window = _BEAT_WINDOW.match(beat)
    link = f"use {picture}: "

    if window is None:
        return link + beat

    return window.group(1) + link + beat[window.end() :]


def picture_warnings(
    scene: Scene, uploads: Sequence[UploadedReference], prompt: str | None
) -> list[str]:
    """Plain warnings about the pictures uploaded to a scene, for the Clips tab.

    A picture whose name shares no word with the clip's prompt is likely to put its content into the clip
    on its own (a hooded figure appeared in a clip about a book). With several pictures, an unnamed one
    cannot be told apart in the prompt."""

    warnings: list[str] = []
    prompt_words = _words(prompt) if prompt else set()

    for position, upload in enumerate(uploads, start=1):
        label = scene.extra_reference_labels.get(upload.asset_id, "")

        if not label:
            if len(uploads) >= 2:
                warnings.append(
                    f"Uploaded picture {position} has no name. Name each picture so the prompt can say "
                    "which one is which."
                )

            continue

        if prompt and _words(label) and not (_words(label) & prompt_words):
            warnings.append(
                f"The picture named '{label}' is not mentioned in this clip's prompt, so the video "
                "model may add it to the scene by itself. Remove it, or change the prompt to include it."
            )

    return warnings
