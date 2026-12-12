"""The Timeline tab's per-scene editing controls (2026-12-12).

Shows what Smart editing picked for each scene and lets the operator change any of it, apply a choice to all
scenes, and preview one cut or one scene. A choice made here is stored on
`VideoJob.scene_editing_overrides` and always beats the app's pick.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from uuid import UUID

from PySide6.QtCore import QObject, QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QComboBox, QFormLayout, QHBoxLayout, QVBoxLayout, QWidget

from src.desktop.job_store import JobStore
from src.desktop.notifications import begin_busy, end_busy
from src.desktop.widgets import (
    badge,
    button,
    card,
    small_muted,
    status_label,
    subheading,
)
from src.models.editing_directives import (
    AnimationDirective,
    CameraDirective,
    MusicDirective,
    SceneEditingDirectives,
    TransitionDirective,
    VisualEffectDirective,
)
from src.models.effect_registry import EffectCategory
from src.models.video_job import VideoJob
from src.services.effect_registry_service import EffectRegistryService
from src.services.smart_edit_service import (
    EFFECTS,
    FILTERS,
    TRANSITIONS,
    is_current,
    operator_slot,
)

_APP_CHOICE = "(app's choice)"
_NO_MUSIC_ID = "music.none"

_registry = EffectRegistryService.with_default_presets()


def _name(preset_id: str) -> str:
    preset = _registry.get(preset_id)

    return preset.display_name if preset is not None else preset_id


def _choices(category: EffectCategory, skip: str) -> list[tuple[str, str]]:
    return [
        (preset.display_name, preset.preset_id)
        for preset in _registry.list_by_category(category)
        if preset.preset_id != skip
    ]


_SLOT_CHOICES: dict[str, list[tuple[str, str]]] = {
    "camera": _choices(EffectCategory.CAMERA, "camera.none"),
    "transition": [(_name(p), p) for p in TRANSITIONS.values()],
    "filter": [
        ("None" if p == "visual.none" else _name(p), p) for p in FILTERS.values()
    ],
    "effect": [
        ("None" if p == "visual.none" else _name(p), p) for p in EFFECTS.values()
    ],
    "music": [
        ("No music", _NO_MUSIC_ID),
        *_choices(EffectCategory.MUSIC, _NO_MUSIC_ID),
    ],
}
_SLOT_LABELS = {
    "camera": "Camera (stock and uploads)",
    "transition": "Transition to next scene",
    "filter": "Filter",
    "effect": "Effect",
    "music": "Music",
}
_APPLY_ALL_SLOTS = ("transition", "filter", "effect")


def chosen(override: SceneEditingDirectives | None, slot: str) -> str | None:
    """The preset the operator chose for this slot, or None (the app's choice)."""

    if override is None:
        return None

    if slot in ("filter", "effect"):
        return operator_slot(override, slot)

    if slot == "camera":
        preset_id = override.camera.preset_id

        return None if preset_id == CameraDirective().preset_id else preset_id

    if slot == "transition":
        preset_id = override.transition_out.preset_id

        return None if preset_id == "transition.cut" else preset_id

    default = MusicDirective()

    return (
        None
        if override.music.preset_id == default.preset_id and override.music.enabled
        else override.music.preset_id
    )


def set_choice(
    job: VideoJob, scene_number: int, slot: str, preset_id: str | None
) -> None:
    """Record (or, with None, forget) the operator's choice for one scene."""

    existing = job.scene_editing_overrides.get(scene_number)
    override = (
        existing.model_copy(deep=True)
        if existing is not None
        else SceneEditingDirectives(scene_number=scene_number)
    )

    if slot == "camera":
        override.camera = (
            CameraDirective()
            if preset_id is None
            else CameraDirective(preset_id=preset_id)
        )
    elif slot == "transition":
        # The length is set to the genre's own at render time; this value only has to be valid.
        override.transition_out = (
            TransitionDirective()
            if preset_id is None
            else TransitionDirective(preset_id=preset_id, duration_seconds=0.6)
        )
    elif slot == "music":
        if preset_id is None:
            override.music = MusicDirective()
        else:
            override.music = MusicDirective(
                preset_id=preset_id, enabled=preset_id != _NO_MUSIC_ID
            )
    else:
        override.visual_effects = [
            d for d in override.visual_effects if d.metadata.get("slot") != slot
        ]
        override.animations = [
            d for d in override.animations if d.metadata.get("slot") != slot
        ]

        if preset_id is not None and preset_id.startswith("animation."):
            override.animations.append(
                AnimationDirective(preset_id=preset_id, metadata={"slot": slot})
            )
        elif preset_id is not None:
            override.visual_effects.append(
                VisualEffectDirective(preset_id=preset_id, metadata={"slot": slot})
            )

    if any(chosen(override, name) for name in _SLOT_CHOICES) or _has_other(override):
        job.scene_editing_overrides[scene_number] = override
    else:
        job.scene_editing_overrides.pop(scene_number, None)


def _has_other(override: SceneEditingDirectives) -> bool:
    """Anything set that these controls do not show (an older incoming transition, subtitles, sounds)."""

    default = SceneEditingDirectives(scene_number=override.scene_number)

    return (
        override.transition_in.preset_id != default.transition_in.preset_id
        or override.subtitles.preset_id != default.subtitles.preset_id
        or bool(override.sound_effects)
    )


class _Task(QObject):
    """Runs one slow call (picking the edit, rendering a preview) off the UI thread."""

    finished = Signal(object)
    failed = Signal(str)

    def __init__(self, work: Callable[[], object]) -> None:
        super().__init__()

        self._work = work

    def run(self) -> None:
        try:
            result = self._work()
        except Exception as error:  # noqa: BLE001 - reported to the UI thread
            self.failed.emit(str(error))

            return

        self.finished.emit(result)


class SmartEditController(QObject):
    """Owns the card's actions. The Timeline view calls `build(job, layout)` on every refresh."""

    def __init__(
        self,
        *,
        job_store: JobStore,
        runtime_factory: object | None,
        on_change: Callable[[], None],
        current_job_id: Callable[[], UUID | None],
    ) -> None:
        super().__init__()

        self._job_store = job_store
        self._runtime_factory = runtime_factory
        self._on_change = on_change
        self._current_job_id = current_job_id
        self._thread: QThread | None = None
        self._task: _Task | None = None
        self._busy = 0
        self._notice: tuple[str, str] | None = None
        self._done: Callable[[object], None] | None = None

    # ------------------------------------------------------------------------------------ the cards

    def build(self, job: VideoJob, parent_layout: QVBoxLayout) -> None:
        parent_layout.addWidget(self._header(job))
        frame, layout = card("Scenes", icon_name="clapper")

        if not job.scenes:
            layout.addWidget(small_muted("Plan scenes in Content Studio first."))

        ordered = sorted(job.scenes, key=lambda item: item.scene_number)

        for index, scene in enumerate(ordered):
            layout.addLayout(
                self._scene_row(
                    job,
                    scene.scene_number,
                    scene.narration,
                    last=index == len(ordered) - 1,
                )
            )

        parent_layout.addWidget(frame)

    def _header(self, job: VideoJob) -> QWidget:
        frame, layout = card("Smart editing", icon_name="clapper")
        running = self._thread is not None

        if not job.smart_editing_enabled:
            text = (
                "Off (Project settings): every scene gets the genre's usual edit, except what you "
                "choose below."
            )
        elif job.smart_edit_plan is None:
            text = (
                "On: the app picks each scene's transition, filter and effect before the first "
                "render. Press the button to see the picks now."
            )
        elif is_current(job):
            text = "On: the picks below are used when you render. Your own choices beat them."
        else:
            text = (
                "On: the scenes or genre changed since the picks were made. They are made again "
                "at the next render, or press the button."
            )

        layout.addWidget(small_muted(text))
        suggest = button(
            "Working..." if running else "Suggest for all scenes", variant="primary"
        )
        suggest.setEnabled(
            job.smart_editing_enabled
            and bool(job.scenes)
            and not running
            and self._runtime_factory is not None
        )
        suggest.setToolTip("One Claude call. Your own choices are kept.")
        suggest.clicked.connect(self._handle_suggest)
        row = QHBoxLayout()
        row.addWidget(suggest)
        row.addStretch(1)
        layout.addLayout(row)

        if self._notice is not None:
            layout.addWidget(status_label(self._notice[0], role=self._notice[1]))

        return frame

    def _scene_row(
        self, job: VideoJob, scene_number: int, narration: str, *, last: bool
    ) -> QVBoxLayout:
        layout = QVBoxLayout()
        layout.setSpacing(6)
        layout.addWidget(subheading(f"Scene {scene_number}"))
        layout.addWidget(small_muted(" ".join(narration.split())[:140]))
        override = job.scene_editing_overrides.get(scene_number)
        pick = (
            job.smart_edit_plan.choice_for(scene_number)
            if job.smart_editing_enabled and is_current(job) and job.smart_edit_plan
            else None
        )

        if pick is not None:
            parts = []

            if pick.transition and not last:
                parts.append(_name(TRANSITIONS[pick.transition]))

            if pick.filter and pick.filter != "none":
                parts.append(_name(FILTERS[pick.filter]))

            if pick.effect and pick.effect != "none":
                parts.append(_name(EFFECTS[pick.effect]))

            reason = f" - {pick.reason}" if pick.reason else ""
            layout.addWidget(
                badge("App's pick: " + (", ".join(parts) or "usual") + reason)
            )

        form = QFormLayout()

        for slot, choices in _SLOT_CHOICES.items():
            if slot == "transition" and last:
                continue

            combo = QComboBox()
            combo.addItem(_APP_CHOICE, None)

            for label, preset_id in choices:
                combo.addItem(label, preset_id)

            current = chosen(override, slot)
            combo.setCurrentIndex(max(0, combo.findData(current)) if current else 0)
            combo.setAccessibleName(f"{_SLOT_LABELS[slot]} for scene {scene_number}")
            combo.activated.connect(
                lambda _=0, c=combo, n=scene_number, s=slot: self._choose(
                    n, s, c.currentData()
                )
            )
            line = QHBoxLayout()
            line.addWidget(combo, stretch=1)

            if slot in _APPLY_ALL_SLOTS:
                everywhere = button("Apply to all", variant="ghost")
                everywhere.setToolTip("Use this choice on every scene.")
                everywhere.clicked.connect(
                    lambda _=False, c=combo, s=slot: self._choose_all(
                        s, c.currentData()
                    )
                )
                line.addWidget(everywhere)

            form.addRow(_SLOT_LABELS[slot], line)

        layout.addLayout(form)
        buttons = QHBoxLayout()
        can_preview = self._thread is None and self._runtime_factory is not None

        if not last:
            cut = button("Preview this cut")
            cut.setEnabled(can_preview)
            cut.clicked.connect(
                lambda _=False, n=scene_number: self._handle_preview(n, cut=True)
            )
            buttons.addWidget(cut)

        scene_preview = button("Preview this scene")
        scene_preview.setEnabled(can_preview)
        scene_preview.clicked.connect(
            lambda _=False, n=scene_number: self._handle_preview(n, cut=False)
        )
        buttons.addWidget(scene_preview)

        if override is not None:
            clear = button("Clear my choices", variant="ghost")
            clear.clicked.connect(lambda _=False, n=scene_number: self._clear(n))
            buttons.addWidget(clear)

        buttons.addStretch(1)
        layout.addLayout(buttons)

        return layout

    # ----------------------------------------------------------------------------------- actions

    def _job(self) -> VideoJob | None:
        job_id = self._current_job_id()

        return None if job_id is None else self._job_store.get(job_id)

    def _save(self, job: VideoJob) -> None:
        self._job_store.add(job)
        self._on_change()

    def _choose(self, scene_number: int, slot: str, preset_id: str | None) -> None:
        job = self._job()

        if (
            job is None
            or chosen(job.scene_editing_overrides.get(scene_number), slot) == preset_id
        ):
            return

        set_choice(job, scene_number, slot, preset_id)
        self._save(job)

    def _choose_all(self, slot: str, preset_id: str | None) -> None:
        job = self._job()

        if job is None:
            return

        numbers = sorted(scene.scene_number for scene in job.scenes)

        if slot == "transition":
            numbers = numbers[:-1]

        for number in numbers:
            set_choice(job, number, slot, preset_id)

        self._save(job)

    def _clear(self, scene_number: int) -> None:
        job = self._job()

        if job is None:
            return

        job.scene_editing_overrides.pop(scene_number, None)
        self._save(job)

    def _handle_suggest(self) -> None:
        job = self._job()
        factory = self._runtime_factory

        if job is None or factory is None:
            return

        service = factory.smart_edit_service()  # type: ignore[attr-defined]

        if service is None:
            return

        snapshot = job.model_copy(deep=True)
        job_id = job.id

        def done(plan: object) -> None:
            current = self._job_store.get(job_id)

            if current is None:  # the project was deleted while the call ran
                return

            current.smart_edit_plan = plan  # type: ignore[assignment]
            self._job_store.add(current)
            self._notice = ("Picks made for every scene.", "success")

        self._start(
            lambda: service.suggest(snapshot),
            done,
            "Choosing the edit for each scene...",
        )

    def _handle_preview(self, scene_number: int, *, cut: bool) -> None:
        job = self._job()
        factory = self._runtime_factory

        if job is None or factory is None:
            return

        snapshot = job.model_copy(deep=True)

        def done(path: object) -> None:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(str(path)))))
            self._notice = ("Preview opened in your video player.", "success")

        self._start(
            lambda: factory.preview_service().preview(snapshot, scene_number, cut=cut),  # type: ignore[attr-defined]
            done,
            "Rendering the preview...",
        )

    # ----------------------------------------------------------------------------------- thread

    def _start(
        self,
        work: Callable[[], object],
        done: Callable[[object], None],
        busy_text: str,
    ) -> None:
        if self._thread is not None:
            return

        self._notice = None
        self._done = done
        self._busy = begin_busy(busy_text)
        thread = QThread()
        task = _Task(work)
        task.moveToThread(thread)
        thread.started.connect(task.run)
        task.finished.connect(self._finished)
        task.failed.connect(self._failed)
        task.finished.connect(thread.quit)
        task.failed.connect(thread.quit)
        thread.finished.connect(self._thread_done)
        self._thread = thread
        self._task = task
        thread.start()
        self._on_change()

    def _finished(self, result: object) -> None:
        if self._done is not None:
            self._done(result)

    def _failed(self, message: str) -> None:
        self._notice = (message, "error")

    def _thread_done(self) -> None:
        end_busy(self._busy)

        if self._thread is not None:
            self._thread.wait()
            self._thread = None
            self._task = None

        self._on_change()

    def has_pending(self) -> bool:
        return self._thread is not None

    def wait_for_pending(self, timeout_ms: int) -> bool:
        thread = self._thread

        if thread is None:
            return True

        thread.quit()

        return bool(thread.wait(timeout_ms))
