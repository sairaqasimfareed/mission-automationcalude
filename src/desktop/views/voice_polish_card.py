"""The "Spoken delivery" card on the Audio tab: ask for tags/dashes/ellipses, review each line (2026-12-10)."""

from __future__ import annotations

from collections.abc import Callable
from uuid import UUID

from PySide6.QtCore import QObject, Qt, QThread, Signal
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QLineEdit, QVBoxLayout

from src.desktop.job_store import JobStore
from src.desktop.widgets import badge, button, card, small_muted, status_label
from src.models.video_job import VideoJob
from src.models.voice_polish import SpokenLinePolish
from src.services.invalidation_service import InvalidationService
from src.services.voice_polish_service import (
    VoicePolishService,
    current_entry,
    is_faithful,
    narration_hash,
)

_LEFT = Qt.AlignmentFlag.AlignLeft


def tags_allowed_for(job: VideoJob) -> bool:
    """Whether this project's voice mode speaks emotion tags (v3). Unknown genre = steady narration."""

    from src.models.voice_directives import VoiceDeliveryMode
    from src.services.genre_profile_registry_service import GenreProfileRegistryService

    mode = job.voice_tuning.delivery_mode

    if mode is None:
        try:
            registry = GenreProfileRegistryService.with_default_profiles()
            mode = registry.get(
                job.genre_id or "genre.default"
            ).voice.voice_delivery_mode
        except Exception:  # noqa: BLE001 - unknown genre: steady narration
            return False

    return bool(mode == VoiceDeliveryMode.EMOTION_TAGS)


class _PolishWorker(QObject):
    finished = Signal(object)
    failed = Signal(str)

    def __init__(
        self, *, service: VoicePolishService, job: VideoJob, tags_allowed: bool
    ) -> None:
        super().__init__()

        self._service = service
        self._job = job
        self._tags_allowed = tags_allowed
        self.job_id = job.id

    def run(self) -> None:
        try:
            result = self._service.suggest(self._job, tags_allowed=self._tags_allowed)
        except Exception as error:  # noqa: BLE001 - reported to the UI thread
            self.failed.emit(str(error))

            return

        self.finished.emit(result)


class VoicePolishController(QObject):
    """Owns the polish card's actions. The view calls `build(job, parent_layout)` on every refresh."""

    def __init__(
        self,
        *,
        job_store: JobStore,
        service_factory: Callable[[], VoicePolishService] | None,
        on_change: Callable[[], None],
        current_job_id: Callable[[], UUID | None],
    ) -> None:
        super().__init__()

        self._job_store = job_store
        self._service_factory = service_factory
        self._on_change = on_change
        self._current_job_id = current_job_id
        self._running: set[UUID] = set()
        self._threads: dict[UUID, tuple[QThread, _PolishWorker]] = {}
        self._notices: dict[UUID, tuple[str, str]] = {}

    # ------------------------------------------------------------------------------------ the card

    def build(self, job: VideoJob, parent_layout: QVBoxLayout) -> None:
        frame, layout = card("Spoken delivery", icon_name="audio")
        tags = tags_allowed_for(job)

        layout.addWidget(
            small_muted(
                "Makes the narration sound less flat: the same words, with pauses (dashes, ellipses)"
                + (" and emotion tags on the lines that turn." if tags else ".")
                + " Review each line below before you generate the voiceover. Words are never changed."
            )
        )

        if not tags:
            layout.addWidget(
                small_muted(
                    "Emotion tags are off for this project's voice mode, so only pauses are suggested. "
                    "To add tags, set Voice model to Emotion tags in Project settings."
                )
            )

        has_scenes = any(s.narration.strip() for s in job.scenes)
        running = job.id in self._running
        polish = button(
            "Working..." if running else "Polish narration for speaking",
            variant="primary",
        )
        polish.setEnabled(
            has_scenes and not running and self._service_factory is not None
        )
        polish.clicked.connect(self._handle_polish)
        layout.addWidget(polish, alignment=_LEFT)

        notice = self._notices.get(job.id)

        if notice is not None:
            layout.addWidget(status_label(notice[0], role=notice[1]))

        entries = job.voice_polish.entries

        if entries:
            used = sum(
                1 for e in entries if current_entry(job, e.scene_number) is not None
            )
            layout.addWidget(
                badge(f"{used} of {len(entries)} lines will be spoken this way")
            )

            for entry in entries:
                layout.addLayout(self._entry_row(job, entry))

            clear = button("Remove all")
            clear.clicked.connect(self._handle_remove_all)
            layout.addWidget(clear, alignment=_LEFT)

        parent_layout.addWidget(frame)

    def _entry_row(self, job: VideoJob, entry: SpokenLinePolish) -> QVBoxLayout:
        scene = next(
            (s for s in job.scenes if s.scene_number == entry.scene_number), None
        )
        original = " ".join(scene.narration.split()) if scene is not None else ""
        stale = scene is None or entry.source_hash != narration_hash(scene.narration)
        box = QVBoxLayout()
        top = QHBoxLayout()

        use = QCheckBox(f"#{entry.scene_number}")
        use.setChecked(entry.use and not stale)
        use.setEnabled(not stale)
        use.toggled.connect(
            lambda checked, n=entry.scene_number: self._set_use(n, checked)
        )
        top.addWidget(use)

        edit = QLineEdit(entry.spoken)
        edit.setEnabled(not stale)
        edit.editingFinished.connect(
            lambda n=entry.scene_number, field=edit: self._save_text(n, field.text())
        )
        top.addWidget(edit, stretch=1)

        remove = button("Remove")
        remove.clicked.connect(lambda _=False, n=entry.scene_number: self._remove(n))
        top.addWidget(remove)
        box.addLayout(top)

        if stale:
            box.addWidget(
                small_muted("The narration changed since this was made - polish again.")
            )
        elif original != entry.spoken:
            box.addWidget(small_muted(f"Written: {original}"))

        return box

    # ----------------------------------------------------------------------------------- actions

    def _job(self) -> VideoJob | None:
        job_id = self._current_job_id()

        return None if job_id is None else self._job_store.get(job_id)

    def _changed(self, job: VideoJob) -> None:
        if job.audio_timeline is not None:
            InvalidationService().on_spoken_wording_changed(
                job,
                reason="The spoken wording was changed; the voiceover was made from the old wording.",
            )

        self._job_store.add(job)
        self._on_change()

    def _set_use(self, scene_number: int, checked: bool) -> None:
        job = self._job()
        entry = None if job is None else job.voice_polish.entry_for(scene_number)

        if job is None or entry is None or entry.use == checked:
            return

        entry.use = checked
        self._changed(job)

    def _save_text(self, scene_number: int, text: str) -> None:
        job = self._job()
        entry = None if job is None else job.voice_polish.entry_for(scene_number)
        scene = (
            None
            if job is None
            else next((s for s in job.scenes if s.scene_number == scene_number), None)
        )

        if job is None or entry is None or scene is None:
            return

        text = " ".join(text.split())

        if text == entry.spoken:
            return

        if not text or not is_faithful(scene.narration, text):
            self._notices[job.id] = (
                f"Scene {scene_number}: the words must stay exactly as written - only tags and punctuation can change.",
                "error",
            )
            self._on_change()

            return

        entry.spoken = text
        entry.edited = True
        self._notices.pop(job.id, None)
        self._changed(job)

    def _remove(self, scene_number: int) -> None:
        job = self._job()

        if job is None:
            return

        job.voice_polish.remove(scene_number)
        self._changed(job)

    def _handle_remove_all(self) -> None:
        job = self._job()

        if job is None or not job.voice_polish.entries:
            return

        job.voice_polish.entries = []
        self._changed(job)

    def _handle_polish(self) -> None:
        job = self._job()

        if job is None or job.id in self._running or self._service_factory is None:
            return

        try:
            service = self._service_factory()
        except Exception as error:  # noqa: BLE001 - shown to the operator
            self._notices[job.id] = (f"Could not start: {error}", "error")
            self._on_change()

            return

        thread = QThread()
        worker = _PolishWorker(
            service=service,
            job=job.model_copy(deep=True),
            tags_allowed=tags_allowed_for(job),
        )
        worker.moveToThread(thread)
        thread.job_id = job.id  # type: ignore[attr-defined]
        thread.started.connect(worker.run)
        worker.finished.connect(self._finished)
        worker.failed.connect(self._failed)
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(self._thread_finished)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)

        self._threads[job.id] = (thread, worker)
        self._running.add(job.id)
        self._notices.pop(job.id, None)
        self._on_change()
        thread.start()

    def _finished(self, result: object) -> None:
        worker = self.sender()

        if not isinstance(worker, _PolishWorker):
            return

        self._running.discard(worker.job_id)
        job = self._job_store.get(worker.job_id)

        if job is not None and isinstance(result, list):
            made = [e for e in result if isinstance(e, SpokenLinePolish)]

            for entry in made:
                job.voice_polish.upsert(entry)

            self._notices[job.id] = (
                (
                    (
                        f"Made a spoken version of {len(made)} line(s). Review them, then generate the voiceover."
                    )
                    if made
                    else "No line needed a change (or the AI's wording did not keep the words exactly)."
                ),
                "success" if made else "warning",
            )
            self._changed(job)

            return

        self._on_change()

    def _failed(self, message: str) -> None:
        worker = self.sender()

        if not isinstance(worker, _PolishWorker):
            return

        self._running.discard(worker.job_id)
        self._notices[worker.job_id] = (f"Polishing failed: {message}", "error")
        self._on_change()

    def _thread_finished(self) -> None:
        thread = self.sender()
        job_id = getattr(thread, "job_id", None)

        if job_id is not None:
            self._threads.pop(job_id, None)
