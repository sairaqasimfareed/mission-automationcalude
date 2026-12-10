"""Spoken delivery polish (2026-12-10): words never change, tags thinned, voice request uses the approved text."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import time  # noqa: E402
from collections.abc import Iterator  # noqa: E402

import pytest  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QCheckBox,
    QLineEdit,
    QVBoxLayout,
    QWidget,
)

from src.desktop.job_store import InMemoryJobStore, JobStore  # noqa: E402
from src.desktop.views.voice_polish_card import VoicePolishController  # noqa: E402
from src.models.delivery_cue import DeliveryCue  # noqa: E402
from src.models.resolved_voice_blueprint import (  # noqa: E402
    ResolvedVoiceBlueprint,
    ResolvedVoiceProfileReference,
    VoiceBlueprintResolutionStatus,
)
from src.models.scene import Scene  # noqa: E402
from src.models.video_job import VideoJob  # noqa: E402
from src.models.voice_directives import VoiceDeliveryMode  # noqa: E402
from src.models.voice_polish import SpokenLinePolish, VoicePolishPlan  # noqa: E402
from src.services.elevenlabs_voice_translation_service import (  # noqa: E402
    ElevenLabsVoiceTranslationService,
)
from src.services.voice_polish_service import (  # noqa: E402
    VoicePolishService,
    current_entry,
    is_faithful,
    narration_hash,
    strip_tags,
    words_of,
)
from tests.test_source_planning import _StubLLMService  # noqa: E402

LINES = [
    "A farmer shot a pig.",
    "He shot it.",
    "Not enough. The manager wanted a hundred.",
    "Neither army fired on the other.",
]


def _job() -> VideoJob:
    job = VideoJob(project_name="P", channel_name="C", niche="n", topic="The Pig War")
    job.scenes = [
        Scene(
            scene_number=i + 1,
            title=f"S{i + 1}",
            narration=text,
            visual_prompt="v",
            estimated_duration_seconds=5,
        )
        for i, text in enumerate(LINES)
    ]

    return job


def test_words_ignore_tags_punctuation_and_case() -> None:
    assert words_of("[dryly] He SHOT it…") == ["he", "shot", "it"]
    assert is_faithful("He shot it.", "[curious] He shot... it")
    assert not is_faithful("He shot it.", "He shot the pig.")
    assert not is_faithful("He shot it.", "")


def test_a_proposal_that_changes_a_word_is_dropped() -> None:
    llm = _StubLLMService(
        "SCENE: 1\nSPOKEN: [curious] A farmer shot a pig...\n"
        "SCENE: 2\nSPOKEN: He killed it.\n"
    )
    result = VoicePolishService(llm_service=llm).suggest(_job(), tags_allowed=True)  # type: ignore[arg-type]

    assert [e.scene_number for e in result] == [1]
    assert result[0].spoken == "[curious] A farmer shot a pig…"


def test_tags_are_removed_when_the_voice_mode_cannot_speak_them() -> None:
    llm = _StubLLMService("SCENE: 2\nSPOKEN: [dryly] He shot it…\n")
    result = VoicePolishService(llm_service=llm).suggest(_job(), tags_allowed=False)  # type: ignore[arg-type]

    assert result[0].spoken == "He shot it…"
    assert (
        "no tags" in llm.requests[0].prompt.lower()
        or "Do NOT use square" in llm.requests[0].prompt
    )


def test_tags_are_thinned_never_two_scenes_in_a_row() -> None:
    llm = _StubLLMService(
        "SCENE: 1\nSPOKEN: [curious] A farmer shot a pig.\n"
        "SCENE: 2\nSPOKEN: [softly] He shot it.\n"
        "SCENE: 3\nSPOKEN: [dryly] Not enough. The manager wanted a hundred.\n"
        "SCENE: 4\nSPOKEN: [wry] Neither army fired on the other.\n"
    )
    result = VoicePolishService(llm_service=llm).suggest(_job(), tags_allowed=True)  # type: ignore[arg-type]
    tagged = [e.scene_number for e in result if "[" in e.spoken]

    assert tagged == [1]  # the share limit for 4 scenes is one tag
    assert all(strip_tags(e.spoken) == e.spoken or e.scene_number == 1 for e in result)


def test_a_scene_the_operator_tagged_by_hand_is_left_alone() -> None:
    job = _job()
    job.delivery_cues = [DeliveryCue(anchor="He shot it.", tag="stern")]
    llm = _StubLLMService("SCENE: 2\nSPOKEN: He shot it…\n")
    result = VoicePolishService(llm_service=llm).suggest(job, tags_allowed=False)  # type: ignore[arg-type]

    assert result == []


def test_a_failing_ai_raises_a_clear_error() -> None:
    service = VoicePolishService(llm_service=_StubLLMService(success=False))  # type: ignore[arg-type]

    with pytest.raises(RuntimeError, match="Polishing the narration failed"):
        service.suggest(_job(), tags_allowed=True)


def test_an_entry_is_ignored_when_the_narration_changed_or_unticked() -> None:
    job = _job()
    job.voice_polish = VoicePolishPlan(
        entries=[
            SpokenLinePolish(
                scene_number=2,
                spoken="He shot it…",
                source_hash=narration_hash(LINES[1]),
            )
        ]
    )

    assert current_entry(job, 2) is not None

    job.voice_polish.entries[0].use = False
    assert current_entry(job, 2) is None

    job.voice_polish.entries[0].use = True
    job.scenes[1].narration = "He fired."
    assert current_entry(job, 2) is None


def _blueprint(**overrides: object) -> ResolvedVoiceBlueprint:
    base: dict[str, object] = dict(
        scene_number=1,
        status=VoiceBlueprintResolutionStatus.RESOLVED,
        profile=ResolvedVoiceProfileReference(
            requested_profile_id="voice.neutral_narrator",
            resolved_profile_id="voice.neutral_narrator",
            display_name="Neutral Narrator",
        ),
        narration_text="He shot it.",
        polished_narration="He shot it…",
    )
    base.update(overrides)

    return ResolvedVoiceBlueprint(**base)  # type: ignore[arg-type]


def test_steady_mode_speaks_the_pauses_but_never_a_tag() -> None:
    request = ElevenLabsVoiceTranslationService().translate(
        _blueprint(
            voice_delivery_mode=VoiceDeliveryMode.CONTINUITY_STITCHING,
            delivery_narration="[dryly] He shot it…",
        ),
        voice_id="v",
    )

    assert request.text == "He shot it…"


def test_tag_mode_speaks_the_approved_tag() -> None:
    request = ElevenLabsVoiceTranslationService().translate(
        _blueprint(
            voice_delivery_mode=VoiceDeliveryMode.EMOTION_TAGS,
            delivery_narration="[dryly] He shot it…",
        ),
        voice_id="v",
    )

    assert request.text == "[dryly] He shot it…"


# ------------------------------------------------------------------------------------ the card


@pytest.fixture(scope="module")
def qapp() -> Iterator[QApplication]:
    app = QApplication.instance() or QApplication([])

    yield app  # type: ignore[misc]


class _FakeService:
    def suggest(
        self,
        job: VideoJob,
        scene_numbers: list[int] | None = None,
        *,
        tags_allowed: bool,
    ) -> list[SpokenLinePolish]:
        return [
            SpokenLinePolish(
                scene_number=2,
                spoken="He shot it…",
                source_hash=narration_hash(LINES[1]),
            )
        ]


def _controller(tmp_path: object) -> tuple[VoicePolishController, VideoJob, JobStore]:
    store = InMemoryJobStore()
    job = _job()
    store.add(job)
    changes: list[int] = []
    controller = VoicePolishController(
        job_store=store,
        service_factory=lambda: _FakeService(),  # type: ignore[arg-type,return-value]
        on_change=lambda: changes.append(1),
        current_job_id=lambda: job.id,
    )

    return controller, job, store


def _build(controller: VoicePolishController, job: VideoJob) -> QWidget:
    host = QWidget()
    layout = QVBoxLayout(host)
    controller.build(job, layout)

    return host


def test_the_card_builds_for_a_job_with_no_polish_and_for_a_job_without_scenes(
    qapp: QApplication, tmp_path: object
) -> None:
    controller, job, _ = _controller(tmp_path)
    _build(controller, job)
    empty = VideoJob(project_name="P", channel_name="C", niche="n", topic="t")
    _build(controller, empty)


def test_polish_then_review_edit_untick_and_remove(
    qapp: QApplication, tmp_path: object
) -> None:
    controller, job, store = _controller(tmp_path)
    controller._handle_polish()
    deadline = time.time() + 10

    while job.id in controller._running and time.time() < deadline:
        qapp.processEvents()
        time.sleep(0.01)

    qapp.processEvents()
    job = store.get(job.id)  # type: ignore[assignment]
    assert job.voice_polish.entry_for(2) is not None

    host = _build(controller, job)
    boxes = [b for b in host.findChildren(QCheckBox) if b.text() == "#2"]
    assert boxes and boxes[0].isChecked()

    # a worded change is refused, a punctuation change is kept
    controller._save_text(2, "He killed it.")
    assert job.voice_polish.entry_for(2).spoken == "He shot it…"  # type: ignore[union-attr]
    controller._save_text(2, "He shot it - ")
    assert job.voice_polish.entry_for(2).edited  # type: ignore[union-attr]

    controller._set_use(2, False)
    assert current_entry(job, 2) is None

    controller._remove(2)
    assert job.voice_polish.entry_for(2) is None
    assert not any(
        isinstance(w, QLineEdit) and w.text().startswith("He")
        for w in _build(controller, job).findChildren(QLineEdit)
    )


def test_changing_the_wording_marks_an_existing_voiceover_stale(
    qapp: QApplication, tmp_path: object
) -> None:
    from src.models.audio_timeline import AudioTimeline

    controller, job, store = _controller(tmp_path)
    job.voice_polish.upsert(
        SpokenLinePolish(
            scene_number=2, spoken="He shot it…", source_hash=narration_hash(LINES[1])
        )
    )
    job.audio_timeline = AudioTimeline()
    controller._set_use(2, False)

    assert any(r.artifact == "audio_timeline" for r in job.stale_artifacts)


def test_an_approved_spoken_version_reaches_the_scene_blueprint() -> None:
    from src.services.genre_profile_registry_service import GenreProfileRegistryService
    from src.services.genre_voice_directive_generation_service import (
        GenreVoiceDirectiveGenerationService,
    )
    from src.services.voice_cast_service import attach_line_blueprints
    from src.services.voice_profile_registry_service import VoiceProfileRegistryService
    from src.services.voice_resolution_runtime import VoiceResolutionRuntimeFactory

    runtime = VoiceResolutionRuntimeFactory().build(
        profiles=VoiceProfileRegistryService.with_default_profiles().list_all()
    )
    directives = GenreVoiceDirectiveGenerationService(
        genre_registry=GenreProfileRegistryService.with_default_profiles(),
        voice_profile_registry=runtime.voice_profile_registry,
    )
    job = _job()
    job.voice_polish.upsert(
        SpokenLinePolish(
            scene_number=2,
            spoken="[dryly] He shot it…",
            source_hash=narration_hash(LINES[1]),
        )
    )
    tagged = _blueprint(
        scene_number=2, narration_text="He shot it.", polished_narration=None
    )
    plain = _blueprint(scene_number=1, narration_text=LINES[0], polished_narration=None)

    attach_line_blueprints(
        job=job,
        scenes=job.scenes,
        blueprints=[plain, tagged],
        directive_service=directives,
        resolution_runtime=runtime,
        genre_id=job.genre_id,
        language="English",
    )

    assert tagged.polished_narration == "He shot it…"
    assert tagged.delivery_narration == "[dryly] He shot it…"
    assert plain.polished_narration is None and plain.delivery_narration is None
