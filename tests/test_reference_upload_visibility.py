"""Uploaded reference pictures (2026-12-11): a re-upload repairs a missing file, and thumbnails are never hidden."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path  # noqa: E402

import pytest  # noqa: E402
from PIL import Image  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from src.desktop.views.clip_workspace_view import _load_picture  # noqa: E402
from src.models.asset_index import AssetIndex  # noqa: E402
from src.services.asset_storage_service import AssetStorageService  # noqa: E402


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    return QApplication.instance() or QApplication([])  # type: ignore[return-value]


def _picture(path: Path, colour: str = "red") -> Path:
    Image.new("RGB", (40, 30), colour).save(path)

    return path


def _store(storage: AssetStorageService, source: Path):  # type: ignore[no-untyped-def]
    return storage.store_extracted_frame(
        source_path=source,
        project_id="p1",
        scene_number=6,
        title="Reference (uploaded)",
    )


def test_uploading_the_same_picture_again_repairs_a_missing_stored_file(
    tmp_path: Path,
) -> None:
    storage = AssetStorageService(
        storage_root=tmp_path / "store", asset_index=AssetIndex()
    )
    source = _picture(tmp_path / "lab.png")
    first = _store(storage, source)
    assert first.success and first.asset is not None
    stored = Path(first.asset.file_path)
    stored.unlink()  # the project was opened on a computer that does not have the file

    again = _store(storage, source)

    assert again.success and again.asset is not None
    assert (
        again.asset.id == first.asset.id
    )  # same asset, so the scene's reference still points at it
    assert Path(again.asset.file_path).is_file()


def test_an_intact_stored_picture_is_still_reused_without_copying(
    tmp_path: Path,
) -> None:
    storage = AssetStorageService(
        storage_root=tmp_path / "store", asset_index=AssetIndex()
    )
    source = _picture(tmp_path / "lab.png")
    first = _store(storage, source)
    again = _store(storage, source)

    assert again.reused_existing and not again.copied_new_file
    assert first.asset is not None and again.asset is not None
    assert first.asset.file_path == again.asset.file_path


def test_a_readable_picture_loads_and_garbage_does_not(
    qapp: QApplication, tmp_path: Path
) -> None:
    good = _picture(tmp_path / "ok.png", "blue")
    bad = tmp_path / "bad.png"
    bad.write_bytes(b"not a picture")

    assert not _load_picture(str(good)).isNull()
    assert _load_picture(str(bad)).isNull()
    assert _load_picture(str(tmp_path / "missing.png")).isNull()
