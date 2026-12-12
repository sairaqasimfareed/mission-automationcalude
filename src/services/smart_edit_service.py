"""Smart editing (2026-12-12): a transition, a filter and an effect chosen for each scene.

With one style per genre, every cut and every picture looked the same. The AI reads all the scenes together
and picks per scene; code then enforces restraint (one base filter, show-off transitions rare and never twice
in a row, effects on a minority of scenes), so a video never turns into a sampler. The operator's own choice
on the Timeline tab always wins over a pick (see `apply_plan`).

Every transition keeps the genre's own length: voice, effects, music and subtitles are placed assuming one
length at every cut, so only the STYLE of a cut may vary.
"""

from __future__ import annotations

import hashlib
from collections import Counter

from src.models.editing_directives import (
    AnimationDirective,
    SceneEditingDirectives,
    VisualEffectDirective,
)
from src.models.scene import Scene
from src.models.smart_edit import SceneEditChoice, SmartEditPlan
from src.models.video_job import VideoJob
from src.services.llm.labeled_block_parser import extract_labeled_field
from src.services.llm.llm_service import LLMService
from src.shared.llm.models import LLMProvider
from src.shared.llm.request import LLMRequest

# Plain names the AI (and the Timeline tab) use -> registry preset ids.
TRANSITIONS: dict[str, str] = {
    name: f"transition.{name}"
    for name in (
        "cross_dissolve",
        "fade_black",
        "blur",
        "smooth_left",
        "smooth_right",
        "smooth_up",
        "smooth_down",
        "wipe_left",
        "wipe_right",
        "wipe_up",
        "wipe_down",
        "slide_left",
        "slide_right",
        "slide_up",
        "slide_down",
        "circle_open",
        "circle_close",
        "circle_crop",
        "zoom_in",
        "white_flash",
        "clock_wipe",
        "cover_left",
        "cover_right",
        "reveal_left",
        "reveal_right",
        "pixelize",
    )
}
# Quiet transitions: may follow each other. Everything else is for a turn in the story.
SOFT_TRANSITIONS = {
    "cross_dissolve",
    "blur",
    "smooth_left",
    "smooth_right",
    "fade_black",
}

FILTERS: dict[str, str] = {
    "none": "visual.none",
    "warm_film": "visual.lut_kodak_warm",
    "golden_hour": "visual.golden_hour_warm",
    "clean_neutral": "visual.clean_neutral",
    "bright_daylight": "visual.bright_daylight",
    "vibrant": "visual.lut_vibrant_punch",
    "high_contrast": "visual.high_contrast_punch",
    "teal_orange": "visual.lut_teal_orange",
    "bleach_bypass": "visual.lut_bleach_bypass",
    "moody": "visual.lut_moody_desaturated",
    "moody_lifted": "visual.lut_moody_lifted",
    "cool_blue": "visual.cool_blue_grade",
    "cold_night": "visual.cold_night",
    "horror_dark": "visual.horror_dark_grade",
    "soft_dreamy": "visual.soft_dreamy",
    "sepia": "visual.sepia_tone",
    "faded_photo": "visual.faded_photo",
    "vintage_film": "visual.vintage_film",
    "black_and_white": "visual.grayscale",
    "noir": "visual.noir",
}
EFFECTS: dict[str, str] = {
    "none": "visual.none",
    "vignette": "visual.vignette_soft",
    "film_grain": "visual.film_grain_light",
    "soft_glow": "visual.soft_glow",
    "film_flicker": "visual.film_flicker",
    "blur_into_focus": "visual.blur_in",
    "camera_shake": "animation.camera_shake",
    "zoom_pulse": "animation.gentle_zoom_pulse",
    "punch_in_zoom": "animation.punch_in",
}

# Which presets are a "filter" and which an "effect": applying one replaces the others of its kind.
_FILTER_IDS = set(FILTERS.values()) - {"visual.none"}
_EFFECT_IDS = set(EFFECTS.values()) - {"visual.none"}

_GENRE_GUIDE = {
    "genre.history": "calm; dissolves, fades to black and soft swipes; warm film, faded photograph for the past",
    "genre.documentary": "calm; dissolves and soft swipes; clean or warm looks",
    "genre.mystery": "quiet and tense; fades to black, blur, circle close; moody or cold looks",
    "genre.horror": "tense; fades to black, blur; dark and cold looks, shake and flicker at scares",
    "genre.survival": "tense and physical; dissolves and wipes; bleach bypass, shake at danger",
    "genre.comedy": "lively; swipes, zoom, cover and reveal; vibrant looks, punch-in on punchlines",
    "genre.reaction": "lively; swipes and zoom; vibrant looks, punch-in",
    "genre.travel": "bright and flowing; swipes, zoom, circle open; golden hour or bright daylight",
    "genre.top10": "punchy; wipes, swipes, zoom; high contrast",
    "genre.storytelling": "warm and gentle; dissolves and circle open; warm or soft looks",
}

MAX_EFFECT_SHARE = 0.35
BATCH_SIZE = 40

_DRY_RUN_RESPONSE = "NONE"


def scenes_hash(job: VideoJob) -> str:
    text = "|".join(
        f"{s.scene_number}:{' '.join(s.narration.split())}"
        for s in sorted(job.scenes, key=lambda item: item.scene_number)
    )

    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def is_current(job: VideoJob) -> bool:
    """True when the stored plan was made for these scenes and this genre."""

    plan = job.smart_edit_plan

    return (
        plan is not None
        and plan.scenes_hash == scenes_hash(job)
        and plan.genre_id == job.genre_id
    )


def active_plan(job: VideoJob) -> SmartEditPlan | None:
    """The plan a render should apply: none while Smart editing is off or the picks are out of date."""

    return (
        job.smart_edit_plan if job.smart_editing_enabled and is_current(job) else None
    )


class SmartEditService:
    def __init__(
        self,
        *,
        llm_service: LLMService,
        estimated_cost_usd: float = 0.03,
        profile_ids: list[str] | None = None,
    ) -> None:
        self.llm_service = llm_service
        self.estimated_cost_usd = estimated_cost_usd
        self.profile_ids = profile_ids

    def suggest(self, job: VideoJob) -> SmartEditPlan:
        """Ask for picks for every scene and apply the restraint rules. Nothing is stored on the job here."""

        scenes = sorted(job.scenes, key=lambda item: item.scene_number)

        if not scenes:
            raise ValueError("Smart editing needs planned scenes.")

        found: dict[int, SceneEditChoice] = {}

        for start in range(0, len(scenes), BATCH_SIZE):
            batch = scenes[start : start + BATCH_SIZE]
            found.update(self._parse(self._ask(job, batch), batch))

        if not found:
            raise RuntimeError("Smart editing got no usable picks back.")

        ordered = [
            found.get(s.scene_number, SceneEditChoice(scene_number=s.scene_number))
            for s in scenes
        ]

        return SmartEditPlan(
            choices=restrain(ordered),
            scenes_hash=scenes_hash(job),
            genre_id=job.genre_id,
        )

    def refresh(self, job: VideoJob) -> bool:
        """Make and store picks when Smart editing is on and there are none for these scenes. True if made."""

        if not job.smart_editing_enabled or not job.scenes or is_current(job):
            return False

        job.smart_edit_plan = self.suggest(job)

        return True

    # -------------------------------------------------------------------------------- the AI

    def _ask(self, job: VideoJob, batch: list[Scene]) -> str:
        request = LLMRequest(
            provider=LLMProvider.OPENAI,
            model="provider-default-model",
            prompt=self._build_prompt(job, batch),
            system_prompt=(
                "You are a film editor choosing how each scene of a narrated video is cut and graded. You are "
                "restrained: most cuts are quiet, one look holds the video together, and you change something "
                "only when the story gives a reason."
            ),
            prompt_version="smart_edit_prompt_v1.0.0",
            dry_run_response=_DRY_RUN_RESPONSE,
            metadata={"agent": "SmartEditService", "workflow": "smart_editing"},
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

            raise RuntimeError(f"Smart editing failed: {error}")

        return result.result.content or ""

    @staticmethod
    def _build_prompt(job: VideoJob, batch: list[Scene]) -> str:
        lines = []

        for scene in batch:
            tension = (
                f" (tension {scene.tension_level}/100)"
                if scene.tension_level is not None
                else ""
            )
            shown = " ".join((scene.visual_prompt or "").split())[:160]
            lines.append(
                f"SCENE {scene.scene_number}{tension}: {' '.join(scene.narration.split())}"
                + (f"\n  picture: {shown}" if shown else "")
            )

        guide = _GENRE_GUIDE.get(job.genre_id, "restrained and clear")

        return (
            "Choose the edit for each scene below.\n\n"
            f"Genre: {job.genre_id} - {guide}.\n\n"
            "For each scene give:\n"
            "- TRANSITION: how it changes INTO THE NEXT scene. One of: "
            f"{', '.join(TRANSITIONS)}\n"
            "- FILTER: the colour look. One of: "
            f"{', '.join(FILTERS)}\n"
            "- EFFECT: one extra, or none. One of: "
            f"{', '.join(EFFECTS)}\n"
            "- WHY: a few words.\n\n"
            "Rules:\n"
            "- Pick ONE base filter that suits the whole video and use it on most scenes. Use another only "
            "for a reason (a flashback or old record, a jump to the present day, night).\n"
            "- Most transitions are quiet (cross_dissolve, blur, smooth_left, smooth_right, fade_black). Keep "
            "zoom, flash, circle, wipe, cover and reveal for real turns, never two in a row.\n"
            "- Most scenes get effect none.\n\n"
            "Answer with one block per scene, nothing else:\n"
            "SCENE: <number>\nTRANSITION: <name>\nFILTER: <name>\nEFFECT: <name>\nWHY: <words>\n\n"
            "Scenes:\n" + "\n".join(lines) + "\n"
        )

    @staticmethod
    def _parse(content: str, batch: list[Scene]) -> dict[int, SceneEditChoice]:
        wanted = {s.scene_number for s in batch}
        found: dict[int, SceneEditChoice] = {}
        blocks: list[str] = []

        for line in content.splitlines():
            if line.strip().upper().startswith("SCENE:"):
                blocks.append(line.strip())
            elif blocks:
                blocks[-1] += "\n" + line.strip()

        for block in blocks:
            digits = "".join(
                c for c in (extract_labeled_field(block, "SCENE") or "") if c.isdigit()
            )

            if not digits or int(digits) not in wanted:
                continue

            found[int(digits)] = SceneEditChoice(
                scene_number=int(digits),
                transition=_pick(block, "TRANSITION", TRANSITIONS),
                filter=_pick(block, "FILTER", FILTERS),
                effect=_pick(block, "EFFECT", EFFECTS),
                reason=(extract_labeled_field(block, "WHY") or "").strip()[:200],
            )

        return found


def _pick(block: str, label: str, allowed: dict[str, str]) -> str | None:
    """The block's `label` value when it is one of the allowed names."""

    value = (extract_labeled_field(block, label) or "").strip().lower()
    value = value.strip("[]<>.`*").replace(" ", "_").replace("-", "_")

    return value if value in allowed else None


def restrain(choices: list[SceneEditChoice]) -> list[SceneEditChoice]:
    """Enforce what the AI was asked for: one base filter, no two show-off cuts together, few effects."""

    used = Counter(c.filter for c in choices if c.filter)
    base = used.most_common(1)[0][0] if used else None
    allowed_effects = max(1, int(len(choices) * MAX_EFFECT_SHARE))
    result: list[SceneEditChoice] = []
    effects = 0
    previous_special = False
    previous_effect: str | None = None

    for choice in choices:
        update: dict[str, str | None] = {}

        if choice.filter is None and base is not None:
            update["filter"] = base

        transition = choice.transition
        special = transition is not None and transition not in SOFT_TRANSITIONS

        if special and previous_special:
            transition, special = "cross_dissolve", False
            update["transition"] = transition

        previous_special = special
        effect = choice.effect

        if effect and effect != "none":
            if effects >= allowed_effects or effect == previous_effect:
                effect = "none"
                update["effect"] = effect
            else:
                effects += 1

        previous_effect = effect
        result.append(choice.model_copy(update=update) if update else choice)

    return result


# ------------------------------------------------------------------------------------ applying


def _set_filter(directives: SceneEditingDirectives, preset_id: str) -> None:
    directives.visual_effects = [
        d for d in directives.visual_effects if d.preset_id not in _FILTER_IDS
    ]

    if preset_id != "visual.none":
        directives.visual_effects.append(VisualEffectDirective(preset_id=preset_id))


def _set_effect(
    directives: SceneEditingDirectives, preset_id: str, duration: float
) -> None:
    # The genre's own grain and vignette are part of its base look: only movement is swapped out, so a picked
    # effect is added beside them (never twice).
    directives.animations = [
        d for d in directives.animations if d.preset_id not in _EFFECT_IDS
    ]

    if preset_id.startswith("animation."):
        directives.animations.append(
            AnimationDirective(
                preset_id=preset_id,
                start_offset_seconds=0.0,
                duration_seconds=duration if duration > 0 else None,
            )
        )
    elif preset_id != "visual.none" and all(
        d.preset_id != preset_id for d in directives.visual_effects
    ):
        directives.visual_effects.append(VisualEffectDirective(preset_id=preset_id))


def operator_slot(override: SceneEditingDirectives | None, slot: str) -> str | None:
    """The preset the operator chose for "filter" or "effect" on this scene, or None."""

    if override is None:
        return None

    for effect in override.visual_effects:
        if effect.metadata.get("slot") == slot:
            return effect.preset_id

    for animation in override.animations:
        if animation.metadata.get("slot") == slot:
            return animation.preset_id

    return None


def apply_picks(
    *,
    scenes: list[Scene],
    directives: list[SceneEditingDirectives],
    plan: SmartEditPlan | None,
    overrides: dict[int, SceneEditingDirectives],
    transition_seconds: float,
) -> None:
    """Lay the plan, then the operator's own filter/effect choices, over the genre directives (in place).

    Afterwards every transition that overlaps has the genre's one length, whatever chose it.
    """

    by_number = {s.scene_number: s for s in scenes}

    for index, scene_directives in enumerate(directives):
        number = scene_directives.scene_number
        choice = plan.choice_for(number) if plan is not None else None
        override = overrides.get(number)
        duration = float(by_number[number].estimated_duration_seconds)
        following = directives[index + 1] if index + 1 < len(directives) else None

        if (
            choice is not None
            and choice.transition
            and following is not None
            and transition_seconds > 0
        ):
            preset_id = TRANSITIONS[choice.transition]
            operator_out = (
                override is not None
                and override.transition_out.preset_id != "transition.cut"
            )
            next_override = overrides.get(following.scene_number)
            operator_in = (
                next_override is not None
                and next_override.transition_in.preset_id != "transition.cut"
            )

            if not operator_out and not operator_in:
                for side in (scene_directives.transition_out, following.transition_in):
                    side.duration_seconds = transition_seconds
                    side.preset_id = preset_id

        # The operator's cut choice goes on BOTH sides: at a boundary where the two differ the render takes
        # the incoming scene's, so a one-sided choice used to be ignored.
        if following is not None and transition_seconds > 0:
            next_override = overrides.get(following.scene_number)
            chosen = None

            if (
                next_override is not None
                and next_override.transition_in.preset_id != "transition.cut"
            ):
                chosen = next_override.transition_in.preset_id

            if (
                override is not None
                and override.transition_out.preset_id != "transition.cut"
            ):
                chosen = override.transition_out.preset_id

            if chosen is not None:
                for side in (scene_directives.transition_out, following.transition_in):
                    side.duration_seconds = transition_seconds
                    side.preset_id = chosen

        planned_filter = (
            FILTERS[choice.filter] if choice is not None and choice.filter else None
        )
        planned_effect = (
            EFFECTS[choice.effect] if choice is not None and choice.effect else None
        )
        chosen_filter = operator_slot(override, "filter") or planned_filter
        chosen_effect = operator_slot(override, "effect") or planned_effect

        if chosen_filter is not None:
            _set_filter(scene_directives, chosen_filter)

        if chosen_effect is not None:
            _set_effect(scene_directives, chosen_effect, duration)

    _one_length(directives, transition_seconds)


def _one_length(
    directives: list[SceneEditingDirectives], transition_seconds: float
) -> None:
    for scene_directives in directives:
        for side in (scene_directives.transition_in, scene_directives.transition_out):
            if side.preset_id == "transition.cut":
                continue

            if transition_seconds > 0:
                side.duration_seconds = transition_seconds
            else:  # a genre that only hard-cuts: the timing code allows for no overlap at all
                side.preset_id = "transition.cut"
                side.duration_seconds = 0.0
