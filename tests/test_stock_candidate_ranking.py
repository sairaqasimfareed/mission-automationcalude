"""Ranking stock candidates for a scene (2026-12-09): shape, length, sharpness, repeats; and the bulk and
one-scene assignment that use it."""

from __future__ import annotations

from pathlib import Path

from src.models.asset_index import AssetIndex
from src.models.asset_state import AssetCandidate
from src.models.bulk_stock_assignment import BulkStockAssignmentEntryStatus
from src.models.media_strategy import SceneSourceType
from src.models.scene import Scene
from src.models.specification_enums import AspectRatio
from src.models.video_job import VideoJob
from src.providers.dry_run_stock_download_opener import dry_run_stock_download_opener
from src.providers.stock_footage_provider import StockFootageProvider
from src.services.asset_decision_service import AssetDecisionService
from src.services.asset_manager import AssetManager
from src.services.asset_search_service import AssetSearchService
from src.services.bulk_stock_assignment_service import BulkStockAssignmentService
from src.services.clip_length_fix import needed_clip_seconds
from src.services.local_asset_search_service import LocalAssetSearchService
from src.services.scene_asset_workflow_service import SceneAssetWorkflowService
from src.services.stock_acquisition_service import StockAcquisitionService
from src.services.stock_asset_storage_service import StockAssetStorageService
from src.services.stock_candidate_ranking import (
    RankingContext,
    apply_ranking,
    context_for_scene,
    rank_candidates,
)
from src.services.stock_download_service import StockDownloadService
from src.services.stock_search_service import (
    StockSearchRequest,
    StockSearchResponse,
    StockSearchResult,
    StockSearchService,
)
from src.services.visual_asset_router import VisualAssetRouter


def _candidate(
    asset_id: str,
    *,
    width: int = 1920,
    height: int = 1080,
    seconds: float = 10.0,
    title: str = "city traffic",
) -> AssetCandidate:
    return AssetCandidate(
        title=title,
        source_type=SceneSourceType.STOCK_FOOTAGE,
        provider="Pexels",
        provider_asset_id=asset_id,
        width=width,
        height=height,
        duration_seconds=seconds,
        source_url=f"https://x/{asset_id}.mp4",
    )


_LANDSCAPE = RankingContext(portrait=False, needed_seconds=9.0, query="city traffic")


def _order(candidates: list[AssetCandidate], context: RankingContext) -> list[str]:
    return [c.provider_asset_id or "" for c in apply_ranking(candidates, context)]


# ---------------------------------------------------------------------------------------- the ranking


def test_the_right_shape_beats_the_wrong_one() -> None:
    order = _order(
        [_candidate("tall", width=1080, height=1920), _candidate("wide")], _LANDSCAPE
    )

    assert order == ["wide", "tall"]


def test_a_vertical_video_prefers_vertical_clips() -> None:
    context = RankingContext(portrait=True, needed_seconds=9.0, query="x")

    assert _order(
        [_candidate("wide"), _candidate("tall", width=1080, height=1920)], context
    ) == ["tall", "wide"]


def test_a_clip_that_covers_the_scene_beats_a_shorter_one() -> None:
    order = _order(
        [_candidate("short", seconds=4), _candidate("fits", seconds=12)], _LANDSCAPE
    )

    assert order == ["fits", "short"]


def test_a_huge_clip_ranks_below_one_close_to_the_length_needed() -> None:
    order = _order(
        [_candidate("huge", seconds=120), _candidate("close", seconds=14)], _LANDSCAPE
    )

    assert order == ["close", "huge"]


def test_a_low_resolution_clip_ranks_lower() -> None:
    order = _order(
        [_candidate("soft", width=640, height=360), _candidate("sharp")], _LANDSCAPE
    )

    assert order == ["sharp", "soft"]


def test_equal_clips_keep_the_providers_own_order() -> None:
    assert _order([_candidate("a"), _candidate("b"), _candidate("c")], _LANDSCAPE) == [
        "a",
        "b",
        "c",
    ]


def test_a_clip_another_scene_uses_is_demoted_and_flagged() -> None:
    context = RankingContext(
        portrait=False,
        needed_seconds=9.0,
        query="city traffic",
        used_elsewhere={("Pexels", "a"): 4},
    )
    ranked = rank_candidates([_candidate("a"), _candidate("b")], context)

    assert [r.candidate.provider_asset_id for r in ranked] == ["b", "a"]
    assert "already used in scene 4" in ranked[1].notes
    assert ranked[1].weak is True
    assert ranked[0].weak is False


def test_a_clip_that_is_too_short_is_called_weak_with_the_reason() -> None:
    ranked = rank_candidates([_candidate("tiny", seconds=2)], _LANDSCAPE)

    assert ranked[0].weak is True
    assert any("too short" in note for note in ranked[0].notes)


def test_an_unknown_scene_need_is_not_judged() -> None:
    ranked = rank_candidates([_candidate("a")], RankingContext())

    assert all("short" not in note for note in ranked[0].notes)


def test_scores_stay_between_zero_and_a_hundred() -> None:
    context = RankingContext(
        portrait=True, needed_seconds=9, used_elsewhere={("Pexels", "a"): 1}
    )

    for item in rank_candidates([_candidate("a", seconds=1), _candidate("b")], context):
        assert 0.0 <= item.score <= 100.0


def test_apply_ranking_stores_score_notes_and_weak_flag_on_the_candidate() -> None:
    [first] = apply_ranking([_candidate("a", seconds=2)], _LANDSCAPE)

    assert first.score > 0
    assert first.weak_match is True
    assert first.ranking_notes


def test_a_candidate_never_ranked_has_empty_notes() -> None:
    assert _candidate("a").ranking_notes == []
    assert _candidate("a").weak_match is False


def test_context_reads_shape_length_and_the_clips_other_scenes_use() -> None:
    job = _job(3)
    job.aspect_ratio = AspectRatio.PORTRAIT
    job.scenes[0].real_narration_duration_seconds = 7.0
    other = _candidate("used")
    state = _state_for(job, 2, other)
    context = context_for_scene(job, job.scenes[0], {2: state})

    assert context.portrait is True
    assert context.needed_seconds == needed_clip_seconds(job, job.scenes[0])
    assert context.needed_seconds > 7.0  # the voice plus the crossfade
    assert context.used_elsewhere == {("Pexels", "used"): 2}


# ----------------------------------------------------------------- bulk and one-scene assignment


class _ManyResultsProvider:
    """A stock source that returns a fixed list of clips of differing fit."""

    provider_name = "Pexels"

    def __init__(self, clips: list[tuple[str, int, int, float]]) -> None:
        self.clips = clips

    def health_check(self) -> bool:
        return True

    def search(self, request: StockSearchRequest) -> StockSearchResponse:
        results = [
            StockSearchResult(
                provider=self.provider_name,
                provider_asset_id=asset_id,
                title=request.query,
                file_url=f"https://example.com/{asset_id}.mp4",
                thumbnail_url=f"https://example.com/{asset_id}.jpg",
                license_type="royalty_free",
                duration_seconds=seconds,
                width=width,
                height=height,
            )
            for asset_id, width, height, seconds in self.clips
        ]

        return StockSearchResponse(
            provider=self.provider_name,
            query=request.query,
            results=results,
            page=1,
            per_page=request.per_page,
            total_results=len(results),
            has_more=False,
        )


def _workflow(
    tmp_path: Path, provider: _ManyResultsProvider
) -> SceneAssetWorkflowService:
    search = AssetSearchService(
        stock_search_service=StockSearchService(providers=[provider])
    )
    router = VisualAssetRouter(
        providers=[
            StockFootageProvider(
                asset_search_service=search,
                stock_acquisition_service=StockAcquisitionService(
                    download_service=StockDownloadService(
                        temporary_directory=tmp_path / "downloads",
                        opener=dry_run_stock_download_opener,
                    ),
                    storage_service=StockAssetStorageService(
                        storage_root=tmp_path / "storage", asset_index=AssetIndex()
                    ),
                ),
            )
        ]
    )

    return SceneAssetWorkflowService(
        asset_manager=AssetManager(LocalAssetSearchService(AssetIndex())),
        decision_service=AssetDecisionService(),
        asset_search_service=search,
        visual_asset_router=router,
    )


def _job(scenes: int = 2) -> VideoJob:
    job = VideoJob(project_name="P", channel_name="C", niche="n", topic="t")
    job.scenes = [
        Scene(
            scene_number=n,
            title=f"Scene {n}",
            narration="Narration.",
            visual_prompt="A visual.",
            estimated_duration_seconds=8,
        )
        for n in range(1, scenes + 1)
    ]

    return job


def _state_for(job: VideoJob, number: int, chosen: AssetCandidate):  # type: ignore[no-untyped-def]
    from src.models.asset_state import SceneAssetState

    scene = job.scenes[number - 1]
    state = SceneAssetState(scene_id=str(scene.id), scene_number=number)
    state.selected_candidate = chosen

    return state


# a poor first result (vertical, tiny), then a good one
_CLIPS = [
    ("poor", 1080, 1920, 3.0),
    ("good", 1920, 1080, 10.0),
    ("also", 1920, 1080, 12.0),
]


def test_bulk_assign_picks_the_best_fit_not_the_providers_first(tmp_path: Path) -> None:
    job = _job(1)
    service = BulkStockAssignmentService(
        asset_workflow_service=_workflow(tmp_path, _ManyResultsProvider(_CLIPS))
    )

    result = service.assign(job=job, scene_numbers=[1])

    assert result.assigned_count == 1
    assert job.scene_asset_states[0].selected_candidate.provider_asset_id == "good"  # type: ignore[union-attr]
    assert result.review_entries == []


def test_bulk_assign_does_not_reuse_one_clip_across_scenes(tmp_path: Path) -> None:
    job = _job(2)
    service = BulkStockAssignmentService(
        asset_workflow_service=_workflow(tmp_path, _ManyResultsProvider(_CLIPS))
    )

    service.assign(job=job, scene_numbers=[1, 2])
    chosen = {
        state.scene_number: state.selected_candidate.provider_asset_id  # type: ignore[union-attr]
        for state in job.scene_asset_states
    }

    assert chosen == {1: "good", 2: "also"}


def test_a_scene_with_only_weak_clips_is_assigned_and_listed_for_review(
    tmp_path: Path,
) -> None:
    job = _job(1)
    service = BulkStockAssignmentService(
        asset_workflow_service=_workflow(
            tmp_path, _ManyResultsProvider([("tiny", 1920, 1080, 2.0)])
        )
    )

    result = service.assign(job=job, scene_numbers=[1])

    assert result.assigned_count == 1
    assert [e.scene_number for e in result.review_entries] == [1]
    assert "too short" in (result.review_entries[0].review_note or "")


def test_find_candidates_returns_them_best_first_and_assigns_nothing(
    tmp_path: Path,
) -> None:
    job = _job(1)
    service = BulkStockAssignmentService(
        asset_workflow_service=_workflow(tmp_path, _ManyResultsProvider(_CLIPS))
    )

    found = service.find_candidates(job=job, scene_number=1)

    assert not isinstance(found, str)
    assert [c.provider_asset_id for c in found.stock_candidates] == [
        "good",
        "also",
        "poor",
    ]
    assert job.video_clips == []


def test_assign_choice_uses_the_candidate_the_operator_picked(tmp_path: Path) -> None:
    job = _job(1)
    service = BulkStockAssignmentService(
        asset_workflow_service=_workflow(tmp_path, _ManyResultsProvider(_CLIPS))
    )
    found = service.find_candidates(job=job, scene_number=1)
    assert not isinstance(found, str)

    entry = service.assign_choice(
        job=job, scene_number=1, searched_state=found, candidate_index=1
    )

    assert entry.status == BulkStockAssignmentEntryStatus.ASSIGNED
    assert job.scene_asset_states[0].selected_candidate.provider_asset_id == "also"  # type: ignore[union-attr]
    assert len(job.video_clips) == 1


def test_assign_choice_refuses_a_position_that_does_not_exist(tmp_path: Path) -> None:
    job = _job(1)
    service = BulkStockAssignmentService(
        asset_workflow_service=_workflow(tmp_path, _ManyResultsProvider(_CLIPS))
    )
    found = service.find_candidates(job=job, scene_number=1)
    assert not isinstance(found, str)

    entry = service.assign_choice(
        job=job, scene_number=1, searched_state=found, candidate_index=9
    )

    assert entry.status == BulkStockAssignmentEntryStatus.FAILED
    assert job.video_clips == []


def test_find_candidates_explains_a_search_with_no_results(tmp_path: Path) -> None:
    job = _job(1)
    service = BulkStockAssignmentService(
        asset_workflow_service=_workflow(tmp_path, _ManyResultsProvider([]))
    )

    found = service.find_candidates(job=job, scene_number=1)

    assert isinstance(found, str)
    assert "No matching stock footage" in found


def test_find_candidates_refuses_a_locked_scene_and_an_unknown_one(
    tmp_path: Path,
) -> None:
    job = _job(1)
    job.scenes[0].source_locked = True
    service = BulkStockAssignmentService(
        asset_workflow_service=_workflow(tmp_path, _ManyResultsProvider(_CLIPS))
    )

    assert "locked" in str(service.find_candidates(job=job, scene_number=1))
    assert "No scene 7" in str(service.find_candidates(job=job, scene_number=7))
