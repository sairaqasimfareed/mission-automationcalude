"""Which scenes can use stock footage and which need an AI clip (2026-12-09).

A long video cannot be made of generated clips only: each costs time and credits. The app could search and assign
stock footage, but the operator had to decide scene by scene which scenes suit it, the search text was the scene's
long visual prompt ("A grounded, establishing visual for: ...") which stock sites match poorly, and nothing said in
advance whether a search would find anything. This service gives each scene advice:

- one AI call per few scenes decides STOCK, AI or EITHER from the narration and writes two or three short search
  phrases for stock (a stock library is searched by plain nouns, not by sentences or styles);
- a project whose look is drawn, animated or painted is told stock will not match it (stock is photographs);
- the phrases are then really searched on the configured stock sources, and a scene advised STOCK that finds nothing
  is turned into AI, so the advice never promises footage that is not there.

Advice only: nothing is assigned or generated here.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Callable, Sequence
from typing import Protocol

from src.models.source_suggestion import SceneSourceSuggestion, SuggestedSource
from src.models.specification_enums import AspectRatio
from src.models.video_job import VideoJob
from src.services.llm.labeled_block_parser import extract_labeled_field, split_blocks
from src.services.llm.llm_service import LLMService
from src.shared.llm.models import LLMProvider
from src.shared.llm.request import LLMRequest

logger = logging.getLogger(__name__)

BATCH_SIZE = 12

# A search that finds at least this many fitting clips is enough to call the footage available.
GOOD_MATCH_COUNT = 3

# Stock searches are made one after another; the second query is tried only when the first found little (a free
# stock plan allows only a few hundred searches an hour).
_MAX_QUERIES_CHECKED = 2

_DRY_RUN_RESPONSE = "NONE"

# A look that stock photographs cannot match.
_DRAWN_STYLE = re.compile(
    r"\b(?:anime|cartoon|illustrat\w*|hand[- ]drawn|drawn|cel[- ]shad\w*|2d|3d render\w*|painterly|"
    r"watercolou?r|comic|graphic[- ]novel|animat(?:ed|ion)|linework|ink[- ]wash)\b",
    re.IGNORECASE,
)

# "never photorealistic", "not animated or illustrated": a clause that rules a style OUT.
_NEGATED_CLAUSE = re.compile(r"\b(?:never|not|no|without)\b[^.,;]*", re.IGNORECASE)


class StockAvailabilityChecker(Protocol):
    """Counts the fitting stock clips a search phrase finds. None = no real stock source could be searched."""

    def count_matches(
        self, query: str, *, portrait: bool, minimum_seconds: float
    ) -> int | None: ...


def is_drawn_style(job: VideoJob) -> bool:
    """True when the project's look is drawn, animated or painted, so stock photographs would not match it."""

    look = job.project_look
    text = look.art_style if look is not None and look.art_style else ""

    if not text:
        text = job.style_line or job.style_brief[:800]

    return _DRAWN_STYLE.search(_NEGATED_CLAUSE.sub(" ", text)) is not None


def scene_source_hash(job: VideoJob, scene_number: int) -> str:
    """What a scene's advice is made from: its narration, its operator visual, the look and the video shape."""

    scene = next((s for s in job.scenes if s.scene_number == scene_number), None)
    look = job.project_look
    parts = {
        "narration": " ".join(scene.narration.split()) if scene is not None else "",
        "visual": job.current_scene_visuals.get(scene_number, ""),
        "art_style": look.art_style if look is not None else "",
        "style_line": job.style_line,
        "shape": job.aspect_ratio.value,
    }

    return hashlib.sha256(
        json.dumps(parts, sort_keys=True, ensure_ascii=True).encode("utf-8")
    ).hexdigest()[:16]


class AssetSearchAvailabilityChecker:
    """Counts fitting clips through the app's own stock search (Pexels, Pixabay, Envato - whichever accounts
    are set up). With none set up, or only the built-in dry-run source, it reports None: nothing real was searched.
    """

    def __init__(self, asset_search_service: object | None) -> None:
        self._service = asset_search_service

    def has_real_source(self) -> bool:
        from src.services.stock_search_service import DryRunStockProvider

        stock = getattr(self._service, "stock_search_service", None)
        providers = getattr(stock, "providers", None) or []

        return any(not isinstance(p, DryRunStockProvider) for p in providers)

    def count_matches(
        self, query: str, *, portrait: bool, minimum_seconds: float
    ) -> int | None:
        if self._service is None or not self.has_real_source():
            return None

        from src.services.asset_search_service import AssetType

        results = self._service.search(AssetType.VIDEO, query, limit=15)  # type: ignore[attr-defined]
        fitting = 0

        for result in results:
            width, height = result.width, result.height

            if width and height and (height >= width) != portrait:
                continue  # the wrong shape for this video

            if result.duration_seconds and result.duration_seconds < minimum_seconds:
                continue  # too short to cover the scene

            fitting += 1

        return fitting


class SourcePlanningService:
    def __init__(
        self,
        *,
        llm_service: LLMService,
        availability_checker: StockAvailabilityChecker | None = None,
        profile_ids: list[str] | None = None,
        estimated_cost_usd: float = 0.0,
        batch_size: int = BATCH_SIZE,
    ) -> None:
        if batch_size < 1:
            raise ValueError("The batch size must be at least 1.")

        self.llm_service = llm_service
        self.availability_checker = availability_checker
        self.profile_ids = profile_ids
        self.estimated_cost_usd = estimated_cost_usd
        self.batch_size = batch_size

    # ------------------------------------------------------------------------------- the advice

    def suggest(
        self,
        job: VideoJob,
        scene_numbers: Sequence[int] | None = None,
        *,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> list[SceneSourceSuggestion]:
        """Advice for the given scenes (every scene when None). Raises RuntimeError only when the AI step
        failed for every batch; a scene the AI left out simply has no advice."""

        wanted = sorted(
            scene.scene_number
            for scene in job.scenes
            if scene_numbers is None or scene.scene_number in scene_numbers
        )

        if not wanted:
            raise ValueError("There are no scenes to plan sources for.")

        drawn = is_drawn_style(job)
        written: dict[int, tuple[SuggestedSource, str, list[str]]] = {}
        failures: list[str] = []

        for start in range(0, len(wanted), self.batch_size):
            batch = wanted[start : start + self.batch_size]

            try:
                written.update(self._ask(job, batch, drawn=drawn))
            except RuntimeError as error:
                failures.append(str(error))
                logger.warning("Source planning batch %s failed: %s", batch, error)

        if not written and failures:
            raise RuntimeError(failures[0])

        suggestions: list[SceneSourceSuggestion] = []

        for index, number in enumerate(wanted, start=1):
            if number in written:
                source, reason, queries = written[number]
                suggestions.append(
                    self._finish(job, number, source, reason, queries, drawn=drawn)
                )

            if on_progress is not None:
                on_progress(index, len(wanted))

        return suggestions

    def _finish(
        self,
        job: VideoJob,
        scene_number: int,
        source: SuggestedSource,
        reason: str,
        queries: list[str],
        *,
        drawn: bool,
    ) -> SceneSourceSuggestion:
        """Apply the style rule and the real availability check to the AI's first answer."""

        source_hash = scene_source_hash(job, scene_number)

        def make(
            chosen: SuggestedSource,
            why: str,
            *,
            best_query: str = "",
            count: int | None = None,
            checked: bool = False,
            style_mismatch: bool = False,
        ) -> SceneSourceSuggestion:
            return SceneSourceSuggestion(
                scene_number=scene_number,
                source=chosen,
                reason=why,
                queries=queries,
                best_query=best_query,
                stock_match_count=count,
                checked=checked,
                style_mismatch=style_mismatch,
                source_hash=source_hash,
            )

        if source != SuggestedSource.AI and drawn:
            # Stock is photographs; this project's look is drawn, animated or painted.
            return make(
                SuggestedSource.AI,
                "Stock footage is photographic and would not match this project's drawn look. "
                + reason,
                style_mismatch=True,
            )

        if source == SuggestedSource.AI or not queries:
            return make(
                SuggestedSource.AI,
                reason or "No stock search phrase fits this scene.",
            )

        scene = next(s for s in job.scenes if s.scene_number == scene_number)
        counts = self._count(job, scene.estimated_duration_seconds, queries)

        if counts is None:
            # No real stock source was searched: the advice stands, with no claim about availability.
            return make(source, reason, best_query=queries[0])

        best_query, best_count = max(counts.items(), key=lambda item: item[1])

        if best_count == 0:
            return make(
                SuggestedSource.AI,
                f"{reason} The stock searches found nothing that fits.".strip(),
                checked=True,
                count=0,
            )

        return make(
            source, reason, best_query=best_query, count=best_count, checked=True
        )

    def _count(
        self, job: VideoJob, seconds: float, queries: list[str]
    ) -> dict[str, int] | None:
        """Fitting clips per phrase for the first phrases, or None when nothing real could be searched."""

        checker = self.availability_checker

        if checker is None:
            return None

        counts: dict[str, int] = {}
        portrait = job.aspect_ratio == AspectRatio.PORTRAIT

        for query in queries[:_MAX_QUERIES_CHECKED]:
            try:
                found = checker.count_matches(
                    query, portrait=portrait, minimum_seconds=min(float(seconds), 4.0)
                )
            except (
                Exception
            ) as error:  # noqa: BLE001 - a search problem must not stop the advice
                logger.warning(
                    "Stock search for '%s' failed: %s", query, type(error).__name__
                )

                return None

            if found is None:
                return None

            counts[query] = found

            if found >= GOOD_MATCH_COUNT:
                break  # enough; the next phrase would only spend another search

        return counts

    # ------------------------------------------------------------------------------ the AI step

    def _ask(
        self, job: VideoJob, numbers: list[int], *, drawn: bool
    ) -> dict[int, tuple[SuggestedSource, str, list[str]]]:
        request = LLMRequest(
            provider=LLMProvider.OPENAI,
            model="provider-default-model",
            prompt=self._build_prompt(job, numbers, drawn=drawn),
            system_prompt=(
                "You are a video producer deciding, scene by scene, which clips can come from a stock footage "
                "library and which must be generated. You judge only from what each scene needs to show."
            ),
            prompt_version="source_planning_prompt_v1.0.0",
            dry_run_response=_DRY_RUN_RESPONSE,
            metadata={
                "agent": "SourcePlanningService",
                "workflow": "source_planning",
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

            raise RuntimeError(f"Planning the clip sources failed: {error}")

        return self._parse(result.result.content or "", set(numbers))

    @staticmethod
    def _parse(
        content: str, wanted: set[int]
    ) -> dict[int, tuple[SuggestedSource, str, list[str]]]:
        found: dict[int, tuple[SuggestedSource, str, list[str]]] = {}

        for block in split_blocks(content.strip()):
            number_raw = extract_labeled_field(block, "SCENE")
            source_raw = extract_labeled_field(block, "SOURCE")

            if not number_raw or not source_raw:
                continue

            digits = "".join(ch for ch in number_raw if ch.isdigit())

            if not digits or int(digits) not in wanted:
                continue

            word = source_raw.strip().lower()

            if word.startswith("stock"):
                source = SuggestedSource.STOCK
            elif word.startswith("either") or word.startswith("both"):
                source = SuggestedSource.EITHER
            elif word.startswith("ai") or word.startswith("gener"):
                source = SuggestedSource.AI
            else:
                continue

            reason = (extract_labeled_field(block, "REASON") or "").strip()
            queries_raw = extract_labeled_field(block, "QUERIES") or ""
            queries = [
                q.strip()
                for q in re.split(r"[|;]", queries_raw)
                if q.strip() and q.strip().lower() not in ("none", "n/a")
            ]

            found[int(digits)] = (source, reason[:400], queries[:4])

        return found

    @staticmethod
    def _build_prompt(job: VideoJob, numbers: list[int], *, drawn: bool) -> str:
        by_number = {scene.scene_number: scene for scene in job.scenes}
        look = job.project_look
        style = (
            look.art_style
            if look is not None and look.art_style
            else (job.style_line or job.style_brief[:300] or "not stated")
        )
        shape = (
            "vertical 9:16"
            if job.aspect_ratio == AspectRatio.PORTRAIT
            else "landscape 16:9"
        )
        blocks: list[str] = []

        for number in numbers:
            scene = by_number[number]
            lines = [
                f"SCENE {number} (about {scene.estimated_duration_seconds:g} s)",
                f"Narration: {scene.narration_for_prompt}",
            ]
            visual = job.current_scene_visuals.get(number)

            if visual:
                lines.append(f"The operator wants this shown: {visual}")

            blocks.append("\n".join(lines))

        return (
            f"Topic: {job.topic}\n"
            f"Video look: {style}\n"
            f"Shape: {shape}\n"
            + (
                "The look is DRAWN or animated, so stock photographs cannot match it.\n"
                if drawn
                else ""
            )
            + "\nScenes:\n\n"
            + "\n\n".join(blocks)
            + "\n\nFor EACH scene write one block, blocks separated by a line of three dashes, in exactly "
            "this form:\n"
            "SCENE: <the scene number>\n"
            "SOURCE: <stock, ai or either>\n"
            "REASON: <one short sentence: why>\n"
            "QUERIES: <two or three stock search phrases separated by ' | ', most specific first>\n\n"
            "How to decide:\n"
            "- stock: the scene can be shown with ordinary real-world footage a stock library has - "
            "cities, streets, traffic, nature, weather, the sky, space imagery, offices, people working or "
            "walking in a generic way, hands typing, buildings, landscapes, animals, food, machines, crowds, "
            "laboratories - with no one identifiable and no specific event.\n"
            "- ai: the scene needs a specific named person, a specific event or historical moment, a "
            "specific place that must look exactly right, something impossible or fantastical (a 'what if'), "
            "an action that only exists in this story, a character who must look the same in other scenes, "
            "or text, a screen, a chart or a graphic that must be readable.\n"
            "- either: generic enough for stock, but a generated clip would also fit.\n"
            "When unsure between stock and ai for a scene that depends on a specific story event, choose ai.\n\n"
            "Search phrases: two to four plain English words that name what is visible (for example "
            "'city traffic aerial', 'rain on window', 'office workers walking'). No names of people, no years, "
            "no style words (cinematic, ultra realistic, 4k), no sentences. Leave QUERIES with just 'none' "
            "for an ai scene."
        )
