"""Footage credits for the video description (2026-12-09).

A stock source can ask for credit (Pexels and Pixabay do not require it, but other sources and some clips do). Each
stock candidate already records whether credit is required and the credit text; nothing put it in the description.
This builds a "Footage credits" block from the stock clips the project really uses (only those whose source asks for
credit) and adds it to the description without breaking the platform's length limit.
"""

from __future__ import annotations

from src.models.asset_state import AssetCandidate
from src.models.media_strategy import SceneSourceType
from src.models.video_job import VideoJob

_HEADING = "Footage credits:"


def credit_lines(job: VideoJob) -> list[str]:
    """One line per distinct credit, in scene order, for stock clips that need credit."""

    lines: list[str] = []
    seen: set[str] = set()

    for state in sorted(job.scene_asset_states, key=lambda s: s.scene_number):
        chosen: AssetCandidate | None = state.selected_candidate

        if (
            chosen is None
            or chosen.source_type != SceneSourceType.STOCK_FOOTAGE
            or not chosen.attribution_required
        ):
            continue

        text = " ".join((chosen.attribution_text or "").split())

        if not text:
            text = f"{chosen.title} - {chosen.provider or 'stock footage'}"

        if text.lower() not in seen:
            seen.add(text.lower())
            lines.append(text)

    return lines


def append_footage_credits(description: str, job: VideoJob, *, max_length: int) -> str:
    """The description with the credits block added; unchanged when no clip needs credit. When the two do not
    fit together the description's own text is shortened (at a word) before any credit is dropped.
    """

    lines = credit_lines(job)

    if not lines:
        return description

    while lines:
        block = "\n\n" + _HEADING + "\n" + "\n".join(f"- {line}" for line in lines)

        if len(block) <= max_length:
            break

        lines.pop()  # more credits than the whole limit allows: keep the first ones

    if not lines:
        return description

    room = max_length - len(block)

    if len(description) > room:
        cut = description[: max(room - 1, 0)].rsplit(" ", 1)[0].rstrip(" ,;:-")
        description = cut + "…"

    return description + block
