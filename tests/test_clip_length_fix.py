"""A stock or uploaded clip shorter than its scene (2026-12-09): the slowdown (at most 15%) and the held last
frame (at most 2 s) the operator can choose, and that they are made on a copy at render.
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path  # noqa: E402

import pytest  # noqa: E402
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QPushButton  # noqa: E402

from src.desktop.views.clip_workspace_view import ClipWorkspaceView  # noqa: E402
from src.models.clip_length_fix import ClipLengthFix  # noqa: E402
from src.models.media_strategy import SceneSourceType  # noqa: E402
from src.models.video_job import VideoJob  # noqa: E402
from src.services.clip_duration_reconciliation_service import (  # noqa: E402
    ClipDurationReconciliationService,
)
from src.services.clip_length_fix import (  # noqa: E402
    MAX_HOLD_SECONDS,
    MIN_SLOW_SPEED,
    fix_options,
    needed_clip_seconds,
)
from src.services.frame_extraction_service import FrameExtractionService  # noqa: E402
from src.services.scene_hold import CROSSFADE_ALLOWANCE_SECONDS  # noqa: E402
from tests.test_clip_duration_reconciliation_service import (  # noqa: E402
    _clip,
    _frame_extraction_service,
    _real_video_file,
    _scene,
)
from tests.test_clip_workspace_view_scene_generation import (  # noqa: E402
    _asset_workflow_service,
    _FakeJobStore,
)

# ----------------------------------------------------------------------------------------- the options


def test_a_clip_that_already_covers_the_scene_needs_no_fix() -> None:
    options = fix_options(10.0, 9.0)

    assert options.is_short is False
    assert options.any_possible is False


def test_a_slightly_short_clip_can_be_slowed_or_held() -> None:
    options = fix_options(9.0, 10.0)

    assert options.is_short is True
    assert options.slow_possible is True
    assert options.slow_speed_percent == 90
    assert options.hold_possible is True
    assert options.hold_seconds == 1.0


def test_the_slowdown_limit_is_85_percent() -> None:
    assert MIN_SLOW_SPEED == 0.85
    assert fix_options(8.5, 10.0).slow_possible is True  # exactly 85%
    assert fix_options(8.4, 10.0).slow_possible is False  # 84%


def test_the_hold_limit_is_two_seconds() -> None:
    assert MAX_HOLD_SECONDS == 2.0
    assert fix_options(8.0, 10.0).hold_possible is True  # exactly 2 s
    assert fix_options(7.9, 10.0).hold_possible is False


def test_a_very_short_clip_has_no_natural_fix() -> None:
    options = fix_options(3.0, 10.0)

    assert options.is_short is True
    assert options.any_possible is False


def test_needed_seconds_is_the_voice_plus_the_crossfade_and_unknown_without_a_voice() -> (
    None
):
    job = VideoJob(project_name="P", channel_name="C", niche="n", topic="t")
    scene = _scene(1, real_narration_duration_seconds=7.0)
    silent_voice = _scene(2, real_narration_duration_seconds=None)

    needed = needed_clip_seconds(job, scene)

    assert needed is not None
    assert needed >= 7.0 + CROSSFADE_ALLOWANCE_SECONDS
    assert needed_clip_seconds(job, silent_voice) is None
    assert needed_clip_seconds(job, silent_voice, estimate_ok=True) is not None


# ------------------------------------------------------------------------------ the slowdown command


def test_slowing_stretches_the_picture_and_drops_the_sound(tmp_path: Path) -> None:
    commands: list[list[str]] = []

    def runner(command: list[str]) -> None:
        commands.append(command)
        Path(command[-1]).write_bytes(b"out")

    source = _real_video_file(tmp_path)
    FrameExtractionService(runner=runner).slow_to_duration(
        video_path=str(source),
        source_duration_seconds=8.0,
        target_duration_seconds=9.0,
        output_path=str(tmp_path / "out.mp4"),
    )

    command = commands[0]
    assert "setpts=PTS*1.12500" in command
    assert "-an" in command
    assert command[command.index("-t") + 1] == "9.000"


def test_slowing_refuses_a_target_that_is_not_longer() -> None:
    with pytest.raises(ValueError):
        FrameExtractionService(runner=lambda c: None).slow_to_duration(
            video_path="a.mp4",
            source_duration_seconds=9.0,
            target_duration_seconds=9.0,
            output_path="b.mp4",
        )


# --------------------------------------------------------------------------- applying at render


def _needed(narration: float) -> float:
    return round(narration + CROSSFADE_ALLOWANCE_SECONDS, 2)


def test_a_chosen_slowdown_is_made_on_a_copy_and_covers_the_voice(
    tmp_path: Path,
) -> None:
    source = _real_video_file(tmp_path)
    frame_extraction, commands = _frame_extraction_service(tmp_path)
    service = ClipDurationReconciliationService(
        frame_extraction_service=frame_extraction
    )
    scene = _scene(1, real_narration_duration_seconds=8.6)
    clip = _clip(1, duration_seconds=8, local_file=str(source))

    result = service.reconcile(
        scenes=[scene], clips=[clip], fixes={1: ClipLengthFix.SLOW}
    )

    fitted = result.clips[0]
    assert fitted.local_file != str(source)  # a copy; the original is untouched
    assert fitted.local_file is not None and fitted.local_file.endswith("_slowed.mp4")
    assert fitted.duration_seconds == _needed(8.6)
    assert any("slowed to" in w for w in result.warnings)
    assert result.errors == []
    assert any("setpts" in part for part in commands[0])


def test_a_chosen_hold_extends_the_last_frame(tmp_path: Path) -> None:
    source = _real_video_file(tmp_path)
    frame_extraction, commands = _frame_extraction_service(tmp_path)
    service = ClipDurationReconciliationService(
        frame_extraction_service=frame_extraction
    )
    scene = _scene(1, real_narration_duration_seconds=8.6)
    clip = _clip(1, duration_seconds=8, local_file=str(source))

    result = service.reconcile(
        scenes=[scene], clips=[clip], fixes={1: ClipLengthFix.HOLD}
    )

    assert result.clips[0].local_file is not None
    assert result.clips[0].local_file.endswith("_held.mp4")
    assert any("tpad" in part for part in commands[0])
    assert any("held for" in w for w in result.warnings)


def test_without_a_chosen_fix_a_short_clip_is_still_only_flagged(
    tmp_path: Path,
) -> None:
    frame_extraction, commands = _frame_extraction_service(tmp_path)
    service = ClipDurationReconciliationService(
        frame_extraction_service=frame_extraction
    )
    scene = _scene(1, real_narration_duration_seconds=9.0)
    clip = _clip(1, duration_seconds=8, local_file=str(_real_video_file(tmp_path)))

    result = service.reconcile(scenes=[scene], clips=[clip])

    assert result.clips == [clip]
    assert commands == []
    assert result.warnings


def test_a_fix_that_no_longer_fits_falls_back_to_the_normal_warning(
    tmp_path: Path,
) -> None:
    frame_extraction, commands = _frame_extraction_service(tmp_path)
    service = ClipDurationReconciliationService(
        frame_extraction_service=frame_extraction
    )
    # The clip is far too short for either fix (it was longer when the operator chose).
    scene = _scene(1, real_narration_duration_seconds=12.0)
    clip = _clip(1, duration_seconds=5, local_file=str(_real_video_file(tmp_path)))

    result = service.reconcile(
        scenes=[scene], clips=[clip], fixes={1: ClipLengthFix.SLOW}
    )

    assert result.clips == [clip]
    assert commands == []
    assert any("no longer fits" in w for w in result.warnings)
    assert result.errors  # the severe-shortfall block still stands


def test_a_failed_fix_keeps_the_clip_and_says_so(tmp_path: Path) -> None:
    def failing(command: list[str]) -> None:
        raise RuntimeError("ffmpeg exploded")

    service = ClipDurationReconciliationService(
        frame_extraction_service=FrameExtractionService(runner=failing)
    )
    scene = _scene(1, real_narration_duration_seconds=8.6)
    clip = _clip(1, duration_seconds=8, local_file=str(_real_video_file(tmp_path)))

    result = service.reconcile(
        scenes=[scene], clips=[clip], fixes={1: ClipLengthFix.SLOW}
    )

    assert result.clips == [clip]
    assert any("could not be applied" in w for w in result.warnings)


def test_ai_clips_are_never_touched_by_a_chosen_fix(tmp_path: Path) -> None:
    frame_extraction, commands = _frame_extraction_service(tmp_path)
    service = ClipDurationReconciliationService(
        frame_extraction_service=frame_extraction
    )
    scene = _scene(1, real_narration_duration_seconds=8.6)
    clip = _clip(
        1,
        duration_seconds=8,
        source_type=SceneSourceType.AI_GENERATE,
        local_file=str(_real_video_file(tmp_path)),
    )

    service.reconcile(scenes=[scene], clips=[clip], fixes={1: ClipLengthFix.SLOW})

    assert all("setpts" not in part for command in commands for part in command)


def test_a_new_job_has_no_chosen_fixes_and_the_choice_round_trips() -> None:
    job = VideoJob(project_name="P", channel_name="C", niche="n", topic="t")
    assert job.clip_length_fixes == {}

    job.clip_length_fixes[3] = ClipLengthFix.HOLD
    restored = VideoJob.model_validate_json(job.model_dump_json())

    assert restored.clip_length_fixes == {3: ClipLengthFix.HOLD}


# ------------------------------------------------------------------------------------ the buttons


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    return QApplication.instance() or QApplication([])  # type: ignore[return-value]


def _short_clip_view(
    seconds: int, narration: float
) -> tuple[ClipWorkspaceView, VideoJob]:
    job = VideoJob(project_name="P", channel_name="C", niche="n", topic="t")
    job.scenes = [_scene(1, real_narration_duration_seconds=narration)]
    job.video_clips = [_clip(1, duration_seconds=seconds)]
    store = _FakeJobStore(job)
    view = ClipWorkspaceView(
        job_store=store,  # type: ignore[arg-type]
        asset_workflow_service=_asset_workflow_service(),
        on_change=lambda: view.refresh(job),
    )
    view.set_job(job.id)
    view.refresh(job)

    return view, job


def _texts(view: ClipWorkspaceView) -> list[str]:
    return [b.text() for b in view.findChildren(QPushButton)]


def test_a_slightly_short_clip_offers_both_fixes(qapp: QApplication) -> None:
    view, _ = _short_clip_view(8, 8.6)

    texts = _texts(view)
    assert any(t.startswith("Slow down to") for t in texts)
    assert any(t.startswith("Hold last frame") for t in texts)


def test_choosing_slow_down_stores_it_on_the_job_and_offers_removal(
    qapp: QApplication,
) -> None:
    view, job = _short_clip_view(8, 8.6)
    [slow] = [
        b for b in view.findChildren(QPushButton) if b.text().startswith("Slow down")
    ]

    slow.click()
    QCoreApplication.sendPostedEvents(
        None, QEvent.Type.DeferredDelete
    )  # drop the old cards

    assert job.clip_length_fixes == {1: ClipLengthFix.SLOW}
    assert "Remove fix" in _texts(view)
    assert not any(t.startswith("Slow down to") for t in _texts(view))

    [remove] = [b for b in view.findChildren(QPushButton) if b.text() == "Remove fix"]
    remove.click()

    assert job.clip_length_fixes == {}


def test_a_much_too_short_clip_offers_no_fix_and_says_why(qapp: QApplication) -> None:
    view, _ = _short_clip_view(3, 12.0)

    assert not any(t.startswith("Slow down to") for t in _texts(view))
    assert not any(t.startswith("Hold last frame") for t in _texts(view))
    from PySide6.QtWidgets import QLabel

    assert any(
        "too short to fix" in label.text() for label in view.findChildren(QLabel)
    )


def test_a_clip_that_covers_the_scene_shows_no_fix_line(qapp: QApplication) -> None:
    view, _ = _short_clip_view(12, 8.0)

    assert not any(
        t.startswith(("Slow down to", "Hold last frame")) for t in _texts(view)
    )
