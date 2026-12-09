"""The stock footage picker: the best few clips a search found for ONE scene, best fit first, each with why it
scored what it did and a preview, and a button that uses it."""

from __future__ import annotations

from PySide6.QtCore import QUrl, Signal
from PySide6.QtGui import QDesktopServices, QPixmap
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from src.models.asset_state import AssetCandidate

_THUMBNAIL_WIDTH = 200
_SHOWN = 5


def describe_candidate(candidate: AssetCandidate) -> str:
    """One line of facts: provider, length, size, score."""

    parts = [candidate.provider or "Unknown provider"]

    if candidate.duration_seconds:
        parts.append(f"{candidate.duration_seconds:.0f}s")

    if candidate.width and candidate.height:
        parts.append(f"{candidate.width}x{candidate.height}")

    if candidate.score:
        parts.append(f"fit {candidate.score:.0f}/100")

    return " - ".join(parts)


class StockCandidatesDialog(QDialog):
    """Emits `chosen(index)`: the position, in the list given, of the clip the operator picked."""

    chosen = Signal(int)

    def __init__(
        self,
        parent: QWidget | None,
        *,
        scene_label: str,
        candidates: list[AssetCandidate],
        needed_seconds: float | None = None,
    ) -> None:
        super().__init__(parent)

        self.setWindowTitle(f"Choose stock footage - {scene_label}")
        self.setModal(True)
        self.resize(760, 560)

        self._network = QNetworkAccessManager(self)
        self._thumbnails: dict[int, QLabel] = {}
        outer = QVBoxLayout(self)
        need = (
            f" The scene needs about {needed_seconds:.0f} s." if needed_seconds else ""
        )
        heading = QLabel(
            f"The best matches for {scene_label}, best fit first.{need} "
            "Open the preview to watch a clip before you use it."
        )
        heading.setWordWrap(True)
        outer.addWidget(heading)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        body_layout = QVBoxLayout(body)
        body_layout.setSpacing(10)

        for index, candidate in enumerate(candidates[:_SHOWN]):
            body_layout.addWidget(self._row(index, candidate))

        if len(candidates) > _SHOWN:
            body_layout.addWidget(
                QLabel(f"{len(candidates) - _SHOWN} more weaker matches not shown.")
            )

        body_layout.addStretch(1)
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)

        close = QPushButton("Cancel")
        close.clicked.connect(self.reject)
        footer = QHBoxLayout()
        footer.addStretch(1)
        footer.addWidget(close)
        outer.addLayout(footer)

    def _row(self, index: int, candidate: AssetCandidate) -> QWidget:
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)

        picture = QLabel("No preview picture")
        picture.setFixedWidth(_THUMBNAIL_WIDTH)
        picture.setMinimumHeight(110)
        layout.addWidget(picture)
        self._thumbnails[index] = picture

        if candidate.thumbnail_url:
            self._load_thumbnail(index, candidate.thumbnail_url)

        text = QVBoxLayout()
        title = QLabel(f"<b>{index + 1}.</b> {describe_candidate(candidate)}")
        text.addWidget(title)

        for note in candidate.ranking_notes:
            line = QLabel(f"- {note}")
            line.setWordWrap(True)
            text.addWidget(line)

        if candidate.weak_match:
            warning = QLabel("A weak match - look at it before you use it.")
            warning.setObjectName("weakMatch")
            text.addWidget(warning)

        buttons = QHBoxLayout()
        use = QPushButton("Use this clip")
        use.clicked.connect(lambda checked=False, i=index: self._choose(i))
        buttons.addWidget(use)

        if candidate.source_url:
            preview = QPushButton("Preview")
            preview.clicked.connect(
                lambda checked=False, url=candidate.source_url: (
                    QDesktopServices.openUrl(QUrl(url))
                )
            )
            buttons.addWidget(preview)

        buttons.addStretch(1)
        text.addLayout(buttons)
        layout.addLayout(text, 1)

        return row

    def _choose(self, index: int) -> None:
        self.chosen.emit(index)
        self.accept()

    def _load_thumbnail(self, index: int, url: str) -> None:
        """Fetch the preview picture in the background; a failure just leaves the placeholder."""

        reply = self._network.get(QNetworkRequest(QUrl(url)))
        reply.finished.connect(
            lambda reply=reply, i=index: self._thumbnail_loaded(i, reply)
        )

    def _thumbnail_loaded(self, index: int, reply: QNetworkReply) -> None:
        data = bytes(reply.readAll().data())
        reply.deleteLater()
        pixmap = QPixmap()
        label = self._thumbnails.get(index)

        if label is not None and data and pixmap.loadFromData(data):
            label.setPixmap(pixmap.scaledToWidth(_THUMBNAIL_WIDTH))
