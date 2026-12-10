from __future__ import annotations

from src.models.content_decision_record import ContentDecisionRecord, DecisionCategory
from src.models.invalidation import StaleArtifact
from src.models.video_job import VideoJob

# The selective invalidation matrix: trigger -> the VideoJob field
# names an already-produced artifact lives in, that no longer reflect
# the job's current state once the trigger fires. Only fields that
# currently hold something get flagged - an empty/unset artifact has
# nothing to invalidate. These are the three examples the production-
# hardening spec names explicitly.
#
# Public (no leading underscore): Content Studio Redesign, Phase 14's
# "Unlock impact analysis" reuses this exact list rather than
# maintaining a second, drifting one - "the actual dependent
# production assets," not a generic message, are precisely whichever
# of these fields currently hold something.
SCRIPT_CHANGE_DOWNSTREAM_FIELDS = (
    "scenes",
    "scene_asset_states",
    "video_clips",
    "audio_timeline",
    "video_timeline",
    "render_result",
)

_SCENE_REPLACEMENT_DOWNSTREAM = (
    # video_clips is deliberately excluded: SceneAssetVideoClipBuilderService
    # rebuilds it synchronously as part of the very call that triggers
    # this invalidation, so it is never actually stale by the time
    # on_scene_replaced() runs.
    "video_timeline",
    "render_result",
)

_SCENES_REPLANNED_DOWNSTREAM = (
    # Scene-number keyed: the voiceover (one track per old scene) and everything built on it.
    "audio_timeline",
    "video_timeline",
    "render_result",
)

_VIDEO_SHAPE_DOWNSTREAM = (
    # The timeline holds the output size and each clip's framing; the render was made at the old
    # shape. Clips and audio keep what they were generated as.
    "video_timeline",
    "render_result",
)

_AUDIO_REGENERATION_DOWNSTREAM = (
    # video_timeline is deliberately excluded: GenreTimelinePipelineService
    # builds it purely from scenes/clips/genre_id - it embeds no audio
    # data at all, so regenerating voice/music/SFX never actually makes
    # an already-built timeline stale, only a render that already mixed
    # the old audio into its output.
    "render_result",
)


_SPOKEN_WORDING_DOWNSTREAM = (
    # The voiceover was spoken from the old wording; only a new voiceover (and the render built on it) matches.
    "audio_timeline",
    "render_result",
)


class InvalidationService:
    """
    Formalizes which already-produced artifacts stop reflecting a
    job's current state when an upstream artifact changes.

    Non-destructive: appends StaleArtifact records to
    VideoJob.stale_artifacts rather than clearing the fields
    themselves, matching the append-only philosophy content_decisions/
    script_version_history already use elsewhere in this codebase - a
    stale render result or timeline is still there to inspect, just
    flagged as no longer trustworthy as-is until the affected stage is
    re-run (which should call clear_stale() for what it just
    regenerated).
    """

    def on_script_changed(
        self, job: VideoJob, *, reason: str = "The script was revised."
    ) -> list[StaleArtifact]:
        return self._mark_stale(
            job,
            SCRIPT_CHANGE_DOWNSTREAM_FIELDS,
            reason=reason,
            triggered_by="script_change",
        )

    def on_scene_replaced(
        self, job: VideoJob, *, scene_number: int, reason: str | None = None
    ) -> list[StaleArtifact]:
        message = reason or f"Scene {scene_number}'s asset was replaced."

        return self._mark_stale(
            job,
            _SCENE_REPLACEMENT_DOWNSTREAM,
            reason=message,
            triggered_by="scene_replacement",
        )

    def on_scenes_replanned(
        self, job: VideoJob, *, reason: str = "Scenes were planned again."
    ) -> list[StaleArtifact]:
        return self._mark_stale(
            job,
            _SCENES_REPLANNED_DOWNSTREAM,
            reason=reason,
            triggered_by="scene_replanning",
        )

    def on_video_shape_changed(
        self, job: VideoJob, *, reason: str = "The video shape was changed."
    ) -> list[StaleArtifact]:
        return self._mark_stale(
            job,
            _VIDEO_SHAPE_DOWNSTREAM,
            reason=reason,
            triggered_by="video_shape_change",
        )

    def on_spoken_wording_changed(
        self, job: VideoJob, *, reason: str = "The spoken wording was changed."
    ) -> list[StaleArtifact]:
        return self._mark_stale(
            job,
            _SPOKEN_WORDING_DOWNSTREAM,
            reason=reason,
            triggered_by="spoken_wording_change",
        )

    def on_audio_regenerated(
        self, job: VideoJob, *, reason: str = "Audio was regenerated."
    ) -> list[StaleArtifact]:
        return self._mark_stale(
            job,
            _AUDIO_REGENERATION_DOWNSTREAM,
            reason=reason,
            triggered_by="audio_regeneration",
        )

    @staticmethod
    def is_stale(job: VideoJob, artifact: str) -> bool:
        return any(record.artifact == artifact for record in job.stale_artifacts)

    @staticmethod
    def clear_stale(job: VideoJob, artifact: str) -> None:
        """Call once the named artifact has been regenerated fresh."""

        job.stale_artifacts = [
            record for record in job.stale_artifacts if record.artifact != artifact
        ]

    @staticmethod
    def _mark_stale(
        job: VideoJob,
        fields: tuple[str, ...],
        *,
        reason: str,
        triggered_by: str,
    ) -> list[StaleArtifact]:
        already_stale = {record.artifact for record in job.stale_artifacts}
        new_records: list[StaleArtifact] = []

        for field_name in fields:
            if field_name in already_stale:
                continue

            value = getattr(job, field_name, None)
            has_value = bool(value) if isinstance(value, list) else value is not None

            if not has_value:
                continue

            record = StaleArtifact(
                artifact=field_name, reason=reason, triggered_by=triggered_by
            )
            job.stale_artifacts.append(record)
            new_records.append(record)

        if new_records:
            # Content Studio Redesign, Phase 18: surface invalidation in
            # the unified Activity History alongside generation/approval/
            # restore/lock events - job.stale_artifacts remains the
            # detailed per-field ledger this class already owns, this is
            # just one human-readable headline entry per invalidation
            # event, not a duplicate of that ledger.
            artifact_names = ", ".join(record.artifact for record in new_records)
            job.content_decisions.append(
                ContentDecisionRecord(
                    stage="invalidation",
                    summary=f"{reason} ({artifact_names} marked stale.)",
                    category=DecisionCategory.INVALIDATION,
                    metadata={"triggered_by": triggered_by},
                )
            )

        return new_records
