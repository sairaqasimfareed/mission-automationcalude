"""The project style sheet: the world and the look of the whole video, drafted from the script.

Each clip is generated on its own, so nothing tells clip 20 that clip 1 was a thatched highland
village under flat overcast light. `ProjectLook` is the one place that is written once and repeated
in every prompt. This service drafts its fields from the script itself (its narration and the
settings the continuity bible already lists) in one call - the operator may upload a script with no
research or topic work behind it.

Only what the script supports is filled. A script that names no place or era, or an abstract
explainer, gets those fields left empty: forcing a region or a year into a video that does not need
one would be worse than none. Fields the operator already wrote are never overwritten.
"""

from __future__ import annotations

import logging
import re

from src.models.project_look import ProjectLook
from src.models.video_job import VideoJob
from src.services.genre_visual_mood import genre_style_defaults, visual_direction
from src.services.llm.labeled_block_parser import extract_labeled_field
from src.services.llm.llm_service import LLMService
from src.shared.llm.models import LLMProvider
from src.shared.llm.request import LLMRequest

logger = logging.getLogger(__name__)

_DRY_RUN_RESPONSE = "\n".join(
    f"{label}: NONE"
    for label in (
        "ART_STYLE",
        "SETTING",
        "BUILDINGS",
        "CLIMATE",
        "LIGHTING",
        "PALETTE",
        "CAMERA",
        "SOUND",
    )
)

# Label in the reply -> ProjectLook field, and that field's length limit (see ProjectLook).
_FIELDS = (
    ("ART_STYLE", "art_style", 200),
    ("SETTING", "setting", 300),
    ("BUILDINGS", "architecture", 300),
    ("CLIMATE", "climate", 300),
    ("LIGHTING", "lighting", 200),
    ("PALETTE", "color_palette", 200),
    ("CAMERA", "camera_feel", 200),
    ("SOUND", "sound", 300),
)

_NOTHING = frozenset({"", "none", "n/a", "na", "unspecified", "unknown", "not stated"})

# At most this many characters of narration go into the prompt.
_MAX_NARRATION_CHARACTERS = 24_000


def _names_something_unsupported(text: str, source: str) -> bool:
    """True when `text` holds a year, or a capitalised word after its first, that `source` (lower
    case) does not contain."""

    for year in re.findall(r"\b\d{4}s?\b", text):
        if year.rstrip("s") not in source:
            return True

    words = text.split()[1:]

    return any(
        re.fullmatch(r"[A-Z][a-z]{2,}", word.strip(",.;:()")) is not None
        and word.strip(",.;:()").lower() not in source
        for word in words
    )


def _within(text: str, limit: int) -> str:
    """`text` cut at a word boundary to fit `limit` characters."""

    cleaned = " ".join(text.split()).rstrip(".")

    if len(cleaned) <= limit:
        return cleaned

    return cleaned[:limit].rsplit(" ", 1)[0].rstrip(",;: .")


class ProjectStyleSheetService:
    def __init__(
        self,
        *,
        llm_service: LLMService,
        profile_ids: list[str] | None = None,
        estimated_cost_usd: float = 0.0,
    ) -> None:
        if estimated_cost_usd < 0:
            raise ValueError("Estimated style sheet cost cannot be negative.")

        self.llm_service = llm_service
        self.profile_ids = profile_ids
        self.estimated_cost_usd = estimated_cost_usd

    def draft(self, job: VideoJob) -> ProjectLook:
        """The look the script supports, as a ProjectLook (empty fields where it says
        nothing). Raises RuntimeError when the LLM call fails."""

        if not job.scenes:
            raise ValueError("A style sheet needs the planned scenes.")

        request = LLMRequest(
            provider=LLMProvider.OPENAI,
            model="provider-default-model",
            prompt=self._build_prompt(job),
            system_prompt=(
                "You are a production designer. You write the fixed look and setting "
                "of a video so every clip, generated separately, shows the same world. "
                "You only state what the script supports and never invent a country, "
                "year or place it does not give."
            ),
            prompt_version="project_style_sheet_prompt_v1.5.0",
            dry_run_response=_DRY_RUN_RESPONSE,
            metadata={
                "agent": "ProjectStyleSheetService",
                "workflow": "project_style_sheet",
                "topic": job.topic,
            },
        )
        result = self.llm_service.generate(
            request,
            estimated_cost_usd=self.estimated_cost_usd,
            profile_ids=self.profile_ids,
        )

        if not result.is_success:
            error = (
                result.result.error_message or "All configured LLM providers failed."
            )

            raise RuntimeError(f"Drafting the style sheet failed: {error}")

        content = (result.result.content or "").strip()
        look = self._parse(content)

        if look.is_empty and content and content.upper() != "NONE":
            logger.info(
                "The style sheet reply held nothing to use (%d characters): %s",
                len(content),
                " ".join(content.split())[:300],
            )

        return self._with_genre_style(
            self._without_invented_specifics(look, self._source_text(job)), job.genre_id
        )

    @staticmethod
    def _source_text(job: VideoJob) -> str:
        """Everything the operator wrote that may name a place or a year."""

        return " ".join(
            [job.topic, job.style_brief, *(scene.narration for scene in job.scenes)]
        ).lower()

    @staticmethod
    def _without_invented_specifics(look: ProjectLook, source: str) -> ProjectLook:
        """`look` with every place field that names a year or a proper noun the script and style
        brief never mention left empty.

        Live, 2026-10-29 (Moving Desert): the model wrote "A dim chart room in London ... maps dated
        from 1625 to the 1740s" for a brief that names no city and maps from 1822 to 1852, and every
        prompt then repeated it. A dropped field costs nothing (the style brief still reaches every
        writer); an invented one is repeated in every clip."""

        cleared: dict[str, str] = {}

        for field in ("setting", "architecture", "climate"):
            value = getattr(look, field)

            if value and _names_something_unsupported(value, source):
                logger.info("The style sheet's %s was dropped: %s", field, value)
                cleared[field] = ""

        return look.model_copy(update=cleared) if cleared else look

    @staticmethod
    def _with_genre_style(look: ProjectLook, genre_id: str) -> ProjectLook:
        """`look` with the style fields the script gave nothing for (lighting, palette, camera
        feel, sound) taken from the genre's mood. Never the setting, buildings or climate: those
        are facts about the script's world, and a script that names none gets none."""

        defaults = genre_style_defaults(genre_id)

        if not defaults:
            return look

        return look.model_copy(
            update={
                field: getattr(look, field) or value
                for field, value in defaults.items()
            }
        )

    @staticmethod
    def fill_blanks(existing: ProjectLook | None, drafted: ProjectLook) -> ProjectLook:
        """`existing` with every empty field taken from `drafted`; a field the operator
        wrote is kept as it is."""

        base = existing or ProjectLook()

        return ProjectLook(
            **{
                field: getattr(base, field) or getattr(drafted, field)
                for _label, field, _limit in _FIELDS
            }
        )

    @staticmethod
    def _build_prompt(job: VideoJob) -> str:
        scenes = sorted(job.scenes, key=lambda s: s.scene_number)
        narration = "\n".join(f"{s.scene_number}. {s.narration}" for s in scenes)[
            :_MAX_NARRATION_CHARACTERS
        ]
        settings: list[str] = []
        bible = job.visual_continuity_bible

        if bible is not None:
            for entry in bible.clip_entries:
                location = entry.incoming_state.location.strip()

                if (
                    location
                    and location.lower() != "unspecified"
                    and location not in settings
                ):
                    settings.append(location)

        known = "; ".join(settings[:12]) or "none listed"
        direction = visual_direction(job.genre_id, job.style_brief)
        genre_note = (
            f"Genre treatment (how the video should FEEL - let the lighting, palette, "
            f"camera and sound follow it): {direction}\n\n"
            if direction
            else ""
        )
        labels = "\n".join(
            f"{label}: <{hint}>"
            for label, hint in (
                (
                    "ART_STYLE",
                    "the visual MEDIUM every clip must keep, taken ONLY from the style brief "
                    "and in its own terms - never a medium it does not name. For a "
                    "photographic, photorealistic, cinematic or live-action video say that, "
                    "e.g. 'photorealistic live-action footage, real textures and natural "
                    "light, never animated or illustrated'. For a drawn, animated or painted "
                    "video name that medium with its line and shading and end with 'never "
                    "photorealistic'. Medium only, no story and no colours. NONE when the "
                    "brief names no medium",
                ),
                (
                    "SETTING",
                    "the place and period the whole video is set in, only if the script "
                    "says; not what lies in it or what happens there",
                ),
                (
                    "BUILDINGS",
                    "what is built there: structures, materials, colours, condition",
                ),
                ("CLIMATE", "weather, season and the plants or land"),
                ("LIGHTING", "the one base light every scene shares"),
                (
                    "PALETTE",
                    "the colours and grade of the footage itself, as plain colour "
                    "names; no hex codes, and no on-screen graphics, labels, frames, "
                    "captions or circles",
                ),
                (
                    "CAMERA",
                    "lens and camera language that serves the genre treatment. The camera "
                    "MOVES: never describe the whole video as static, slow or deliberate. "
                    "When the style brief gives different movement to different kinds of "
                    "scene, keep that contrast in a few words (for example 'travels through "
                    "depth in reconstructions, sharp sweeps on evidence, slow drift only "
                    "for mystery') instead of averaging it into one speed",
                ),
                ("SOUND", "the ambient sound under the scenes, no music"),
            )
        )

        return (
            f"Topic: {job.topic}\n\nScript, scene by scene:\n{narration}\n\n"
            f"Settings the shots are planned in: {known}\n\n"
            f"{genre_note}"
            "Write the style sheet for this video. One line per label, in exactly "
            "this form:\n"
            f"{labels}\n\n"
            "Rules: use only what the script and the settings above support. If the "
            "script does not say or does not need it - an idea explained in the "
            "abstract, no place named, no era - write NONE for that label. Never "
            "guess a country, year or culture. Each value is one or two plain "
            "sentences of concrete, visual detail (under 40 words), with no story "
            "and never the words 'same', 'as before' or 'similar'. Every value is "
            "repeated in every clip, so it must be true of EVERY scene: name no "
            "person, object or event that belongs to only some scenes, and describe "
            "nothing that changes during the video (no 'turns cooler', 'then', "
            "'dims toward the close'). The one exception is CAMERA, which may name "
            "how the movement differs between kinds of scene. The mood of single "
            "scenes is not yours to write."
        )

    @staticmethod
    def _parse(content: str) -> ProjectLook:
        values: dict[str, str] = {}

        for label, field, limit in _FIELDS:
            raw = extract_labeled_field(content, label)

            if raw is None or raw.strip().strip(".").lower() in _NOTHING:
                continue

            values[field] = _within(raw, limit)

        return ProjectLook.model_validate(values)
