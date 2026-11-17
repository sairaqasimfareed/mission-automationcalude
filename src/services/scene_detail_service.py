"""The per-scene detail pass: the scene-specific part of each clip's prompt, in concrete words.

Lake Nyos prompts ran 380-500 characters of labels ("Environment: Village. Lighting: Natural
daylight.") and a clip generated from that has nothing to be faithful to. The compiler assembles what
repeats (the project style sheet, each place's and character's description, the shot plan); this
service writes what only a writer can supply for each scene - who or what is in the frame, what
they do and how, beat by beat across the clip, then in one short closing the light, camera and
sound (2026-10-24: it used to be mostly light, textures, camera and mood, and the clips showed
props and atmosphere instead of the narration's action) - in a few batched calls (8 scenes each).

Only scenes that need it are written: a graphic scene (its words on screen come from the narration)
is skipped, and a scene that already has a detail written from the same inputs is kept, so a rerun
costs nothing and a failed batch loses only that batch.
"""

from __future__ import annotations

import logging
import re

from src.models.scene import Scene
from src.models.scene_detail import (
    MAX_SCENE_DETAIL_CHARACTERS,
    SceneDetail,
    SceneDetailPlan,
)
from src.models.shot_planning import TemporalActionBeat
from src.models.video_job import VideoJob
from src.services.genre_visual_mood import visual_direction
from src.services.identity_use import bible_in_use
from src.services.llm.labeled_block_parser import extract_labeled_field, split_blocks
from src.services.llm.llm_service import LLMService
from src.services.scene_detail_source import scene_detail_source_hash
from src.services.scene_visual_treatment import renders_as_graphic
from src.shared.llm.models import LLMProvider
from src.shared.llm.request import LLMRequest

logger = logging.getLogger(__name__)

# "SCENE 18 DETAIL: text" / "SCENE: 18 - DETAIL: text" on one line (and the text may run on).
_INLINE_BLOCK = re.compile(
    r"^[#*_`>\-\s]*SCENE[\s*_`]*:?[\s*_`]*(\d+)[\s*_`:.\-\u2013\u2014]*DETAIL[\s*_`]*:[\s*_`]*(.+)$",
    re.IGNORECASE | re.DOTALL,
)

BATCH_SIZE = 8

_DRY_RUN_RESPONSE = "NONE"

# A detail shorter than this cannot carry who is in the frame, what they do and the closing light.
_MIN_USEFUL_CHARACTERS = 120


def _shorten(text: str, limit: int) -> str:
    cleaned = " ".join(text.split())

    return (
        cleaned if len(cleaned) <= limit else cleaned[:limit].rsplit(" ", 1)[0] + "..."
    )


class SceneDetailService:
    def __init__(
        self,
        *,
        llm_service: LLMService,
        profile_ids: list[str] | None = None,
        estimated_cost_usd: float = 0.0,
        batch_size: int = BATCH_SIZE,
    ) -> None:
        if estimated_cost_usd < 0:
            raise ValueError("Estimated scene detail cost cannot be negative.")

        if batch_size < 1:
            raise ValueError("The batch size must be at least 1.")

        self.llm_service = llm_service
        self.profile_ids = profile_ids
        self.estimated_cost_usd = estimated_cost_usd
        self.batch_size = batch_size

    # ----------------------------------------------------------------- what is needed

    @staticmethod
    def source_hash(job: VideoJob, scene: Scene) -> str:
        plan = job.cinematic_shot_plan
        bible = bible_in_use(job)

        return scene_detail_source_hash(
            scene=scene,
            shot=plan.shot_for_scene(scene.scene_number) if plan is not None else None,
            continuity=(
                bible.entry_for_scene(scene.scene_number) if bible is not None else None
            ),
        )

    @staticmethod
    def _is_graphic(job: VideoJob, scene: Scene) -> bool:
        plan = job.cinematic_shot_plan
        bible = bible_in_use(job)

        return renders_as_graphic(
            scene=scene,
            entry=(
                bible.entry_for_scene(scene.scene_number) if bible is not None else None
            ),
            shot=plan.shot_for_scene(scene.scene_number) if plan is not None else None,
            filmed_by_operator=scene.scene_number in job.current_scene_visuals,
        )

    def scenes_needing_detail(self, job: VideoJob) -> list[Scene]:
        """Live-action scenes with no detail yet, or one written from inputs that have
        since changed."""

        current = job.scene_detail_plan or SceneDetailPlan()

        return [
            scene
            for scene in sorted(job.scenes, key=lambda s: s.scene_number)
            if not self._is_graphic(job, scene)
            and not current.current_text_for(
                scene.scene_number, self.source_hash(job, scene)
            )
        ]

    # -------------------------------------------------------------------------- write

    def draft(self, job: VideoJob) -> SceneDetailPlan:
        """The plan with a current detail for every live-action scene it can write. Raises
        RuntimeError only when no batch at all produced anything."""

        if job.cinematic_shot_plan is None:
            raise ValueError("Scene details need the cinematic shot plan.")

        wanted = self.scenes_needing_detail(job)
        kept = [
            detail
            for detail in (job.scene_detail_plan or SceneDetailPlan()).details
            if any(
                scene.scene_number == detail.scene_number
                and self.source_hash(job, scene) == detail.source_hash
                for scene in job.scenes
            )
        ]
        written: dict[int, SceneDetail] = {}
        failures: list[str] = []

        for start in range(0, len(wanted), self.batch_size):
            batch = wanted[start : start + self.batch_size]

            try:
                written.update(self._write_batch(job, batch))
            except RuntimeError as error:
                failures.append(str(error))
                logger.warning(
                    "Scene detail batch (scenes %s-%s) failed: %s",
                    batch[0].scene_number,
                    batch[-1].scene_number,
                    error,
                )

        if wanted and not written and failures:
            raise RuntimeError(failures[0])

        missing = [s.scene_number for s in wanted if s.scene_number not in written]

        if missing:
            logger.info("No detail written for scenes %s", missing)

        details = [d for d in kept if d.scene_number not in written] + list(
            written.values()
        )

        return SceneDetailPlan(details=sorted(details, key=lambda d: d.scene_number))

    def _write_batch(
        self, job: VideoJob, scenes: list[Scene]
    ) -> dict[int, SceneDetail]:
        request = LLMRequest(
            provider=LLMProvider.OPENAI,
            model="provider-default-model",
            prompt=self._build_prompt(job, scenes),
            system_prompt=(
                "You are a cinematographer writing the shot description a video "
                "generator will film from. Each clip is generated on its own, with "
                "no memory of the others, so you describe what is physically in "
                "front of the camera in concrete detail. You never add events the "
                "script and the shot do not contain."
            ),
            prompt_version="scene_detail_prompt_v1.8.0",
            dry_run_response=_DRY_RUN_RESPONSE,
            metadata={
                "agent": "SceneDetailService",
                "workflow": "scene_detail",
                "scenes": ",".join(str(s.scene_number) for s in scenes),
            },
        )
        result = self.llm_service.generate(
            request,
            estimated_cost_usd=self.estimated_cost_usd,
            profile_ids=self.profile_ids,
        )

        if not result.is_success:
            error = (
                result.result.error_message or "All configured LLM providers failed."
            )

            raise RuntimeError(f"Writing scene details failed: {error}")

        content = (result.result.content or "").strip()
        by_number = {scene.scene_number: scene for scene in scenes}
        details: dict[int, SceneDetail] = {}

        for block in split_blocks(content):
            number_raw = extract_labeled_field(block, "SCENE")
            text = extract_labeled_field(block, "DETAIL")
            setting = extract_labeled_field(block, "SETTING")

            if not number_raw or not (text or setting):
                # Live, 2026-10-10: a reply wrote "SCENE 18 DETAIL: ..." on one line, so the last
                # two scenes of a batch were silently lost.
                inline = _INLINE_BLOCK.match(block.strip())

                if inline is not None:
                    number_raw, text = inline.group(1), inline.group(2).strip()

            if not number_raw or not (text or setting):
                continue

            digits = "".join(ch for ch in number_raw if ch.isdigit())

            if not digits or int(digits) not in by_number:
                continue

            number = int(digits)

            # The split form: a setting, one text per planned beat, a closing. Used only when the reply gave
            # every beat the shot plan has - a missing one would put the wrong text on a beat.
            wanted_beats = len(self._planned_beats(job, by_number[number]))
            beat_texts = (
                self._read_beats(block, wanted_beats)
                if setting and wanted_beats
                else None
            )
            closing = extract_labeled_field(block, "CLOSING") or ""

            structured: tuple[str, list[str], str] | None = None

            if setting and beat_texts is not None:
                structured = (setting, beat_texts, closing)
                text = " ".join(
                    part for part in (setting, *beat_texts, closing) if part.strip()
                )
            elif not text:
                logger.warning(
                    "Scene %s: the reply did not give all %d beats - nothing is used for it",
                    number,
                    wanted_beats,
                )
                continue

            cleaned = " ".join(text.split())

            if len(cleaned) < _MIN_USEFUL_CHARACTERS:
                logger.warning(
                    "Scene %s: the written detail is too short to use (%d characters)",
                    number,
                    len(cleaned),
                )
                continue

            if len(cleaned) > MAX_SCENE_DETAIL_CHARACTERS:
                cleaned = cleaned[:MAX_SCENE_DETAIL_CHARACTERS].rsplit(" ", 1)[0]

            try:
                details[number] = SceneDetail(
                    scene_number=number,
                    text=cleaned,
                    source_hash=self.source_hash(job, by_number[number]),
                    setting=structured[0] if structured else "",
                    beats=structured[1] if structured else [],
                    closing=structured[2] if structured else "",
                )
            except ValueError as error:
                # A beat or setting too long for the model (or empty): keep the one-paragraph form of
                # the same reply when there is one, else nothing for this scene.
                logger.warning(
                    "Scene %s: the split detail was refused (%s)", number, error
                )

                if structured is not None:
                    details[number] = SceneDetail(
                        scene_number=number,
                        text=cleaned,
                        source_hash=self.source_hash(job, by_number[number]),
                    )

        if not details and content and content.upper() != "NONE":
            logger.warning(
                "Scene detail reply gave nothing usable (%d characters): %s",
                len(content),
                " ".join(content.split())[:400],
            )

        return details

    @staticmethod
    def _planned_beats(job: VideoJob, scene: Scene) -> list[TemporalActionBeat]:
        """The shot plan's beats for the scene, in time order ([] when the shot has none)."""

        plan = job.cinematic_shot_plan
        shot = plan.shot_for_scene(scene.scene_number) if plan is not None else None

        if shot is None:
            return []

        return sorted(shot.temporal_action_beats, key=lambda b: b.start_offset_seconds)

    @staticmethod
    def _read_beats(block: str, wanted: int) -> list[str] | None:
        """The text of "BEAT 1" ... "BEAT n" in a reply block, or None when any of them is missing or
        empty (a partial set would put a beat's text on the wrong beat)."""

        texts: list[str] = []

        for number in range(1, wanted + 1):
            match = re.search(
                rf"^[ \t]*(?:[#>*_`\-][ \t]*)*BEAT[ \t]*{number}\b[^:\n]*:[*_`]*[ \t]*(.+)$",
                block,
                re.IGNORECASE | re.MULTILINE,
            )

            if match is None:
                return None

            # a time window the writer repeated ("[0-2s]") is not part of the text
            text = re.sub(r"^\[[^\]]*\]\s*", "", match.group(1).strip()).strip()

            if not text:
                return None

            texts.append(text)

        return texts

    # ------------------------------------------------------------------------ prompt

    @staticmethod
    def _build_prompt(job: VideoJob, scenes: list[Scene]) -> str:
        plan = job.cinematic_shot_plan
        bible = bible_in_use(job)
        brief = job.production_semantic_brief
        look = job.project_look.as_prompt_sentence() if job.project_look else ""
        direction = visual_direction(job.genre_id, job.style_brief)
        hook = job.story_treatment.accepted_hook if job.story_treatment else ""
        first_number = min((s.scene_number for s in job.scenes), default=0)
        wanted = job.current_scene_visuals
        descriptions = (
            {i.name: i.canonical_description for i in bible.identities}
            if bible is not None
            else {}
        )
        by_number = {scene.scene_number: scene for scene in job.scenes}
        blocks: list[str] = []

        for scene in scenes:
            shot = plan.shot_for_scene(scene.scene_number) if plan is not None else None
            entry = (
                bible.entry_for_scene(scene.scene_number) if bible is not None else None
            )
            lines = [
                f"SCENE {scene.scene_number}",
                f"Narration: {scene.narration_for_prompt}",
            ]
            planned = SceneDetailService._planned_beats(job, scene)

            if planned:
                lines.append(
                    f"Beats to write: {len(planned)} - "
                    + "; ".join(
                        f"BEAT {index} is seconds {beat.start_offset_seconds:g}-"
                        f"{beat.end_offset_seconds:g} (the plan's own note, a hint only - the "
                        f"narration and the style brief win: {beat.description})"
                        for index, beat in enumerate(planned, start=1)
                    )
                )
            else:
                lines.append(
                    "Beats to write: none - write the single DETAIL paragraph."
                )

            if scene.scene_number in wanted:
                lines.append(
                    "REQUIRED ON-SCREEN VISUAL (the operator's own instruction - build "
                    "this scene's paragraph around it, in concrete detail, and show "
                    f"nothing that contradicts it): {wanted[scene.scene_number]}"
                )

            if hook and scene.scene_number == first_number:
                lines.append(
                    "Opening image the operator approved - build this scene's paragraph "
                    f"around it, keeping the narration's own subject: {hook}"
                )

            before = by_number.get(scene.scene_number - 1)
            after = by_number.get(scene.scene_number + 1)

            if before is not None:
                lines.append(
                    f"Beat before: {_shorten(before.narration_for_prompt, 160)}"
                )

            if after is not None:
                lines.append(f"Beat after: {_shorten(after.narration_for_prompt, 160)}")

            # The shot plan's own "action" and the continuity bible's location were invented by an
            # earlier model from the same narration (live, 2026-10-29: a printing press and a Pacific
            # chart in a script about a desert label), so only the camera is passed on.
            if shot is not None:
                lines.append(
                    f"Camera: {shot.shot_size.value.replace('_', ' ')}, "
                    f"{shot.shot_angle.value.replace('_', ' ')}, "
                    f"{shot.movement.value} movement, {shot.lens}."
                )

            if entry is not None:
                state = entry.outgoing_state
                lines.append(
                    f"Light: {state.lighting}; time: {state.time_of_day}; "
                    f"weather: {state.weather}."
                )

                for name in entry.on_screen_entity_names:
                    if name in descriptions:
                        lines.append(
                            f"On screen - {name}: {_shorten(descriptions[name], 350)}"
                        )

            if brief is not None:
                for segment in brief.segments:
                    if segment.segment_number == scene.scene_number and (
                        segment.reveal_protected
                    ):
                        lines.append(
                            "Do not show or imply anything beyond: "
                            f"{segment.narrative_intent}."
                        )

            blocks.append("\n".join(lines))

        return (
            f"Topic: {job.topic}\n"
            + (f"{look}\n" if look else "")
            + (
                "Genre treatment - let the light, framing, camera and sound follow it, "
                f"without adding anything the scene does not contain: {direction}\n"
                if direction
                else ""
            )
            + "\nScenes to describe:\n\n"
            + "\n\n".join(blocks)
            + "\n\nFor EACH scene above write one block, blocks separated by a line "
            "of three dashes, in exactly this form:\n"
            "SCENE: <the scene number>\n"
            "SETTING: <ONE line, 25-45 words, only what is true of the WHOLE clip: the place "
            "and the era in one short clause, then WHO or WHAT is in the shot and WHERE in "
            "the frame>\n"
            "BEAT 1: <ONE line, 12-35 words: what the subject DOES in the first window and "
            "HOW - the movement, the gesture or the camera move, with where it starts and "
            "where it ends. Say only what happens in THIS window; never repeat the setting>\n"
            "BEAT 2: <the same for the second window - write exactly as many BEAT lines as "
            "the scene's 'Beats to write' says, in time order>\n"
            "CLOSING: <ONE line, at most TWO short sentences: the light, the camera and the "
            "sound>\n\n"
            "A scene whose 'Beats to write' says none gets the single form instead:\n"
            "SCENE: <the scene number>\n"
            "DETAIL: <ONE paragraph on ONE line, 70-110 words: the place and the era, who or "
            "what is in the shot and where, what they do in the order it happens from the "
            "first second to the last, then the light, the camera and the sound in at most "
            "TWO short sentences>\n\n"
            "Each BEAT is shown to the video generator inside its own time window, so it "
            "must make sense on its own beside the setting; one beat never describes what "
            "another beat shows. Most of the words go on the BEAT lines. The narration's "
            "own subject must be "
            "visible and doing what the narration says (a person acting, an object "
            "changing), not only a still arrangement of props around it. When the "
            "narration only states a fact or names a title, show its subject plainly "
            "and let ONE clear action of that subject carry the clip. Do not spend words on textures, "
            "materials, mood or colour beyond what CLOSING allows.\n\n"
            "THE ACTION (a clip that only shimmers is a failed clip): the BEAT lines (or the "
            "action of a DETAIL paragraph) must contain one "
            "action a viewer can SEE the subject perform, with a start pose and a different "
            "end pose inside the clip - a hand lifts the crown from its cushion and turns it; "
            "a figure steps to the door and stops; a page is turned and smoothed flat. Flame, "
            "dust, breath, smoke, a cloth stirring or the light shifting may accompany it but "
            "never count as it. When the narration states a fact, show the subject doing what "
            "that fact implies ('their uncle took the crown' is a hand taking the crown). Use "
            "only the people and objects already in the shot - the action adds no new one. "
            "Never write that the frame freezes, holds or goes motionless unless the narration "
            "says so. A camera move says how the framing ENDS ('pushes in until his shoulders "
            "fill the frame'), never only 'slowly pushes in'.\n\n"
            "The style sheet may name more than one place or era (for example a story "
            "set in the past with a present-day frame). Decide from the narration and "
            "the scene's setting which ONE of them this scene is in, and open the "
            "paragraph by stating it concretely - the place and the era, e.g. 'In a "
            "mudbrick house in ancient Egypt, about 1000 BCE, ...'. Never mix in "
            "light, rooms, objects or sounds that belong to the other one.\n\n"
            "The picture must carry THIS beat's meaning (the 'Beat before' and "
            "'Beat after' lines are only context, never what to show). A beat that "
            "asks a question or only links two ideas gets one plain, quiet shot of the "
            "video's own subject, not a new object or event. Use only the objects, "
            "places and people the narration or the style brief names; anything else "
            "is the plain room, table, lamp and light the style brief describes. "
            "The one exception: when the scene's own visual line names ONE small prop "
            "that belongs in that room (brass dividers, a magnifying glass, a pencil), "
            "show it, merely present or handled, and add no other. "
            "Never name a city, country or year the narration and style brief do not "
            "name. A room or table the style brief describes is not an era: open with "
            "the room alone ('In a dim chart room, ...') and never date it, even when "
            "the maps on its table are from a certain decade.\n\n"
            "Writing on a map, sheet, sign or card is never readable: a video "
            "generator garbles words. Describe it as a band, line or block of "
            "unreadable lettering or ink marks. Never spell out a word, never say a "
            "label is legible or in capitals, and end any such scene's paragraph with "
            "'no legible words or lettering'.\n\n"
            "Rules: describe only what the narration and the style brief "
            "contain; add no event, person or object they do not imply; no on-screen "
            "text; never the words 'same', 'as before' or 'similar'; do not repeat "
            "the on-screen descriptions above, build on them."
        )
