"""What changing a project's genre after the fact must also do (2026-12-12).

Most genre defaults are read from `VideoJob.genre_id` when they are used (editing, transitions, music,
sound effects, subtitles, voice, pauses, packaging), so a changed genre simply applies from then on. Two
things were frozen from the OLD genre and stayed wrong: the import's "genre does not fit" warning, and the
ready-made look suggestions nobody had touched yet.
"""

from __future__ import annotations

from src.models.suggestions import SuggestionStatus
from src.models.video_job import VideoJob


def apply_genre_change(job: VideoJob, previous_genre_id: str) -> list[str]:
    """Drop what was worked out for `previous_genre_id`. Call after `job.genre_id` has been changed.

    Returns plain sentences saying what was dropped (empty when nothing was)."""

    if job.genre_id == previous_genre_id:
        return []

    dropped: list[str] = []
    result = job.script_intake_result

    if result is not None:
        kept = [
            mismatch
            for mismatch in result.mismatches
            if not (mismatch.field == "genre" and mismatch.expected != job.genre_id)
        ]

        if len(kept) != len(result.mismatches):
            result.mismatches = kept
            dropped.append(
                "The import's genre warning was about the old genre and has been cleared."
            )

    if job.look_suggestions and all(
        suggestion.status == SuggestionStatus.PENDING
        for suggestion in job.look_suggestions
    ):
        job.look_suggestions = []
        dropped.append(
            "The unused look suggestions will be re-proposed for the new genre."
        )

    return dropped
