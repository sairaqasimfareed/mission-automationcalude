"""Spoken wording for narration: emotion tags, dashes and ellipses (2026-12-10).

Flat narration sounds mechanical because every line has the same rhythm and the voice model is given nothing to
act on. This service asks the AI to write, for each scene, how the line should be SPOKEN: the same words, plus

- emotion tags (`[curious]`, `[dryly]`) on the few lines that turn, used only by a tag-aware voice model (v3);
- dashes and ellipses where a human narrator would pause or drop the voice.

The AI is never trusted with the words: every proposal is checked word for word against the narration (case and
punctuation aside) and dropped when a single word was added, removed or changed, so facts, timing and subtitles
cannot change. Tags are thinned afterwards (never on two scenes in a row, a limited share of scenes). Scenes the
operator already tagged by hand are left alone. Advice only: the operator reviews it before any voice is made.
"""

from __future__ import annotations

import hashlib
import logging
import re

from src.models.video_job import VideoJob
from src.models.voice_polish import SpokenLinePolish
from src.services.delivery_cues import _TAG
from src.services.llm.labeled_block_parser import extract_labeled_field
from src.services.llm.llm_service import LLMService
from src.shared.llm.models import LLMProvider
from src.shared.llm.request import LLMRequest

logger = logging.getLogger(__name__)

BATCH_SIZE = 15

# At most this share of the scenes carries a tag, and never two in a row: tags are for turning points.
MAX_TAGGED_SHARE = 0.35
MAX_TAGS_PER_LINE = 2

_DRY_RUN_RESPONSE = "NONE"
_SCENE_LABEL = re.compile(r"(?mi)^\s*SCENE\s*:")
_WORD = re.compile(r"[A-Za-z0-9À-ɏ]+(?:['’][A-Za-z]+)*")


def words_of(text: str) -> list[str]:
    """The words of `text` (lower case) with tags and punctuation ignored."""

    return [w.lower().replace("’", "'") for w in _WORD.findall(_TAG.sub(" ", text))]


def narration_hash(narration: str) -> str:
    return hashlib.sha256(" ".join(narration.split()).encode("utf-8")).hexdigest()[:16]


def strip_tags(text: str) -> str:
    """`text` without its emotion tags (for a voice model that would speak them aloud)."""

    return " ".join(_TAG.sub("", text).split())


def has_tag(text: str) -> bool:
    return _TAG.search(text) is not None


def is_faithful(original: str, spoken: str) -> bool:
    """True when `spoken` has exactly the words of `original`."""

    return bool(words_of(original)) and words_of(original) == words_of(spoken)


def current_entry(job: VideoJob, scene_number: int) -> SpokenLinePolish | None:
    """The scene's spoken version when it is ticked for use and still matches the scene's narration."""

    entry = job.voice_polish.entry_for(scene_number)

    if entry is None or not entry.use:
        return None

    for scene in job.scenes:
        if scene.scene_number == scene_number:
            if entry.source_hash == narration_hash(scene.narration):
                return entry

            return None

    return None


class VoicePolishService:
    def __init__(
        self,
        *,
        llm_service: LLMService,
        profile_ids: list[str] | None = None,
        estimated_cost_usd: float = 0.0,
        batch_size: int = BATCH_SIZE,
    ) -> None:
        if batch_size < 1:
            raise ValueError("The batch size must be at least 1.")

        self.llm_service = llm_service
        self.profile_ids = profile_ids
        self.estimated_cost_usd = estimated_cost_usd
        self.batch_size = batch_size

    def suggest(
        self,
        job: VideoJob,
        scene_numbers: list[int] | None = None,
        *,
        tags_allowed: bool,
    ) -> list[SpokenLinePolish]:
        """Spoken versions for the scenes (all, or the given ones). Nothing is stored on the job here."""

        wanted = set(scene_numbers) if scene_numbers else None
        scenes = [
            s
            for s in job.scenes
            if s.narration.strip()
            and not s.voice_lines
            and (wanted is None or s.scene_number in wanted)
        ]

        if not scenes:
            return []

        hand_tagged = {
            s.scene_number
            for s in scenes
            if any(
                cue.anchor in " ".join(s.narration.split()) for cue in job.delivery_cues
            )
        }
        scenes = [s for s in scenes if s.scene_number not in hand_tagged]
        found: dict[int, str] = {}

        for start in range(0, len(scenes), self.batch_size):
            batch = scenes[start : start + self.batch_size]
            numbers = [s.scene_number for s in batch]
            content = self._ask(job, numbers, tags_allowed=tags_allowed)
            found.update(
                self._parse(
                    content,
                    {s.scene_number: s.narration for s in batch},
                    tags_allowed=tags_allowed,
                )
            )

        if tags_allowed:
            found = self._thin_tags(found, [s.scene_number for s in job.scenes])

        by_number = {s.scene_number: s for s in scenes}

        return [
            SpokenLinePolish(
                scene_number=number,
                spoken=spoken,
                source_hash=narration_hash(by_number[number].narration),
            )
            for number, spoken in sorted(found.items())
            if " ".join(spoken.split()) != " ".join(by_number[number].narration.split())
        ]

    # -------------------------------------------------------------------------------- the AI

    def _ask(self, job: VideoJob, numbers: list[int], *, tags_allowed: bool) -> str:
        request = LLMRequest(
            provider=LLMProvider.OPENAI,
            model="provider-default-model",
            prompt=self._build_prompt(job, numbers, tags_allowed=tags_allowed),
            system_prompt=(
                "You are a voice director for a narrated video. You never change, add or remove a word of the "
                "narration; you only mark how it should be spoken."
            ),
            prompt_version="voice_polish_prompt_v1.0.0",
            dry_run_response=_DRY_RUN_RESPONSE,
            metadata={
                "agent": "VoicePolishService",
                "workflow": "voice_polish",
                "scenes": ",".join(str(n) for n in numbers),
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

            raise RuntimeError(f"Polishing the narration failed: {error}")

        return result.result.content or ""

    @staticmethod
    def _build_prompt(job: VideoJob, numbers: list[int], *, tags_allowed: bool) -> str:
        by_number = {s.scene_number: s for s in job.scenes}
        lines = "\n".join(
            f"SCENE {n}: {' '.join(by_number[n].narration.split())}" for n in numbers
        )
        tag_rules = (
            "- Put an emotion tag in square brackets at the START of a line only where the delivery truly turns "
            "(a shock, a reveal, a dry joke, a quiet ending). Use one or two lowercase words, such as [curious], "
            "[dryly], [softly], [gravely], [incredulous], [wry], [tense]. Tag no more than about one line in "
            "three, and never two lines in a row. Most lines get no tag.\n"
            if tags_allowed
            else "- Do NOT use square brackets or tags of any kind.\n"
        )

        return (
            "Mark how each narration line below should be SPOKEN by a human narrator.\n\n"
            "Hard rules:\n"
            "- Keep EXACTLY the same words in the same order. Do not add, remove, replace or reorder any word.\n"
            "- You may change only punctuation, and capitalise ONE word in a line for emphasis at most.\n"
            + tag_rules
            + "- Use an ellipsis (...) for a hesitation or a held beat, and a dash ( - ) for a sudden turn or an "
            "aside. Use them sparingly: at most one per line, and leave many lines exactly as written.\n"
            "- Keep the line on a single line.\n\n"
            f"Genre: {job.genre_id or 'general'}. Tone: serious unless a line is plainly wry.\n\n"
            "Answer with one block per scene, nothing else:\n"
            "SCENE: <number>\nSPOKEN: <the line as it should be spoken>\n\n"
            f"Narration:\n{lines}\n"
        )

    @staticmethod
    def _parse(
        content: str, originals: dict[int, str], *, tags_allowed: bool
    ) -> dict[int, str]:
        found: dict[int, str] = {}

        blocks = [
            "SCENE:" + part for part in _SCENE_LABEL.split(content)[1:] if part.strip()
        ]

        for block in blocks:
            number_raw = extract_labeled_field(block, "SCENE")
            spoken_raw = extract_labeled_field(block, "SPOKEN")
            digits = "".join(ch for ch in (number_raw or "") if ch.isdigit())

            if not digits or not spoken_raw or int(digits) not in originals:
                continue

            number = int(digits)
            spoken = " ".join(spoken_raw.replace("...", "…").split())

            if not tags_allowed:
                spoken = strip_tags(spoken)
            elif len(_TAG.findall(spoken)) > MAX_TAGS_PER_LINE:
                spoken = strip_tags(spoken)

            if is_faithful(originals[number], spoken):
                found[number] = spoken
            else:
                logger.info("Polish for scene %s changed the words; dropped.", number)

        return found

    @staticmethod
    def _thin_tags(found: dict[int, str], order: list[int]) -> dict[int, str]:
        """Keep tags on at most MAX_TAGGED_SHARE of the scenes and never on two scenes in a row."""

        limit = max(1, int(len(order) * MAX_TAGGED_SHARE))
        kept = 0
        previous_tagged = False
        result = dict(found)

        for number in order:
            text = result.get(number)

            if text is None or not has_tag(text):
                previous_tagged = False

                continue

            if previous_tagged or kept >= limit:
                result[number] = strip_tags(text)
                previous_tagged = False

                continue

            kept += 1
            previous_tagged = True

        return result
