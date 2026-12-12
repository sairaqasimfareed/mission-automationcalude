"""Timeline tab controls: choices are stored per scene, apply to all, and the card builds (2026-12-12)."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PySide6.QtWidgets import QApplication, QComboBox, QPushButton  # noqa: E402

from src.desktop.job_store import InMemoryJobStore  # noqa: E402
from src.desktop.views.editing_timeline_view import EditingTimelineView  # noqa: E402
from src.desktop.views.smart_edit_card import chosen, set_choice  # noqa: E402
from src.models.scene import Scene  # noqa: E402
from src.models.video_job import VideoJob  # noqa: E402


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    return QApplication.instance() or QApplication([])  # type: ignore[return-value]


def _job() -> VideoJob:
    job = VideoJob(project_name="P", channel_name="C", niche="n", topic="t")
    job.scenes = [
        Scene(
            scene_number=n,
            title=f"S{n}",
            narration=f"Line {n}.",
            visual_prompt="p",
            estimated_duration_seconds=4,
        )
        for n in (1, 2, 3)
    ]

    return job


@pytest.mark.parametrize(
    "slot,preset",
    [
        ("camera", "camera.pan_left"),
        ("transition", "transition.zoom_in"),
        ("filter", "visual.noir"),
        ("effect", "animation.punch_in"),
        ("effect", "visual.soft_glow"),
        ("music", "music.none"),
    ],
)
def test_a_choice_is_remembered_and_can_be_taken_back(slot: str, preset: str) -> None:
    job = _job()

    set_choice(job, 2, slot, preset)
    assert chosen(job.scene_editing_overrides.get(2), slot) == preset

    set_choice(job, 2, slot, None)
    assert 2 not in job.scene_editing_overrides


def test_the_card_offers_every_scene_and_apply_to_all_reaches_every_cut(
    qapp: QApplication,
) -> None:
    store = InMemoryJobStore()
    job = _job()
    store.add(job)
    view = EditingTimelineView(job_store=store, on_change=lambda: None)
    view.set_job(job.id)
    view.refresh(job)

    names = [c.accessibleName() for c in view.findChildren(QComboBox)]
    assert "Filter for scene 3" in names
    assert "Transition to next scene for scene 3" not in names  # nothing follows it
    texts = [b.text() for b in view.findChildren(QPushButton)]
    assert "Preview this cut" in texts and "Suggest for all scenes" in texts

    view.smart_edit._choose_all("transition", "transition.blur")

    assert sorted(job.scene_editing_overrides) == [1, 2]
