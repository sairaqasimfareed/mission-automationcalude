"""Footage credits in the description, and the check that a downloaded stock file plays (2026-12-09)."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

from src.models.asset_state import AssetCandidate, SceneAssetState
from src.models.media_strategy import SceneSourceType
from src.models.media_technical_validation import MediaTechnicalValidationResult
from src.models.video_job import VideoJob
from src.services.stock_attribution_service import (
    append_footage_credits,
    credit_lines,
)
from src.services.stock_download_service import StockDownloadService
from src.services.stock_file_check import check_stock_file
from tests.test_seo_package_service import _approved_job, _service


def _candidate(
    *,
    required: bool = True,
    text: str | None = "Video by Jane Doe from Pexels",
    source: SceneSourceType = SceneSourceType.STOCK_FOOTAGE,
    title: str = "city",
) -> AssetCandidate:
    return AssetCandidate(
        title=title,
        source_type=source,
        provider="Pexels",
        attribution_required=required,
        attribution_text=text,
    )


def _with_states(job: VideoJob, *chosen: AssetCandidate | None) -> VideoJob:
    job.scene_asset_states = []

    for number, candidate in enumerate(chosen, start=1):
        state = SceneAssetState(scene_id=f"s{number}", scene_number=number)
        state.selected_candidate = candidate
        job.scene_asset_states.append(state)

    return job


# ------------------------------------------------------------------------------------- credits


def test_only_stock_clips_that_need_credit_are_credited() -> None:
    job = _with_states(
        _approved_job(),
        _candidate(text="Video by A"),
        _candidate(required=False, text="Video by B"),
        _candidate(source=SceneSourceType.MANUAL_UPLOAD, text="Video by C"),
        None,
    )

    assert credit_lines(job) == ["Video by A"]


def test_the_same_credit_is_listed_once_and_in_scene_order() -> None:
    job = _with_states(
        _approved_job(),
        _candidate(text="Video by B"),
        _candidate(text="Video by A"),
        _candidate(text="video by b"),
    )

    assert credit_lines(job) == ["Video by B", "Video by A"]


def test_a_credit_with_no_text_falls_back_to_title_and_provider() -> None:
    job = _with_states(_approved_job(), _candidate(text=None, title="harbour"))

    assert credit_lines(job) == ["harbour - Pexels"]


def test_no_credit_needed_leaves_the_description_untouched() -> None:
    job = _with_states(_approved_job(), _candidate(required=False))

    assert append_footage_credits("Original.", job, max_length=5000) == "Original."


def test_credits_are_added_as_a_block_after_the_description() -> None:
    job = _with_states(_approved_job(), _candidate(text="Video by A"))

    result = append_footage_credits("Original.", job, max_length=5000)

    assert result == "Original.\n\nFootage credits:\n- Video by A"


def test_a_tight_limit_shortens_the_description_not_the_credits() -> None:
    job = _with_states(_approved_job(), _candidate(text="Video by A"))
    long_text = "word " * 100

    result = append_footage_credits(long_text, job, max_length=120)

    assert len(result) <= 120
    assert result.endswith("Footage credits:\n- Video by A")
    assert "…" in result


def test_more_credits_than_the_limit_keeps_the_first_ones_within_it() -> None:
    job = _with_states(
        _approved_job(), *[_candidate(text=f"Video by person {n}") for n in range(30)]
    )

    result = append_footage_credits("Hi.", job, max_length=200)

    assert len(result) <= 200
    assert "Video by person 0" in result
    assert "Video by person 29" not in result


def test_the_seo_package_description_carries_the_credits() -> None:
    job = _with_states(_approved_job(), _candidate(text="Video by Jane Doe"))

    package = (
        _service()
        .build(job, genre_id="genre.documentary", target_audience="Ocean enthusiasts")
        .package
    )

    assert "Footage credits:" in package.description
    assert "Video by Jane Doe" in package.description


def test_the_seo_package_description_is_unchanged_without_credits() -> None:
    package = (
        _service()
        .build(
            _approved_job(),
            genre_id="genre.documentary",
            target_audience="Ocean enthusiasts",
        )
        .package
    )

    assert "Footage credits" not in package.description


# ------------------------------------------------------------------------------- playability check


class _Stream(BytesIO):
    def __init__(self, content: bytes) -> None:
        super().__init__(content)
        self.headers = {
            "Content-Type": "video/mp4",
            "Content-Length": str(len(content)),
        }


def _opener(source_url: str, timeout: float) -> _Stream:
    return _Stream(b"not really a video")


def _downloader(tmp_path: Path, check: object) -> StockDownloadService:
    return StockDownloadService(
        temporary_directory=tmp_path,
        opener=_opener,
        file_check=check,  # type: ignore[arg-type]
    )


def test_a_file_that_does_not_play_fails_the_download_and_is_deleted(
    tmp_path: Path,
) -> None:
    service = _downloader(tmp_path, lambda path: "the file has no video stream")

    result = service.download_video(source_url="https://x/clip.mp4")

    assert result.success is False
    assert result.error_type == "UnplayableFile"
    assert result.retryable is True
    assert "could not be played" in result.message
    assert list(tmp_path.iterdir()) == []


def test_a_file_that_plays_is_accepted() -> None:
    from tempfile import TemporaryDirectory

    with TemporaryDirectory() as directory:
        service = _downloader(Path(directory), lambda path: None)

        assert service.download_video(source_url="https://x/clip.mp4").success is True


def test_no_check_configured_keeps_the_old_behaviour(tmp_path: Path) -> None:
    service = StockDownloadService(temporary_directory=tmp_path, opener=_opener)

    assert service.download_video(source_url="https://x/clip.mp4").success is True


def test_the_real_check_rejects_a_file_that_is_not_a_video(tmp_path: Path) -> None:
    fake = tmp_path / "clip.mp4"
    fake.write_bytes(b"this is plain text, not a video")

    assert check_stock_file(fake) is not None


def test_the_check_reports_the_validators_reasons() -> None:
    class _Validator:
        def validate(self, path: Path) -> MediaTechnicalValidationResult:
            return MediaTechnicalValidationResult(
                is_readable=False, issues=["Media file could not be read by ffprobe."]
            )

    assert "could not be read" in str(
        check_stock_file(Path("x.mp4"), _Validator())  # type: ignore[arg-type]
    )
