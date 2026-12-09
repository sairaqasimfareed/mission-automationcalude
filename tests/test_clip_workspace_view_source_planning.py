"""The Clips tab's stock-or-AI suggestions (2026-12-09): the buttons, the per-scene line, selecting the stock
scenes, and using the planner's short search phrase."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import time  # noqa: E402
from collections.abc import Iterator  # noqa: E402
from pathlib import Path  # noqa: E402

import pytest  # noqa: E402
from PySide6.QtWidgets import QApplication, QCheckBox, QLabel, QPushButton  # noqa: E402

from src.desktop.views.clip_workspace_view import ClipWorkspaceView  # noqa: E402
from src.models.scene import Scene  # noqa: E402
from src.models.source_suggestion import (  # noqa: E402
    SceneSourceSuggestion,
    SuggestedSource,
)
from src.models.video_job import VideoJob  # noqa: E402
from src.services.source_planning_service import scene_source_hash  # noqa: E402
from tests.test_clip_workspace_view_scene_generation import (  # noqa: E402
    _asset_workflow_service,
    _FakeJobStore,
)


@pytest.fixture(scope="module")
def qapp() -> Iterator[QApplication]:
    app = QApplication.instance() or QApplication([])

    yield app  # type: ignore[misc]


class _FakePlanner:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.asked: list[list[int] | None] = []

    def suggest(
        self, job: VideoJob, scene_numbers: list[int] | None = None
    ) -> list[SceneSourceSuggestion]:
        self.asked.append(scene_numbers)

        if self.fail:
            raise RuntimeError(
                "Planning the clip sources failed: Provider unavailable."
            )

        return [
            SceneSourceSuggestion(
                scene_number=scene.scene_number,
                source=SuggestedSource.STOCK,
                reason="Generic footage.",
                queries=["city traffic"],
                best_query="city traffic",
                stock_match_count=7,
                checked=True,
                source_hash=scene_source_hash(job, scene.scene_number),
            )
            for scene in job.scenes
            if scene_numbers is None or scene.scene_number in scene_numbers
        ]


def _job(scenes: int = 3) -> VideoJob:
    job = VideoJob(project_name="P", channel_name="C", niche="n", topic="t")
    job.scenes = [
        Scene(
            scene_number=n,
            title=f"Scene {n}",
            narration=f"Narration for scene {n}.",
            visual_prompt=f"Visual prompt for scene {n}.",
            estimated_duration_seconds=8,
        )
        for n in range(1, scenes + 1)
    ]

    return job


def _view(
    job: VideoJob, planner: _FakePlanner | None = None, *, with_factory: bool = True
) -> tuple[ClipWorkspaceView, _FakeJobStore]:
    store = _FakeJobStore(job)
    view = ClipWorkspaceView(
        job_store=store,  # type: ignore[arg-type]
        asset_workflow_service=_asset_workflow_service(),
        on_change=lambda: view.refresh(job),
        source_planning_service_factory=(
            (lambda: planner or _FakePlanner()) if with_factory else None  # type: ignore[arg-type,return-value]
        ),
    )
    view.set_job(job.id)
    view.refresh(job)

    return view, store


def _button(view: ClipWorkspaceView, starts: str) -> QPushButton:
    matches = [b for b in view.findChildren(QPushButton) if b.text().startswith(starts)]
    assert matches, f"no button starting with {starts!r}"

    return matches[0]


def _texts(view: ClipWorkspaceView) -> str:
    return "\n".join(label.text() for label in view.findChildren(QLabel))


def _wait_until_planning_done(view: ClipWorkspaceView, qapp: QApplication) -> None:
    deadline = time.monotonic() + 10

    while view._planning_job_ids and time.monotonic() < deadline:  # noqa: SLF001
        qapp.processEvents()
        time.sleep(0.01)

    qapp.processEvents()
    assert not view._planning_job_ids  # noqa: SLF001


def _plan(job: VideoJob, source: SuggestedSource, number: int, **kw: object) -> None:
    job.source_plan.upsert(
        [
            SceneSourceSuggestion(
                scene_number=number,
                source=source,
                reason="Because.",
                queries=["city traffic"],
                best_query="city traffic",
                source_hash=scene_source_hash(job, number),
                **kw,  # type: ignore[arg-type]
            )
        ]
    )


def test_the_suggest_buttons_exist_and_are_enabled(qapp: QApplication) -> None:
    view, _ = _view(_job())

    assert _button(view, "Suggest sources for all scenes").isEnabled()
    assert (
        len([b for b in view.findChildren(QPushButton) if b.text() == "Suggest source"])
        == 3
    )
    assert not _button(view, "Select the 0 scene").isEnabled()


def test_without_a_planner_the_buttons_are_off_and_say_why(qapp: QApplication) -> None:
    view, _ = _view(_job(), with_factory=False)

    assert not _button(view, "Suggest sources for all scenes").isEnabled()
    assert "not available in this install" in _texts(view)


def test_suggest_for_all_scenes_stores_the_advice_on_the_job(
    qapp: QApplication,
) -> None:
    job = _job()
    planner = _FakePlanner()
    view, store = _view(job, planner)

    _button(view, "Suggest sources for all scenes").click()
    _wait_until_planning_done(view, qapp)

    assert planner.asked == [None]
    assert [s.scene_number for s in job.source_plan.suggestions] == [1, 2, 3]
    assert store.added  # saved
    assert "3 can use stock" in _texts(view)
    assert "7 matches for 'city traffic'" in _texts(view)


def test_suggest_for_one_scene_plans_only_that_scene(qapp: QApplication) -> None:
    job = _job()
    planner = _FakePlanner()
    view, _ = _view(job, planner)

    [b for b in view.findChildren(QPushButton) if b.text() == "Suggest source"][
        1
    ].click()
    _wait_until_planning_done(view, qapp)

    assert planner.asked == [[2]]
    assert [s.scene_number for s in job.source_plan.suggestions] == [2]


def test_a_failed_suggestion_shows_the_reason_and_keeps_the_view_usable(
    qapp: QApplication,
) -> None:
    job = _job()
    view, _ = _view(job, _FakePlanner(fail=True))

    _button(view, "Suggest sources for all scenes").click()
    _wait_until_planning_done(view, qapp)

    assert "Provider unavailable" in _texts(view)
    assert job.source_plan.suggestions == []
    assert _button(view, "Suggest sources for all scenes").isEnabled()


def test_an_edited_scene_shows_its_old_advice_as_out_of_date(
    qapp: QApplication,
) -> None:
    job = _job()
    _plan(job, SuggestedSource.STOCK, 1)
    job.scenes[0].narration = "Completely different words."
    view, _ = _view(job)

    assert "out of date" in _texts(view)
    assert not _button(view, "Select the 0 scene").isEnabled()


def test_the_select_button_ticks_the_stock_scenes_only(qapp: QApplication) -> None:
    job = _job()
    _plan(job, SuggestedSource.STOCK, 1)
    _plan(job, SuggestedSource.AI, 2)
    _plan(job, SuggestedSource.EITHER, 3)
    view, _ = _view(job)

    _button(view, "Select the 1 scene").click()

    boxes = {
        c.text()[:2]: c.isChecked()
        for c in view.findChildren(QCheckBox)
        if c.text().startswith("#")
    }
    assert boxes == {"#1": True, "#2": False, "#3": False}


def test_use_stock_is_offered_for_stock_and_either_but_not_ai(
    qapp: QApplication,
) -> None:
    job = _job()
    _plan(job, SuggestedSource.STOCK, 1)
    _plan(job, SuggestedSource.AI, 2)
    _plan(job, SuggestedSource.EITHER, 3)
    view, _ = _view(job)

    assert (
        len([b for b in view.findChildren(QPushButton) if b.text() == "Use stock"]) == 2
    )


def test_a_drawn_style_scene_shows_the_warning_text(qapp: QApplication) -> None:
    job = _job()
    _plan(job, SuggestedSource.AI, 1, style_mismatch=True)
    view, _ = _view(job)

    assert "Suggested: AI clip" in _texts(view)


def test_the_planned_short_phrase_replaces_the_long_visual_prompt(
    qapp: QApplication,
) -> None:
    job = _job()
    _plan(job, SuggestedSource.STOCK, 1)
    view, _ = _view(job)

    view._apply_planned_queries(job, [1])  # noqa: SLF001

    assert job.scenes[0].stock_query == "city traffic"


def test_a_search_text_the_operator_typed_is_never_overwritten(
    qapp: QApplication,
) -> None:
    job = _job()
    job.scenes[0].stock_query = "my own words"
    _plan(job, SuggestedSource.STOCK, 1)
    view, _ = _view(job)

    view._apply_planned_queries(job, [1])  # noqa: SLF001

    assert job.scenes[0].stock_query == "my own words"


def test_an_ai_scene_keeps_its_search_text(qapp: QApplication) -> None:
    job = _job()
    _plan(job, SuggestedSource.AI, 1)
    view, _ = _view(job)

    view._apply_planned_queries(job, [1])  # noqa: SLF001

    assert job.scenes[0].stock_query is None


# ------------------------------------------------------------------------------ the stock picker


def _picker_view(
    tmp_path: Path,
    clips: list[tuple[str, int, int, float]],
    job: VideoJob | None = None,
) -> tuple[ClipWorkspaceView, VideoJob]:
    from tests.test_stock_candidate_ranking import _ManyResultsProvider, _workflow

    job = job or _job(2)
    store = _FakeJobStore(job)
    view = ClipWorkspaceView(
        job_store=store,  # type: ignore[arg-type]
        asset_workflow_service=_workflow(tmp_path, _ManyResultsProvider(clips)),
        on_change=lambda: view.refresh(job),
    )
    view.set_job(job.id)
    view.refresh(job)

    return view, job


_PICKER_CLIPS = [
    ("poor", 1080, 1920, 3.0),
    ("good", 1920, 1080, 10.0),
    ("also", 1920, 1080, 12.0),
]


def test_every_scene_has_a_choose_stock_button(
    qapp: QApplication, tmp_path: Path
) -> None:
    view, _ = _picker_view(tmp_path, _PICKER_CLIPS)

    assert (
        len(
            [b for b in view.findChildren(QPushButton) if b.text() == "Choose stock..."]
        )
        == 2
    )


def test_choosing_a_candidate_assigns_exactly_that_clip(
    qapp: QApplication, tmp_path: Path
) -> None:
    view, job = _picker_view(tmp_path, _PICKER_CLIPS)
    shown: list[list[str]] = []

    def fake_dialog(scene: Scene, candidates: list, needed: float | None) -> int | None:  # type: ignore[type-arg]
        shown.append([c.provider_asset_id for c in candidates])

        return 1  # the second best

    view._open_stock_dialog = fake_dialog  # type: ignore[method-assign]  # noqa: SLF001
    view._handle_choose_stock(1)  # noqa: SLF001

    assert shown == [["good", "also", "poor"]]  # best fit first
    assert job.scene_asset_states[0].selected_candidate.provider_asset_id == "also"  # type: ignore[union-attr]
    assert len(job.video_clips) == 1


def test_cancelling_the_picker_assigns_nothing(
    qapp: QApplication, tmp_path: Path
) -> None:
    view, job = _picker_view(tmp_path, _PICKER_CLIPS)
    view._open_stock_dialog = lambda scene, candidates, needed: None  # type: ignore[method-assign,assignment,misc]  # noqa: SLF001

    view._handle_choose_stock(1)  # noqa: SLF001

    assert job.video_clips == []


def test_a_search_with_no_results_tells_the_operator_instead_of_opening_the_picker(
    qapp: QApplication, tmp_path: Path
) -> None:
    from unittest.mock import patch

    view, job = _picker_view(tmp_path, [])
    opened: list[int] = []
    view._open_stock_dialog = lambda *a: opened.append(1)  # type: ignore[method-assign,assignment,misc]  # noqa: SLF001

    with patch("src.desktop.views.clip_workspace_view.QMessageBox.information") as info:
        view._handle_choose_stock(1)  # noqa: SLF001

    assert opened == []
    assert "No matching stock footage" in info.call_args.args[2]


def test_bulk_assign_lists_the_weak_matches_to_review(
    qapp: QApplication, tmp_path: Path
) -> None:
    from unittest.mock import patch

    view, job = _picker_view(tmp_path, [("tiny", 1920, 1080, 2.0)], _job(1))

    with patch("src.desktop.views.clip_workspace_view.QMessageBox.information") as info:
        view._assign_stock(job, [1])  # noqa: SLF001

    text = info.call_args.args[2]
    assert "Assigned: 1" in text
    assert "worth a look" in text
    assert "too short" in text


def test_the_picker_dialog_shows_notes_weak_warning_and_at_most_five(
    qapp: QApplication,
) -> None:
    from src.desktop.views.stock_candidates_dialog import StockCandidatesDialog
    from src.services.stock_candidate_ranking import RankingContext, apply_ranking
    from tests.test_stock_candidate_ranking import _candidate

    candidates = apply_ranking(
        [_candidate(f"c{n}", seconds=2 if n == 0 else 10) for n in range(7)],
        RankingContext(portrait=False, needed_seconds=9.0, query="city traffic"),
    )
    dialog = StockCandidatesDialog(
        None, scene_label="scene 1", candidates=candidates, needed_seconds=9.0
    )
    picked: list[int] = []
    dialog.chosen.connect(picked.append)
    texts = "\n".join(label.text() for label in dialog.findChildren(QLabel))
    use_buttons = [
        b for b in dialog.findChildren(QPushButton) if b.text() == "Use this clip"
    ]

    assert len(use_buttons) == 5
    assert "2 more weaker matches not shown" in texts
    assert "right shape" in texts

    use_buttons[2].click()

    assert picked == [2]


def test_suggest_for_the_selected_scenes_plans_only_those(qapp: QApplication) -> None:
    job = _job(4)
    planner = _FakePlanner()
    view, _ = _view(job, planner)

    assert not _button(view, "Suggest sources for 0 selected").isEnabled()

    view._selected_scene_numbers = {2, 4}  # noqa: SLF001
    view.refresh(job)
    button = _button(view, "Suggest sources for 2 selected")

    assert button.isEnabled()

    button.click()
    _wait_until_planning_done(view, qapp)

    assert planner.asked == [[2, 4]]
    assert [s.scene_number for s in job.source_plan.suggestions] == [2, 4]
