"""Changing the genre after import clears what was worked out for the old one (2026-12-12)."""

from __future__ import annotations

from src.models.script_intake import (
    ScriptIntakeMismatch,
    ScriptIntakeMode,
    ScriptIntakeResult,
)
from src.models.suggestions import LookSuggestion, SuggestionStatus
from src.models.video_job import VideoJob
from src.services.genre_change_service import apply_genre_change
from tests.test_script_intake_service import _job, _service


def _imported_job() -> VideoJob:
    job = _job(genre_id="genre.comedy")
    script = _service(object()).normalize_text_to_script(
        raw_text="Texas became a state in 1845. It had been a republic.",
        topic=job.topic,
        genre_id=job.genre_id,
        target_duration_seconds=job.target_duration_seconds,
    )
    job.script_intake_result = ScriptIntakeResult(
        mode=list(ScriptIntakeMode)[0],
        script=script,
        word_count=10,
        estimated_duration_seconds=5.0,
        target_duration_seconds=60,
        mismatches=[
            ScriptIntakeMismatch(
                field="genre", expected="genre.comedy", detected="x", note="n"
            ),
            ScriptIntakeMismatch(
                field="language", expected="English", detected="Urdu", note="n"
            ),
        ],
    )

    return job


def test_the_old_genre_warning_is_cleared_and_other_warnings_stay() -> None:
    job = _imported_job()
    job.genre_id = "genre.history"

    dropped = apply_genre_change(job, "genre.comedy")

    assert dropped
    assert job.script_intake_result is not None
    assert [m.field for m in job.script_intake_result.mismatches] == ["language"]


def test_untouched_look_suggestions_are_reproposed_but_chosen_ones_stay() -> None:
    job = _imported_job()
    job.look_suggestions = [LookSuggestion(label="Bright and bold")]
    job.genre_id = "genre.history"
    apply_genre_change(job, "genre.comedy")
    assert job.look_suggestions == []

    job.look_suggestions = [
        LookSuggestion(label="A", status=SuggestionStatus.ACCEPTED),
        LookSuggestion(label="B"),
    ]
    apply_genre_change(job, "genre.mystery")
    assert len(job.look_suggestions) == 2


def test_an_unchanged_genre_changes_nothing() -> None:
    job = _imported_job()

    assert apply_genre_change(job, job.genre_id) == []
    assert job.script_intake_result is not None
    assert len(job.script_intake_result.mismatches) == 2
