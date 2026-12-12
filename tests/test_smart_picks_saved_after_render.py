"""The picks made during a render survive an app restart (2026-12-12)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from src.desktop.job_store import JsonJobStore
from src.desktop.views.render_workspace_view import RenderWorkspaceView
from src.models.smart_edit import SceneEditChoice, SmartEditPlan
from src.models.video_job import VideoJob


def test_the_picks_made_during_a_render_are_written_to_disk(tmp_path: Path) -> None:
    store = JsonJobStore(storage_root=tmp_path)
    job = VideoJob(project_name="P", channel_name="C", niche="n", topic="t")
    store.add(job)
    rendered = job.model_copy(deep=True)
    rendered.smart_edit_plan = SmartEditPlan(
        choices=[SceneEditChoice(scene_number=1, filter="noir")],
        scenes_hash="h",
        genre_id="genre.history",
    )

    RenderWorkspaceView._keep_smart_picks(
        SimpleNamespace(_job_store=store), job.id, rendered  # type: ignore[arg-type]
    )

    reloaded = JsonJobStore(storage_root=tmp_path).get(job.id)
    assert reloaded is not None and reloaded.smart_edit_plan == rendered.smart_edit_plan
