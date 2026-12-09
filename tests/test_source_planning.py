"""The source planner (2026-12-09): which scenes can use stock footage and which need an AI clip."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from src.models.scene import Scene
from src.models.source_suggestion import (
    SceneSourcePlan,
    SceneSourceSuggestion,
    SuggestedSource,
)
from src.models.specification_enums import AspectRatio
from src.models.video_job import VideoJob
from src.services.llm.llm_service import LLMServiceResult
from src.services.source_planning_service import (
    AssetSearchAvailabilityChecker,
    SourcePlanningService,
    is_drawn_style,
    scene_source_hash,
)
from src.shared.llm.models import LLMCallResult, LLMCallStatus, LLMProvider
from src.shared.llm.request import LLMRequest


class _StubLLMService:
    def __init__(self, content: str = "", *, success: bool = True) -> None:
        self.content = content
        self.success = success
        self.requests: list[LLMRequest] = []

    def generate(
        self,
        request: LLMRequest,
        *,
        estimated_cost_usd: float = 0.0,
        profile_ids: list[str] | None = None,
    ) -> LLMServiceResult:
        self.requests.append(request)
        status = LLMCallStatus.SUCCESS if self.success else LLMCallStatus.PROVIDER_ERROR
        result = LLMCallResult(
            status=status,
            provider=LLMProvider.OPENAI,
            model="test-model",
            content=self.content if self.success else None,
            error_message=None if self.success else "Provider unavailable.",
        )

        return LLMServiceResult(
            result=result,
            selected_profile_id="p" if self.success else None,
            all_providers_failed=not self.success,
        )


class _Checker:
    def __init__(self, counts: dict[str, int | None]) -> None:
        self.counts = counts
        self.asked: list[str] = []

    def count_matches(
        self, query: str, *, portrait: bool, minimum_seconds: float
    ) -> int | None:
        self.asked.append(query)

        return self.counts.get(query, 0)


def _job(scenes: int = 3, **overrides: object) -> VideoJob:
    job = VideoJob(
        project_name="P",
        channel_name="C",
        niche="n",
        topic="What if the sun vanished",
        **overrides,  # type: ignore[arg-type]
    )
    job.scenes = [
        Scene(
            scene_number=n,
            title=f"Scene {n}",
            narration=f"Narration number {n}.",
            visual_prompt="A visual.",
            estimated_duration_seconds=6,
        )
        for n in range(1, scenes + 1)
    ]

    return job


_REPLY = (
    "SCENE: 1\nSOURCE: stock\nREASON: Generic city traffic.\n"
    "QUERIES: city traffic aerial | busy street\n---\n"
    "SCENE: 2\nSOURCE: ai\nREASON: A specific impossible event.\nQUERIES: none\n---\n"
    "SCENE: 3\nSOURCE: either\nREASON: Generic sky.\nQUERIES: night sky stars"
)


def _service(
    reply: str = _REPLY,
    checker: object | None = None,
    llm: _StubLLMService | None = None,
    batch_size: int = 12,
) -> SourcePlanningService:
    return SourcePlanningService(
        llm_service=llm or _StubLLMService(reply),  # type: ignore[arg-type]
        availability_checker=checker,  # type: ignore[arg-type]
        batch_size=batch_size,
    )


# ----------------------------------------------------------------------------------------- the model


def test_queries_are_cleaned_deduplicated_and_blanks_dropped() -> None:
    suggestion = SceneSourceSuggestion(
        scene_number=1,
        source=SuggestedSource.STOCK,
        queries=["  city   traffic ", "City traffic", "", "busy street."],
        source_hash="h",
    )

    assert suggestion.queries == ["city traffic", "busy street"]


def test_a_suggestion_needs_a_positive_scene_and_a_hash() -> None:
    with pytest.raises(ValidationError):
        SceneSourceSuggestion(
            scene_number=0, source=SuggestedSource.AI, source_hash="h"
        )

    with pytest.raises(ValidationError):
        SceneSourceSuggestion(scene_number=1, source=SuggestedSource.AI, source_hash="")


def test_upsert_replaces_the_same_scene_and_keeps_order() -> None:
    plan = SceneSourcePlan()
    plan.upsert(
        [
            SceneSourceSuggestion(
                scene_number=n, source=SuggestedSource.AI, source_hash="a"
            )
            for n in (3, 1)
        ]
    )
    plan.upsert(
        [
            SceneSourceSuggestion(
                scene_number=1, source=SuggestedSource.STOCK, source_hash="b"
            )
        ]
    )

    assert [s.scene_number for s in plan.suggestions] == [1, 3]
    assert plan.suggestion_for(1).source == SuggestedSource.STOCK  # type: ignore[union-attr]


def test_a_changed_source_hash_makes_the_advice_out_of_date() -> None:
    plan = SceneSourcePlan()
    plan.upsert(
        [
            SceneSourceSuggestion(
                scene_number=1, source=SuggestedSource.STOCK, source_hash="old"
            )
        ]
    )

    assert plan.current_for(1, "old") is not None
    assert plan.current_for(1, "new") is None
    assert plan.current_for(2, "old") is None


def test_a_new_job_has_an_empty_plan() -> None:
    assert _job().source_plan.suggestions == []


# ---------------------------------------------------------------------------------------- staleness


def test_editing_a_scene_changes_its_hash_but_not_its_neighbours() -> None:
    job = _job()
    before = {n: scene_source_hash(job, n) for n in (1, 2)}
    job.scenes[0].narration = "Something quite different."

    assert scene_source_hash(job, 1) != before[1]
    assert scene_source_hash(job, 2) == before[2]


def test_changing_the_video_shape_changes_the_hash() -> None:
    job = _job()
    before = scene_source_hash(job, 1)
    job.aspect_ratio = AspectRatio.PORTRAIT

    assert scene_source_hash(job, 1) != before


# ---------------------------------------------------------------------------------- drawn-style rule


@pytest.mark.parametrize(
    ("line", "drawn"),
    [
        ("Hand-drawn anime look", True),
        ("2D cartoon with bold outlines", True),
        ("Photorealistic documentary footage", False),
        ("Photorealistic, never animated or illustrated", False),
        ("", False),
    ],
)
def test_drawn_style_detection(line: str, drawn: bool) -> None:
    assert is_drawn_style(_job(style_line=line)) is drawn


# ---------------------------------------------------------------------------------------- the advice


def test_advice_without_a_stock_source_makes_no_availability_claim() -> None:
    suggestions = _service().suggest(_job())
    by_scene = {s.scene_number: s for s in suggestions}

    assert by_scene[1].source == SuggestedSource.STOCK
    assert by_scene[1].best_query == "city traffic aerial"
    assert by_scene[1].checked is False
    assert by_scene[1].stock_match_count is None
    assert by_scene[2].source == SuggestedSource.AI
    assert by_scene[2].queries == []  # "none" is not a search phrase
    assert by_scene[3].source == SuggestedSource.EITHER


def test_a_stock_scene_with_matches_reports_the_best_query_and_count() -> None:
    checker = _Checker({"city traffic aerial": 14})
    by_scene = {s.scene_number: s for s in _service(checker=checker).suggest(_job())}

    assert by_scene[1].checked is True
    assert by_scene[1].stock_match_count == 14
    assert by_scene[1].best_query == "city traffic aerial"
    assert "busy street" not in checker.asked  # enough found, so no second search


def test_a_weak_first_query_tries_the_second_and_keeps_the_better() -> None:
    checker = _Checker({"city traffic aerial": 1, "busy street": 9})
    by_scene = {s.scene_number: s for s in _service(checker=checker).suggest(_job())}

    assert by_scene[1].best_query == "busy street"
    assert by_scene[1].stock_match_count == 9


def test_a_stock_scene_with_no_matches_becomes_ai() -> None:
    checker = _Checker({})
    by_scene = {s.scene_number: s for s in _service(checker=checker).suggest(_job())}

    assert by_scene[1].source == SuggestedSource.AI
    assert by_scene[1].checked is True
    assert by_scene[1].stock_match_count == 0
    assert "found nothing" in by_scene[1].reason


def test_an_unsearchable_source_leaves_the_advice_unchecked() -> None:
    by_scene = {
        s.scene_number: s
        for s in _service(checker=_Checker({"city traffic aerial": None})).suggest(
            _job()
        )
    }

    assert by_scene[1].source == SuggestedSource.STOCK
    assert by_scene[1].checked is False


def test_a_drawn_project_is_told_stock_will_not_match() -> None:
    llm = _StubLLMService(_REPLY)
    suggestions = _service(llm=llm).suggest(_job(style_line="Hand-drawn anime look"))

    assert all(s.source == SuggestedSource.AI for s in suggestions)
    assert [s.style_mismatch for s in suggestions] == [True, False, True]
    assert "DRAWN" in llm.requests[0].prompt


def test_only_the_asked_scenes_are_planned() -> None:
    llm = _StubLLMService(_REPLY)
    suggestions = _service(llm=llm).suggest(_job(), [1])

    assert [s.scene_number for s in suggestions] == [1]
    assert "SCENE 2" not in llm.requests[0].prompt


def test_scenes_are_sent_in_batches() -> None:
    llm = _StubLLMService(_REPLY)
    _service(llm=llm, batch_size=2).suggest(_job(3))

    assert len(llm.requests) == 2


def test_reply_for_scenes_never_asked_about_is_ignored() -> None:
    reply = "SCENE: 9\nSOURCE: stock\nREASON: x\nQUERIES: a b"
    suggestions = _service(reply).suggest(_job())

    assert suggestions == []


def test_a_garbled_source_word_skips_only_that_scene() -> None:
    reply = _REPLY.replace("SOURCE: ai", "SOURCE: maybe")
    numbers = [s.scene_number for s in _service(reply).suggest(_job())]

    assert numbers == [1, 3]


def test_progress_is_reported_per_scene() -> None:
    seen: list[tuple[int, int]] = []
    _service().suggest(
        _job(), on_progress=lambda done, total: seen.append((done, total))
    )

    assert seen == [(1, 3), (2, 3), (3, 3)]


def test_every_batch_failing_raises_a_readable_error() -> None:
    with pytest.raises(RuntimeError, match="Provider unavailable"):
        _service(llm=_StubLLMService(success=False)).suggest(_job())


def test_no_scenes_is_an_error() -> None:
    with pytest.raises(ValueError, match="no scenes"):
        _service().suggest(_job(), [99])


# ------------------------------------------------------------------------- the real-search checker


def test_the_checker_reports_none_without_any_real_stock_source() -> None:
    from src.services.asset_search_service import AssetSearchService

    checker = AssetSearchAvailabilityChecker(AssetSearchService())

    assert checker.has_real_source() is False
    assert checker.count_matches("sky", portrait=False, minimum_seconds=4) is None
    assert (
        AssetSearchAvailabilityChecker(None).count_matches(
            "sky", portrait=False, minimum_seconds=4
        )
        is None
    )


def test_the_checker_counts_only_clips_of_the_right_shape_and_length() -> None:
    from src.services.asset_search_service import AssetSearchResult, AssetType

    def clip(width: int, height: int, seconds: float) -> AssetSearchResult:
        return AssetSearchResult(
            asset_type=AssetType.VIDEO,
            provider="Pexels",
            title="t",
            file_url="http://x/y.mp4",
            width=width,
            height=height,
            duration_seconds=seconds,
        )

    class _Provider:
        provider_name = "Pexels"

    class _Stock:
        providers = [_Provider()]

    class _Search:
        stock_search_service = _Stock()

        def search(
            self, asset_type: AssetType, query: str, *, limit: int
        ) -> list[AssetSearchResult]:
            return [
                clip(1920, 1080, 10),  # fits landscape
                clip(1080, 1920, 10),  # portrait
                clip(1920, 1080, 2),  # too short
                clip(1280, 720, 8),  # fits landscape
            ]

    checker = AssetSearchAvailabilityChecker(_Search())

    assert checker.count_matches("sky", portrait=False, minimum_seconds=4) == 2
    assert checker.count_matches("sky", portrait=True, minimum_seconds=4) == 1
