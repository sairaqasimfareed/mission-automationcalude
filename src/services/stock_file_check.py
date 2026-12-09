"""Does a downloaded stock file actually play? (2026-12-09)

The download only checked the file type, size and content type, so a half-downloaded or corrupt file was accepted and
failed later, at render time. This reads the file with ffprobe, the way every other acquired clip is checked.
"""

from __future__ import annotations

from pathlib import Path

from src.services.media_technical_validation_service import (
    MediaTechnicalValidationService,
)

# Only readability and picture size matter here (the stock search already chose by length); a long clip is fine.
_MAX_DURATION_SECONDS = 4 * 60 * 60.0


def check_stock_file(
    path: Path, validator: MediaTechnicalValidationService | None = None
) -> str | None:
    """None when the file plays; otherwise a short plain-words reason."""

    result = (
        validator
        or MediaTechnicalValidationService(max_duration_seconds=_MAX_DURATION_SECONDS)
    ).validate(path)

    if result.is_valid:
        return None

    return "; ".join(result.issues) or "the file could not be read as a video"
