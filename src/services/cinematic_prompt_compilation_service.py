from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from typing import NamedTuple

from src.models.cinematic_prompt import CinematicPromptPackage, ResolvedCinematicPrompt
from src.models.dialogue import speakers_in
from src.models.production_semantic_brief import ProductionSemanticBrief
from src.models.project_look import ProjectLook
from src.models.scene import Scene
from src.models.scene_detail import SceneDetailPlan
from src.models.shot_planning import (
    CinematicShotPlan,
    ShotAngle,
    ShotMovement,
    ShotSize,
    ShotSpecification,
    TemporalActionBeat,
)
from src.models.visual_continuity import (
    CanonicalEntityIdentity,
    CanonicalEntityType,
    ClipContinuityEntry,
    VisualContinuityBible,
)
from src.services.dialogue_prompt import dialogue_prompt_text, speakers_before
from src.services.person_matching import find_person
from src.services.prompt_tailoring import (
    look_with_fixed_camera,
    look_without_face_rules,
    short_place_description,
    without_unsupported_present_day,
)
from src.services.prompt_wording import (
    is_unspecified,
    relative_words_in,
    without_leading_relative_wording,
)
from src.services.scene_detail_source import scene_detail_source_hash
from src.services.scene_visual_treatment import (
    exact_text_for,
    main_place,
    renders_as_graphic,
)
from src.services.style_line_store import with_style_line


class _ResolvedSceneFields(NamedTuple):
    """
    Everything about one scene's compiled prompt that never varies
    per sub-clip window - identity, environment, lighting,
    composition, lens/camera, and the reveal-safety note. Shared by
    _compile_one() (the single, whole-scene prompt) and
    compile_sub_clip_prompts() (Phase 5: one prompt per real sub-clip
    of a split scene) so both build their prompt text from exactly
    the same resolved fields, differing only in how they describe
    action/duration for their own window.
    """

    shot: ShotSpecification | None
    identities: list[str]
    reference_asset_ids: list[str]
    environment: str
    lighting: str
    composition: str
    lens: str
    camera: str
    reveal_note: str
    action: str
    look: str = ""
    # The scene-specific paragraph (SceneDetailPlan) when a current one exists.
    detail: str = ""
    # The same description in its split form, only when it fits the shot's beats one to one:
    # the clip-wide setting, one text per planned beat, and the closing light and sound.
    detail_setting: str = ""
    detail_beats: tuple[str, ...] = ()
    detail_closing: str = ""
    # Character-Oriented Video: the speaking sentences (empty for a narrated scene).
    dialogue: str = ""
    # False for a graphic scene shown as live footage: its shot plan's beats
    # describe the graphic, so they are not used.
    use_beats: bool = True
    # What the operator wants the scene to show ("" = nothing was asked for).
    visual: str = ""
    # The only words a graphic scene may show on screen (None = not a graphic).
    graphic_text: str | None = None


_STANDARD_NEGATIVE_CONSTRAINTS = (
    "no on-screen text, logos, or watermarks",
    "no identity drift from the described person/location",
    "no unrelated subjects or events",
    "no continuity discontinuities with the stated incoming state",
)

# Real-world finding pending, 2026-09-14: ShotPlanningService already
# generates per-shot TemporalActionBeat timecodes (e.g. "0-2s establish,
# 2-5s action, 5-8s reveal") but nothing ever rendered them into the
# compiled prompt text sent to Google Flow - only the shot's single
# flat `action` string was used. Whether Veo actually respects precise
# sub-second timecodes inside one short clip, rather than treating them
# as inert text, has not yet been verified against a real generation.
# This flag is the single switch to flip back to the flat `action` line
# for every shot once that's tested - no code restructuring needed,
# same "one manually-flipped constant" discipline as
# ScenePlannerAgent's own _MAXIMUM_SCENE_DURATION_SECONDS.
_USE_SHOT_BY_SHOT_BEATS = True


def _beat_time(seconds: float) -> str:
    """A beat boundary for the prompt: the nearest half second ("1.5", "7"), not
    "1.51914". A scene is cut into windows at the narration's own length, so the
    boundaries came out as long fractions that mean nothing to a video generator."""

    return f"{round(seconds * 2) / 2:g}"


def _beat_window(start: float, end: float) -> str:
    """ "[start-end s]" with both ends on half seconds and never an empty window."""

    start_text, end_text = _beat_time(start), _beat_time(end)

    if float(end_text) <= float(start_text):
        end_text = f"{float(start_text) + 0.5:g}"

    return f"[{start_text}-{end_text}s]"


def _graphic_text_rule(graphic_text: str | None) -> str:
    """The sentence a graphic scene's prompt ends with, telling the generator which
    words it may put on screen.

    The negative-constraint list is stored on each prompt but never sent to Muse or
    Flow, so the exact-text rule it carried never reached the generator - and Muse
    wrote its own text (live, 2026-10-07, medical content: "safely" for "can be
    given", "modestly" dropped, an invented "Source:" line and a "Trusted Info"
    badge). Muse follows plain sentences, so the rule is part of the prompt itself."""

    if not graphic_text:
        return ""

    return (
        f' On-screen text rule: use only the words of this narration: "{graphic_text}". '
        "You may arrange them as a headline and short points, but add no other "
        'words, numbers, sources, citations, badges, "trusted" labels or labels on '
        "icons, and make no claim stronger than the narration's own wording. Keep "
        'its qualifiers such as "can", "may" and "modestly".'
    )


def _avoid_rule(graphic_text: str | None) -> str:
    """The sentence a live-action scene's prompt ends with, saying what must not appear.

    The stored negative-constraint list never reached Muse or Flow (see
    _graphic_text_rule), so a generated clip could carry captions, logos or watermarks
    the scene never asked for (live, 2026-10-07: a stray text panel in a kitchen scene).
    Said in plain words and in the prompt itself, short enough to cost nothing. A graphic
    scene gets its own exact-text rule instead, so it is not given this one.
    """

    if graphic_text:
        return ""

    return (
        " Do not show any text, captions, logos or watermarks, and nothing unrelated "
        "to this scene."
    )


def _identity_text(identity: CanonicalEntityIdentity) -> str:
    """A recurring identity as the prompt repeats it: its description, then its outfit when
    one is written (Character-Oriented Video)."""

    if not identity.outfit:
        return identity.canonical_description

    return f"{identity.canonical_description.rstrip('.')}. Outfit: {identity.outfit.rstrip('.')}"


def _voices_for(scene: Scene, bible: VisualContinuityBible) -> dict[str, str]:
    """Each speaker of this scene's written voice, for the speakers that have one."""

    voices: dict[str, str] = {}

    for speaker in speakers_in(scene.dialogue):
        person = find_person(bible, speaker)

        if person is not None and person.voice:
            voices[speaker] = person.voice

    return voices


def _visual_sentence(visual: str) -> str:
    """The operator's own on-screen visual as a prompt sentence, or "" when there is none."""

    return f"On screen: {visual.rstrip('. ')}. " if visual else ""


def _beat_with_style(description: str, style_phrase: str) -> str:
    """A beat's description with the art style named at its end (see ProjectLook.beat_style_phrase).
    Nothing is added when no style is set or the beat already says it."""

    if not style_phrase or style_phrase.lower() in description.lower():
        return description

    return f"{description.rstrip(' .;,')}, {style_phrase}"


def _plain(text: str) -> str:
    """A prompt field without its trailing full stops, so the label that follows it does not double them."""

    return text.rstrip(". ")


def _prompt_body(
    common: _ResolvedSceneFields,
    action_line: str,
    *,
    show_visual: bool,
    beat_detail: bool = False,
) -> str:
    """The part of a prompt from the identities to the lens.

    A scene with its own written paragraph (`common.detail`) already says its place, light, composition
    and what the operator wanted shown - the paragraph is built from exactly those fields. Repeating them
    as separate Environment / Lighting / On screen / Composition sections told the generator the same thing
    three or four times (live, 2026-10-18: the gavel, the flame and the gold chain each four times, the cold
    slate light four times), which over-weights it and wastes the prompt's length. So such a scene keeps
    the identities, the timed action, the paragraph and the lens; a scene without a paragraph keeps the
    full set of sections exactly as before."""

    identities = _plain(", ".join(common.identities) or "no recurring identity present")
    dialogue = f"{common.dialogue} " if common.dialogue else ""

    if beat_detail:
        # The description is split across the prompt: what is true of the whole clip first, each beat's own
        # text inside that beat of the progression, then the closing light and sound once.
        closing = (
            f"Look and sound: {_plain(common.detail_closing)}. "
            if common.detail_closing
            else ""
        )

        return (
            f"Identity: {identities}. {dialogue}Scene: {_plain(common.detail_setting)}. "
            f"{_plain(action_line)}. {closing}"
            f"Lens/camera: {common.lens}, {common.camera}. "
        )

    if common.detail:
        return (
            f"Identity: {identities}. {dialogue}{_plain(action_line)}. "
            f"{_detail_sentence(common.detail)}"
            f"Lens/camera: {common.lens}, {common.camera}. "
        )

    return (
        f"Identity: {identities}. "
        f"Environment: {_plain(common.environment)}. Lighting: {_plain(common.lighting)}. "
        f"{dialogue}"
        f"{_visual_sentence(common.visual) if show_visual else ''}"
        f"{action_line} Composition: {_plain(common.composition)}. "
        f"Lens/camera: {common.lens}, {common.camera}. "
    )


def _detail_sentence(detail: str) -> str:
    """The scene's own written paragraph as a prompt sentence, or "" when there is none."""

    return f"Scene detail: {_plain(detail)}. " if detail else ""


def _identity_names_shown(
    bible: VisualContinuityBible, continuity: ClipContinuityEntry | None
) -> list[str]:
    """The identities a scene's prompt describes: the ones ON SCREEN in it. Live, 2026-10-10
    (Haunted wife): scene 1 is a close-up of a letter and its prompt began "Identity: A man
    who wrote a letter to his dead wife", because every identity attached to the scene was
    listed although the bible knew the man does not appear - which invites a generator to put
    a man in a papyrus shot. A bible made before the on-screen list existed has it nowhere
    (an empty list then means "never written", not "nobody"), so it keeps the old rule.
    """

    if continuity is None:
        return []

    if any(entry.on_screen_entity_names for entry in bible.clip_entries):
        return list(continuity.on_screen_entity_names)

    return list(continuity.entity_names)


# A bracketed note about HOW a place would be shown is production talk, not part of the
# place - "Egypt (depicted through stock imagery or artifact close-up)" - and a generator
# reads "artifact close-up" as a museum.
_PRODUCTION_NOTE = re.compile(
    r"\s*\([^()]*(?<![a-z])(?:stock|imagery|footage|depicted|b-roll|artifact)(?![a-z])[^()]*\)",
    re.IGNORECASE,
)


def _without_production_notes(environment: str) -> str:
    return _PRODUCTION_NOTE.sub("", environment).strip()


def _concrete_environment(
    environment: str, places: list[CanonicalEntityIdentity]
) -> str:
    """The environment wording a clip generated on its own can use: a leading "Same" is
    dropped ("Same rural village" -> "Rural village"), and an environment left unspecified,
    or one that still refers to another scene ("..., as in the previous scene"), takes the
    name of the place on screen (whose full description is in the same prompt). With no
    place on screen it is left as written for the completeness check to flag.
    """

    cleaned = _without_production_notes(without_leading_relative_wording(environment))

    if is_unspecified(cleaned) or relative_words_in(cleaned):
        return places[0].name if places else (cleaned or environment)

    return cleaned


def _concrete_lighting(lighting: str, project_look: ProjectLook | None) -> str:
    """Lighting left unspecified, or referring to another scene ("Same warm, focused
    lighting as previous scene" - meaningless to a clip generated on its own), takes the
    project's look, else says to stay consistent."""

    if not is_unspecified(lighting) and not relative_words_in(lighting):
        return lighting

    if project_look is not None and project_look.lighting:
        return project_look.lighting

    return "natural light, consistent with the surrounding scenes"


def _negative_constraints(graphic_text: str | None) -> list[str]:
    """The standard "do not" list - except for a graphic scene, whose own purpose
    is text on screen. Left as "no on-screen text" it contradicts the scene and
    the generator resolves the contradiction by inventing words; instead it is told
    the exact words allowed and nothing else."""

    constraints = list(_STANDARD_NEGATIVE_CONSTRAINTS)

    if graphic_text:
        constraints[0] = (
            f'any text on screen must be exactly: "{graphic_text}" - no other '
            "words, numbers, claims or logos"
        )

    return constraints


class CinematicPromptCompilationService:
    """
    Post-Script-Approval Production Plan, Phase 4: "Compile shot,
    continuity and semantic intent into the exact provider-facing
    cinematic instruction."

    Deliberately pure/deterministic - every input already exists as
    already-resolved structured data (ShotSpecification,
    ClipContinuityEntry, ProductionSemanticSegment); compiling a
    prompt from it is templated assembly, not a creative decision, so
    no LLM call is needed here. Scoring the *result* for quality is a
    separate, genuinely evaluative pass - see
    CinematicPromptQualityService - matching this engine's "writing
    and evaluation are separate passes" discipline throughout.
    """

    def compile(
        self,
        *,
        scenes: list[Scene],
        shot_plan: CinematicShotPlan,
        visual_continuity_bible: VisualContinuityBible,
        production_semantic_brief: ProductionSemanticBrief | None,
        script_lock_hash: str,
        duration_seconds_resolver: Callable[[float], float] | None = None,
        use_shot_by_shot_beats: bool = _USE_SHOT_BY_SHOT_BEATS,
        project_look: ProjectLook | None = None,
        scene_detail_plan: SceneDetailPlan | None = None,
        scene_visuals: dict[int, str] | None = None,
        style_line: str = "",
    ) -> CinematicPromptPackage:
        """
        duration_seconds_resolver, when given, overrides the shot
        plan's own raw duration with whatever a specific provider will
        actually honor (e.g. Google Flow's clamp to its own fixed
        4/6/8s set) - kept as an injected function rather than this
        service importing any provider-specific constant itself, so it
        stays provider-agnostic (matching ScenePlannerAgent's own
        "browser selectors must never become the application's
        business logic" discipline) while still guaranteeing the
        compiled "Duration: Ns" text matches what a caller who DOES
        know the target provider will actually request.
        """

        if not scenes:
            raise ValueError(
                "Cinematic prompt compilation requires at least one scene."
            )

        prompts = [
            self._compile_one(
                scene=scene,
                shot_plan=shot_plan,
                visual_continuity_bible=visual_continuity_bible,
                production_semantic_brief=production_semantic_brief,
                script_lock_hash=script_lock_hash,
                duration_seconds_resolver=duration_seconds_resolver,
                use_shot_by_shot_beats=use_shot_by_shot_beats,
                project_look=project_look,
                scene_detail_plan=scene_detail_plan,
                scene_visuals=scene_visuals,
                style_line=style_line,
                earlier_speakers=speakers_before(scenes, scene.scene_number),
            )
            for scene in sorted(scenes, key=lambda s: s.scene_number)
        ]

        return CinematicPromptPackage(
            script_lock_hash=script_lock_hash, prompts=prompts
        )

    @staticmethod
    def _resolve_common_fields(
        *,
        scene: Scene,
        shot_plan: CinematicShotPlan,
        visual_continuity_bible: VisualContinuityBible,
        production_semantic_brief: ProductionSemanticBrief | None,
        project_look: ProjectLook | None = None,
        scene_detail_plan: SceneDetailPlan | None = None,
        scene_visuals: dict[int, str] | None = None,
        earlier_speakers: set[str] | None = None,
        style_line: str = "",
    ) -> _ResolvedSceneFields:
        shot = shot_plan.shot_for_scene(scene.scene_number)
        continuity = visual_continuity_bible.entry_for_scene(scene.scene_number)

        segment = None
        if production_semantic_brief is not None:
            for candidate in production_semantic_brief.segments:
                if candidate.segment_number == scene.scene_number:
                    segment = candidate
                    break

        identity_names = _identity_names_shown(visual_continuity_bible, continuity)
        # A close-up or overhead shot shows a place only in part: its long description (windows,
        # ceilings, the back of the room) is cut to its first sentence, people stay in full.
        shows_little_of_place = shot is not None and (
            shot.shot_size in (ShotSize.CLOSE_UP, ShotSize.EXTREME_CLOSE_UP)
            or shot.shot_angle == ShotAngle.OVERHEAD
        )
        identities = [
            (
                short_place_description(_identity_text(identity))
                if shows_little_of_place
                and identity.entity_type == CanonicalEntityType.LOCATION
                else _identity_text(identity)
            )
            for identity in visual_continuity_bible.identities
            if identity.name in identity_names
        ]
        reference_asset_ids = [
            asset_id
            for identity in visual_continuity_bible.identities
            if identity.name in identity_names
            for asset_id in identity.reference_asset_ids
        ]

        environment = (
            continuity.outgoing_state.location
            if continuity is not None
            else "unspecified"
        )
        lighting = (
            continuity.outgoing_state.lighting
            if continuity is not None
            else "unspecified"
        )
        on_screen_places = [
            identity
            for identity in visual_continuity_bible.identities
            if identity.entity_type == CanonicalEntityType.LOCATION
            and continuity is not None
            and identity.name in continuity.on_screen_entity_names
        ]
        environment = _concrete_environment(environment, on_screen_places)
        lighting = _concrete_lighting(lighting, project_look)
        composition = shot.composition if shot is not None else "standard framing"
        lens = shot.lens if shot is not None else "35mm"
        camera = (
            f"{shot.shot_size.value.replace('_', ' ')} shot, "
            f"{shot.shot_angle.value.replace('_', ' ')}, {shot.movement.value} movement"
            if shot is not None
            else "medium shot, eye level, static"
        )
        reveal_note = (
            f" This shot must not reveal information beyond: "
            f"{segment.narrative_intent}."
            if segment is not None and segment.reveal_protected
            else ""
        )
        action = shot.action if shot is not None else scene.narration
        use_beats = True
        graphic_text: str | None = None

        wanted = (scene_visuals or {}).get(scene.scene_number, "")

        if scene.treat_as_live_footage:
            # A graphic scene the operator switched to live footage: shown as the
            # project's main setting, filmed, so it matches the scenes around it.
            # The plan's own wording for this scene describes the graphic, so it is
            # replaced rather than appended to.
            place = main_place(visual_continuity_bible)

            if place is not None:
                environment = place.name

                if place.canonical_description not in identities:
                    identities = [*identities, place.canonical_description]

                reference_asset_ids = [
                    *reference_asset_ids,
                    *[
                        asset_id
                        for asset_id in place.reference_asset_ids
                        if asset_id not in reference_asset_ids
                    ],
                ]

            lighting = (
                project_look.lighting
                if project_look is not None and project_look.lighting
                else "natural light, consistent with the surrounding scenes"
            )
            composition = "live-action documentary framing"
            action = f"Live-action footage that illustrates: {scene.narration}"
            use_beats = False
        elif renders_as_graphic(
            scene=scene, entry=continuity, shot=shot, filmed_by_operator=bool(wanted)
        ):
            graphic_text = exact_text_for(scene)

        # What the operator wants this scene to show replaces the planned action: it is their
        # own instruction, and a scene they described is filmed, never a graphic.
        if wanted:
            action = wanted
            # The shot plan's timed beats were written for the action it was planned with. Unless
            # it was planned WITH the operator's visuals, they describe something else and would
            # contradict the visual, so the visual alone drives the scene.
            use_beats = use_beats and bool(shot_plan.visual_revision)

        detail_record = (
            scene_detail_plan.current_for(
                scene.scene_number,
                scene_detail_source_hash(scene=scene, shot=shot, continuity=continuity),
            )
            if scene_detail_plan is not None and graphic_text is None
            else None
        )
        detail = detail_record.text if detail_record is not None else ""
        detail_setting = ""
        detail_beats: tuple[str, ...] = ()
        detail_closing = ""

        if (
            detail_record is not None
            and detail_record.is_structured
            and shot is not None
            and use_beats
            and len(detail_record.beats) == len(shot.temporal_action_beats)
        ):
            detail_setting = detail_record.setting
            detail_beats = tuple(detail_record.beats)
            detail_closing = detail_record.closing

        if project_look is not None:
            present = project_look.setting
            detail = without_unsupported_present_day(detail, present) if detail else ""
            detail_setting = (
                without_unsupported_present_day(detail_setting, present)
                if detail_setting
                else ""
            )
            detail_closing = (
                without_unsupported_present_day(detail_closing, present)
                if detail_closing
                else ""
            )
            detail_beats = tuple(
                without_unsupported_present_day(beat, present) for beat in detail_beats
            )

        return _ResolvedSceneFields(
            shot=shot,
            identities=identities,
            reference_asset_ids=reference_asset_ids,
            environment=environment,
            lighting=lighting,
            composition=composition,
            lens=lens,
            camera=camera,
            reveal_note=reveal_note,
            action=action,
            look=with_style_line(
                project_line=style_line,
                look=look_with_fixed_camera(
                    look_without_face_rules(
                        (
                            project_look.as_prompt_sentence(universal_only=bool(detail))
                            if project_look is not None
                            else ""
                        ),
                        person_on_screen=any(
                            identity.entity_type == CanonicalEntityType.PERSON
                            for identity in visual_continuity_bible.identities
                            if identity.name in identity_names
                        ),
                    ),
                    camera_is_static=shot is not None
                    and shot.movement == ShotMovement.STATIC,
                ),
            ),
            use_beats=use_beats,
            detail_setting=detail_setting,
            detail_beats=detail_beats,
            detail_closing=detail_closing,
            visual=wanted,
            graphic_text=graphic_text,
            dialogue=dialogue_prompt_text(
                scene.dialogue,
                earlier_speakers=earlier_speakers,
                environment=environment,
                voices=_voices_for(scene, visual_continuity_bible),
            ),
            detail=detail,
        )

    @staticmethod
    def _compile_one(
        *,
        scene: Scene,
        shot_plan: CinematicShotPlan,
        visual_continuity_bible: VisualContinuityBible,
        production_semantic_brief: ProductionSemanticBrief | None,
        script_lock_hash: str,
        duration_seconds_resolver: Callable[[float], float] | None = None,
        use_shot_by_shot_beats: bool = _USE_SHOT_BY_SHOT_BEATS,
        project_look: ProjectLook | None = None,
        scene_detail_plan: SceneDetailPlan | None = None,
        scene_visuals: dict[int, str] | None = None,
        earlier_speakers: set[str] | None = None,
        style_line: str = "",
    ) -> ResolvedCinematicPrompt:
        common = CinematicPromptCompilationService._resolve_common_fields(
            scene=scene,
            shot_plan=shot_plan,
            visual_continuity_bible=visual_continuity_bible,
            production_semantic_brief=production_semantic_brief,
            project_look=project_look,
            scene_detail_plan=scene_detail_plan,
            scene_visuals=scene_visuals,
            earlier_speakers=earlier_speakers,
            style_line=style_line,
        )

        raw_duration = (
            common.shot.duration_seconds
            if common.shot is not None
            else float(scene.estimated_duration_seconds)
        )
        duration = (
            duration_seconds_resolver(raw_duration)
            if duration_seconds_resolver is not None
            else raw_duration
        )

        action_progression_line = (
            CinematicPromptCompilationService._render_shot_progression(
                common.shot.temporal_action_beats,
                duration,
                raw_duration_seconds=raw_duration,
                style_phrase=project_look.beat_style_phrase if project_look else "",
                beat_texts=common.detail_beats,
            )
            if use_shot_by_shot_beats and common.use_beats and common.shot is not None
            else None
        )
        action_line = (
            action_progression_line
            if action_progression_line is not None
            else f"Action progression: {_plain(common.action)}."
        )

        prompt_text = (
            f"{common.look + ' ' if common.look else ''}"
            f"{_prompt_body(common, action_line, show_visual=action_progression_line is not None, beat_detail=action_progression_line is not None and bool(common.detail_beats))}"
            f"Duration: {duration:.0f} seconds."
            f"{common.reveal_note}"
            f"{_graphic_text_rule(common.graphic_text)}"
            f"{_avoid_rule(common.graphic_text)}"
        )

        return ResolvedCinematicPrompt(
            scene_number=scene.scene_number,
            script_lock_hash=script_lock_hash,
            prompt_text=prompt_text,
            negative_constraints=_negative_constraints(common.graphic_text),
            reference_asset_ids=common.reference_asset_ids,
        )

    def compile_sub_clip_prompts(
        self,
        *,
        scene: Scene,
        shot_plan: CinematicShotPlan,
        visual_continuity_bible: VisualContinuityBible,
        production_semantic_brief: ProductionSemanticBrief | None,
        script_lock_hash: str,
        sub_clip_durations: list[float],
        project_look: ProjectLook | None = None,
        scene_detail_plan: SceneDetailPlan | None = None,
        scene_visuals: dict[int, str] | None = None,
        earlier_speakers: set[str] | None = None,
        style_line: str = "",
    ) -> list[ResolvedCinematicPrompt]:
        """
        Phase 5 (multi-clip scene splitting): one ResolvedCinematicPrompt
        PER SUB-CLIP for a scene whose real narration exceeds one
        clip's max duration (see SceneClipSplitPlanningService) - each
        describing only its own real slice of the scene's shot-
        progression beats, correctly re-based to start at 0 for that
        sub-clip.

        Real-world finding, 2026-09-26: before this method existed,
        both the automated multi-clip submission path and the Prompts
        tab sent every sub-clip of a split scene the identical
        description of the ENTIRE scene (just the trailing duration
        number differed) - a later sub-clip was never actually told to
        show anything different from the first, since there was only
        ever one compiled prompt per scene, describing the whole
        thing. This is the fix: sub_clip_durations is the already-
        decided split plan (SceneClipSplitPlanningService.plan()) -
        this method only renders one prompt per window it's given, it
        does not decide durations itself.

        Continuity for sub-clip 2 onward is handled honestly, not
        fabricated: the real seam-continuity reference (the previous
        sub-clip's own last frame) only exists once that sub-clip has
        actually been generated and downloaded - this method has no
        way to know that file for a purely manual workflow, so it adds
        a plain-text instruction instead of inventing a reference this
        service was never given.
        """

        common = CinematicPromptCompilationService._resolve_common_fields(
            scene=scene,
            shot_plan=shot_plan,
            visual_continuity_bible=visual_continuity_bible,
            production_semantic_brief=production_semantic_brief,
            project_look=project_look,
            scene_detail_plan=scene_detail_plan,
            scene_visuals=scene_visuals,
            earlier_speakers=earlier_speakers,
            style_line=style_line,
        )

        prompts: list[ResolvedCinematicPrompt] = []
        window_start = 0.0
        total_sub_clips = len(sub_clip_durations)

        for index, sub_duration in enumerate(sub_clip_durations):
            window_end = window_start + sub_duration

            action_progression_line = (
                CinematicPromptCompilationService._render_shot_progression_window(
                    common.shot.temporal_action_beats,
                    window_start_seconds=window_start,
                    window_end_seconds=window_end,
                    style_phrase=(
                        project_look.beat_style_phrase if project_look else ""
                    ),
                    beat_texts=common.detail_beats,
                )
                if common.shot is not None and common.use_beats
                else None
            )
            action_line = (
                action_progression_line
                if action_progression_line is not None
                else f"Action progression: {_plain(common.action)}."
            )

            continuation_note = (
                " This clip continues directly from the previous one - "
                "for visual continuity, use the previous clip's own "
                "last frame as a reference image if your generator "
                "supports it."
                if index > 0
                else ""
            )

            prompt_text = (
                f"{common.look + ' ' if common.look else ''}"
                f"{_prompt_body(common, action_line, show_visual=action_progression_line is not None, beat_detail=action_progression_line is not None and bool(common.detail_beats))}"
                f"Duration: {sub_duration:.0f} seconds "
                f"(part {index + 1} of {total_sub_clips})."
                f"{common.reveal_note}{continuation_note}"
                f"{_graphic_text_rule(common.graphic_text)}"
                f"{_avoid_rule(common.graphic_text)}"
            )

            prompts.append(
                ResolvedCinematicPrompt(
                    scene_number=scene.scene_number,
                    clip_sequence_index=index,
                    script_lock_hash=script_lock_hash,
                    prompt_text=prompt_text,
                    negative_constraints=_negative_constraints(common.graphic_text),
                    reference_asset_ids=common.reference_asset_ids,
                )
            )

            window_start = window_end

        return prompts

    @staticmethod
    def _render_shot_progression(
        beats: list[TemporalActionBeat],
        duration_seconds: float,
        *,
        raw_duration_seconds: float,
        style_phrase: str = "",
        beat_texts: Sequence[str] | None = None,
    ) -> str | None:
        """
        Renders ShotPlanningService's own per-shot beats as
        "Shot progression: [0-2s] ...; [2-5s] ...", replacing the flat
        "Action progression: ..." line - reuses infrastructure that
        already exists and is already populated, rather than inventing
        a parallel mechanism.

        Returns None (falls back to the flat action line) whenever
        beats can't be rendered at all - no beats (an older/legacy
        shot, or a shot the LLM produced no beats for), or either
        duration is non-positive.

        Real-world finding, 2026-09-26: beats whose start_offset_seconds
        fell at or past duration_seconds used to be filtered out
        entirely here, not shortened - silently dropping whatever real
        narrative content those beats alone carried whenever
        duration_seconds_resolver (above) clamped a scene down (e.g.
        Google Flow's verified duration cap). Confirmed live: a 13s
        shot planned across six beats (one per icon in an infographic
        sequence) compiled down to a prompt describing only the first
        four once clamped to Flow's 8s cap - the last two icons were
        never mentioned anywhere in the compiled text a person would
        copy for manual generation, nor in what the real Flow
        submission itself sends.

        Fixed by rescaling every beat's timing proportionally to
        duration_seconds instead of dropping the tail - every beat's
        real content always survives compilation, described as
        happening faster/more compressed than ShotPlanningService
        originally planned, never dropped outright. `raw_duration_seconds`
        is the shot's own un-clamped planned duration (what the beats'
        own offsets are timed against); when duration_seconds hasn't
        actually been clamped down from it (the common case), the
        scale factor is exactly 1.0 and every beat renders at its
        original timing, identical to before this fix.
        """

        if not beats:
            return None

        if raw_duration_seconds <= 0 or duration_seconds <= 0:
            return None

        # Only ever compress, never stretch beyond what was actually
        # planned - a duration_seconds_resolver that (unusually) grows
        # the duration instead of clamping it must not be read as
        # license to slow every beat down to fill the extra time.
        scale = min(duration_seconds / raw_duration_seconds, 1.0)

        usable = sorted(beats, key=lambda beat: beat.start_offset_seconds)

        # The scene detail's own text for each beat replaces the shot plan's short one - only when there
        # is exactly one per beat, so a mismatch can never put text on the wrong beat.
        texts = (
            list(beat_texts) if beat_texts and len(beat_texts) == len(usable) else None
        )
        rendered = [
            f"{_beat_window(beat.start_offset_seconds * scale, beat.end_offset_seconds * scale)} "
            f"{_beat_with_style(texts[index] if texts else beat.description, style_phrase)}"
            for index, beat in enumerate(usable)
        ]

        return f"Shot progression: {_plain('; '.join(rendered))}."

    @staticmethod
    def _render_shot_progression_window(
        beats: list[TemporalActionBeat],
        *,
        window_start_seconds: float,
        window_end_seconds: float,
        style_phrase: str = "",
        beat_texts: Sequence[str] | None = None,
    ) -> str | None:
        """
        Renders only the portion of `beats` that overlaps
        [window_start_seconds, window_end_seconds), re-based so the
        window's own start reads as 0 - the building block
        compile_sub_clip_prompts() uses so each sub-clip's prompt
        describes exactly its own slice of the scene's real content,
        never the whole scene again and never nothing at all.

        A beat that only partially overlaps the window is trimmed to
        the window's own edges, not dropped or rendered past it -
        the same "never contradict this clip's own real duration"
        discipline _render_shot_progression enforces for the whole-
        scene case.

        Returns None when no beat overlaps the window at all (a real
        gap in the shot plan for this stretch) or the window itself is
        empty/inverted - falls back to the flat action line, the same
        safe default _render_shot_progression uses.
        """

        if not beats or window_end_seconds <= window_start_seconds:
            return None

        ordered = sorted(beats, key=lambda beat: beat.start_offset_seconds)
        texts = (
            list(beat_texts) if beat_texts and len(beat_texts) == len(ordered) else None
        )
        overlapping = [
            (index, beat)
            for index, beat in enumerate(ordered)
            if beat.start_offset_seconds < window_end_seconds
            and beat.end_offset_seconds > window_start_seconds
        ]

        if not overlapping:
            return None

        rendered = [
            f"{_beat_window(max(beat.start_offset_seconds, window_start_seconds) - window_start_seconds, min(beat.end_offset_seconds, window_end_seconds) - window_start_seconds)} "
            f"{_beat_with_style(texts[index] if texts else beat.description, style_phrase)}"
            for index, beat in overlapping
        ]

        return f"Shot progression: {_plain('; '.join(rendered))}."
