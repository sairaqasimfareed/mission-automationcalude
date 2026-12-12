from __future__ import annotations

from copy import deepcopy
from typing import Any, ClassVar

from src.models.editing_directives import (
    AnimationDirective,
    CameraDirective,
    DirectiveIntensity,
    DirectiveTimingMode,
    EditingDirectiveStatus,
    MusicDirective,
    SceneEditingDirectives,
    SoundEffectDirective,
    SubtitleDirective,
    TransitionDirective,
    VisualEffectDirective,
)
from src.models.genre_profile import (
    GenreEditingProfile,
    GenreProfile,
)
from src.models.scene import Scene
from src.models.smart_edit import SmartEditPlan
from src.services.genre_profile_registry_service import (
    GenreProfileRegistryService,
)
from src.services.smart_edit_service import apply_picks

_INTENSITY_ORDER = [
    DirectiveIntensity.VERY_LOW,
    DirectiveIntensity.LOW,
    DirectiveIntensity.MEDIUM,
    DirectiveIntensity.HIGH,
]

# Scene semantic intent -> directive selection bridge: a scene's
# narrative_function (set only by ScenePlannerAgent.
# plan_from_generated_script) shifts the genre's base effect
# intensity up or down a step, so a CLIMAX scene reads more intense
# and an AFTERSHOCK scene reads calmer than the genre's flat default,
# without a scene-by-scene preset rewrite.
_HIGH_TENSION_BEATS = frozenset({"climax", "major_revelation", "escalation"})
_LOW_TENSION_BEATS = frozenset({"setup", "aftershock"})


def transition_overlap_seconds(editing: GenreEditingProfile) -> float:
    """How much each scene overlaps the next in this genre: its one transition length, or nothing when the
    genre only hard-cuts. The timing of voice, effects, music and subtitles allows for exactly this.
    """

    if (
        editing.transition_in_preset_id == "transition.cut"
        and editing.transition_out_preset_id == "transition.cut"
    ):
        return 0.0

    return float(editing.default_transition_duration_seconds)


class GenreDirectiveGenerationService:
    """
    Generate machine-readable scene editing directives from
    universal genre profiles.

    Priority order:

    1. Scene-specific override
    2. Genre profile default
    3. System model default
    """

    def __init__(
        self,
        *,
        genre_registry: GenreProfileRegistryService,
    ) -> None:
        self.genre_registry = genre_registry

    def generate(
        self,
        *,
        scene: Scene,
        genre_id: str,
        overrides: SceneEditingDirectives | None = None,
    ) -> SceneEditingDirectives:
        """
        Generate editing directives for one scene.

        Unknown or unavailable genres use the registry's safe
        fallback profile.
        """

        resolution = self.genre_registry.resolve(
            genre_id,
            allow_fallback=True,
        )

        if (
            not resolution.is_resolved
            or resolution.profile is None
            or resolution.resolved_genre_id is None
        ):
            raise ValueError("Genre profile could not be resolved: " f"{genre_id}")

        profile = resolution.profile

        directives = self._build_from_profile(
            scene=scene,
            profile=profile,
        )

        if overrides is not None:
            directives = self.apply_overrides(
                base=directives,
                overrides=overrides,
            )

        if scene.silent:
            # Nothing is said in a visual-only scene, so there is nothing to caption - whatever a
            # project-wide subtitle override says.
            directives.subtitles.enabled = False

        directives.metadata.update(
            {
                "requested_genre_id": genre_id.strip().lower(),
                "resolved_genre_id": (resolution.resolved_genre_id),
                "genre_fallback_used": (resolution.used_fallback),
                "genre_profile_version": (profile.version),
                "genre_profile_schema_version": (profile.schema_version),
                "scene_title": scene.title,
                "scene_duration_seconds": (scene.estimated_duration_seconds),
            }
        )

        if (
            resolution.warning is not None
            and resolution.warning not in directives.warnings
        ):
            directives.warnings.append(resolution.warning)

        directives.status = EditingDirectiveStatus.DRAFT

        return directives

    def generate_many(
        self,
        *,
        scenes: list[Scene],
        genre_id: str,
        overrides_by_scene: (
            dict[
                int,
                SceneEditingDirectives,
            ]
            | None
        ) = None,
        edit_plan: SmartEditPlan | None = None,
    ) -> list[SceneEditingDirectives]:
        """
        Generate directives for multiple scenes.

        Scene numbers must be unique.
        """

        scene_numbers = [scene.scene_number for scene in scenes]

        if len(scene_numbers) != len(set(scene_numbers)):
            raise ValueError(
                "Duplicate scene numbers cannot be used "
                "for genre directive generation."
            )

        override_map = overrides_by_scene or {}

        unknown_override_scenes = set(override_map) - set(scene_numbers)

        if unknown_override_scenes:
            unknown_text = ", ".join(
                str(scene_number) for scene_number in sorted(unknown_override_scenes)
            )

            raise ValueError(
                "Editing overrides reference unknown " f"scene numbers: {unknown_text}"
            )

        directives = [
            self.generate(
                scene=scene,
                genre_id=genre_id,
                overrides=override_map.get(scene.scene_number),
            )
            for scene in sorted(
                scenes,
                key=lambda item: item.scene_number,
            )
        ]

        # Each rule leaves alone only the scenes where the operator chose THAT kind of thing: picking a
        # filter for a scene must not bring its dip to black back.
        self._vary_heavy_transitions(
            scenes=scenes,
            directives=directives,
            protected={
                number
                for number, override in override_map.items()
                if "transition.cut" != override.transition_in.preset_id
                or "transition.cut" != override.transition_out.preset_id
            },
        )
        camera_default = CameraDirective().preset_id
        self._vary_camera_moves(
            scenes=scenes,
            directives=directives,
            protected={
                number
                for number, override in override_map.items()
                if override.camera.preset_id != camera_default
            },
        )
        resolution = self.genre_registry.resolve(genre_id, allow_fallback=True)
        shake_from = (
            resolution.profile.editing.camera_shake_min_tension
            if resolution.profile is not None
            else None
        )

        if shake_from is not None:
            self._add_camera_shake(
                scenes=scenes,
                directives=directives,
                protected={
                    number
                    for number, override in override_map.items()
                    if override.animations
                },
                min_tension=shake_from,
            )

        apply_picks(
            scenes=scenes,
            directives=directives,
            plan=edit_plan,
            overrides=override_map,
            transition_seconds=(
                transition_overlap_seconds(resolution.profile.editing)
                if resolution.profile is not None
                else 0.0
            ),
        )

        return directives

    SHAKE_ID = "animation.camera_shake"
    SHAKE_MAX_SECONDS = 2.0
    SHAKE_MAX_SHARE = 0.34

    @classmethod
    def _add_camera_shake(
        cls,
        *,
        scenes: list[Scene],
        directives: list[SceneEditingDirectives],
        protected: set[int],
        min_tension: int,
    ) -> None:
        """A short shake at the start of a scene whose tension reaches `min_tension` (jump scares, reveals),
        never on two scenes in a row and on at most about a third of the scenes. Stronger when tension is
        higher. A scene with no tension value, or an operator override, never shakes."""

        limit = max(1, int(len(directives) * cls.SHAKE_MAX_SHARE))
        shaken = 0
        previous_shaken = False

        for scene, directive in zip(scenes, directives, strict=False):
            tension = scene.tension_level
            eligible = (
                tension is not None
                and tension >= min_tension
                and directive.scene_number not in protected
                and not previous_shaken
                and shaken < limit
            )

            if not eligible or tension is None:
                previous_shaken = False

                continue

            duration = min(
                cls.SHAKE_MAX_SECONDS, scene.estimated_duration_seconds * 0.5
            )

            if duration <= 0:
                previous_shaken = False

                continue

            if tension >= 90:
                intensity = DirectiveIntensity.HIGH
            elif tension >= 80:
                intensity = DirectiveIntensity.MEDIUM
            else:
                intensity = DirectiveIntensity.LOW

            directive.animations.append(
                AnimationDirective(
                    preset_id=cls.SHAKE_ID,
                    intensity=intensity,
                    start_offset_seconds=0.0,
                    duration_seconds=duration,
                )
            )
            shaken += 1
            previous_shaken = True

    # Every scene used the genre's one camera move (a whole video of slow zoom-ins). The move now rotates through
    # a small family that suits the genre; a tense scene pushes in, never the same move twice in a row. A genre
    # with no camera move (camera.none) stays still.
    CAMERA_FAMILIES: ClassVar[dict[str, tuple[str, ...]]] = {
        "camera.slow_zoom_in": (
            "camera.slow_zoom_in",
            "camera.pan_left",
            "camera.slow_zoom_out",
            "camera.pan_right",
        ),
        "camera.slow_zoom_out": (
            "camera.slow_zoom_out",
            "camera.pan_right",
            "camera.slow_zoom_in",
            "camera.pan_left",
        ),
        "camera.pan_left": (
            "camera.pan_left",
            "camera.slow_zoom_in",
            "camera.pan_right",
            "camera.slow_zoom_out",
        ),
        "camera.pan_right": (
            "camera.pan_right",
            "camera.slow_zoom_in",
            "camera.pan_left",
            "camera.slow_zoom_out",
        ),
        "camera.fast_zoom_in": (
            "camera.fast_zoom_in",
            "camera.pan_left",
            "camera.fast_zoom_in",
            "camera.pan_right",
        ),
    }
    CAMERA_PUSH_TENSION = 75

    @classmethod
    def _vary_camera_moves(
        cls,
        *,
        scenes: list[Scene],
        directives: list[SceneEditingDirectives],
        protected: set[int],
    ) -> None:
        if not directives:
            return

        family = cls.CAMERA_FAMILIES.get(directives[0].camera.preset_id)

        if family is None:
            return

        push = (
            "camera.fast_zoom_in"
            if family[0] == "camera.fast_zoom_in"
            else "camera.slow_zoom_in"
        )
        previous = ""

        for index, directive in enumerate(directives):
            if directive.scene_number in protected:
                previous = directive.camera.preset_id

                continue

            tension = scenes[index].tension_level
            choice = (
                push
                if tension is not None and tension >= cls.CAMERA_PUSH_TENSION
                else family[index % len(family)]
            )

            if choice == previous:
                choice = family[(index + 1) % len(family)]

            directive.camera.preset_id = choice
            previous = choice

    # A dip to black on every cut felt like a slideshow (a 53 s horror video had 12). Heavy dips are kept for
    # the beats that earn them; the other cuts dissolve.
    HEAVY_TRANSITION_ID = "transition.fade_black"
    SOFT_TRANSITION_ID = "transition.cross_dissolve"
    DIP_TENSION_THRESHOLD = 75
    MIN_SCENES_BETWEEN_DIPS = 4

    @classmethod
    def _vary_heavy_transitions(
        cls,
        *,
        scenes: list[Scene],
        directives: list[SceneEditingDirectives],
        protected: set[int],
    ) -> None:
        """For a genre whose cut is a dip to black: keep the dip on high-tension turns and the last cut (never
        closer than MIN_SCENES_BETWEEN_DIPS scenes apart), and dissolve the rest. The first scene still fades in
        and the last still fades out. Scenes with an operator override are not touched.
        """

        for index in range(len(directives) - 1):
            left, right = directives[index], directives[index + 1]

            if (
                left.transition_out.preset_id != cls.HEAVY_TRANSITION_ID
                or right.transition_in.preset_id != cls.HEAVY_TRANSITION_ID
                or left.scene_number in protected
                or right.scene_number in protected
            ):
                continue

            tension = scenes[index + 1].tension_level
            is_last_cut = index == len(directives) - 2
            since_dip = index - cls._last_dip_index(directives, index)
            turning = tension is not None and tension >= cls.DIP_TENSION_THRESHOLD
            fallback = tension is None and since_dip >= cls.MIN_SCENES_BETWEEN_DIPS

            if (turning or is_last_cut or fallback) and (
                since_dip >= cls.MIN_SCENES_BETWEEN_DIPS or is_last_cut
            ):
                continue

            # Only the look changes. The LENGTH stays the genre's own default: every later step (voice,
            # sound effects, music, subtitles) places things on a timeline that assumes that one length at
            # every cut, so a shorter dissolve here made the picture run later than the voice (4 s by the
            # last scene of a 25-scene mystery video, 2026-12-11).
            for directive in (left.transition_out, right.transition_in):
                directive.preset_id = cls.SOFT_TRANSITION_ID

    @classmethod
    def _last_dip_index(
        cls, directives: list[SceneEditingDirectives], before: int
    ) -> int:
        """Index of the latest earlier boundary that kept its dip (-MIN... when none yet)."""

        for index in range(before - 1, -1, -1):
            if directives[index].transition_out.preset_id == cls.HEAVY_TRANSITION_ID:
                return index

        return -cls.MIN_SCENES_BETWEEN_DIPS

    def apply_overrides(
        self,
        *,
        base: SceneEditingDirectives,
        overrides: SceneEditingDirectives,
    ) -> SceneEditingDirectives:
        """
        Merge scene-specific directives over genre defaults.

        Scalar directive groups are replaced by the override.
        Effect collections are merged by preset ID, with override
        values replacing matching genre defaults.
        """

        if base.scene_number != overrides.scene_number:
            raise ValueError(
                "Editing override scene number must match "
                "the generated genre directives."
            )

        merged = base.model_copy(deep=True)

        self._apply_camera_override(
            merged=merged,
            overrides=overrides,
        )

        self._apply_transition_overrides(
            merged=merged,
            overrides=overrides,
        )

        self._apply_music_override(
            merged=merged,
            overrides=overrides,
        )

        self._apply_subtitle_override(
            merged=merged,
            overrides=overrides,
        )

        merged.visual_effects = self._merge_directive_lists(
            base_items=merged.visual_effects,
            override_items=(overrides.visual_effects),
        )

        merged.animations = self._merge_directive_lists(
            base_items=merged.animations,
            override_items=(overrides.animations),
        )

        merged.sound_effects = self._merge_directive_lists(
            base_items=merged.sound_effects,
            override_items=(overrides.sound_effects),
        )

        if overrides.genre_preset_id != "genre.default":
            merged.genre_preset_id = overrides.genre_preset_id

        for warning in overrides.warnings:
            if warning not in merged.warnings:
                merged.warnings.append(warning)

        merged.metadata.update(deepcopy(overrides.metadata))

        merged.metadata["scene_overrides_applied"] = True

        merged.status = EditingDirectiveStatus.DRAFT

        return SceneEditingDirectives.model_validate(merged.model_dump())

    @staticmethod
    def _intensity_for_scene(
        *,
        base_intensity: DirectiveIntensity,
        scene: Scene,
    ) -> DirectiveIntensity:
        """
        Shift the genre's base effect intensity one step for scenes
        with a known high- or low-tension narrative_function (see
        module docstring). Scenes with no narrative_function (the
        legacy sentence-split planner never sets it) are unaffected.
        """

        if scene.narrative_function is None:
            return base_intensity

        position = _INTENSITY_ORDER.index(base_intensity)

        if scene.narrative_function in _HIGH_TENSION_BEATS:
            position = min(position + 1, len(_INTENSITY_ORDER) - 1)
        elif scene.narrative_function in _LOW_TENSION_BEATS:
            position = max(position - 1, 0)

        return _INTENSITY_ORDER[position]

    # REQ-1/2 (tension-adaptive film grain/vignette), 2026-09-22: a
    # scene with no real tension_level (the legacy sentence-split
    # planner never sets it) resolves at this neutral midpoint rather
    # than silently landing at either range extreme.
    _DEFAULT_TENSION_LEVEL = 50

    _GRAIN_PRESET_ID = "visual.film_grain_light"
    _VIGNETTE_PRESET_ID = "visual.vignette_soft"

    @classmethod
    def _numeric_intensity_for_preset(
        cls,
        *,
        preset_id: str,
        scene: Scene,
        editing: GenreEditingProfile,
    ) -> int | None:
        """
        Linearly scale a genre-tension-adaptive preset's real 0-100
        intensity from the scene's own tension_level, within the
        genre's own min/max range for that specific preset - see
        GenreEditingProfile's own film_grain_*/vignette_* field
        docstrings. None for any other preset, which keeps using the
        coarse `intensity` enum unchanged.
        """

        if preset_id == cls._GRAIN_PRESET_ID:
            minimum = editing.film_grain_minimum_intensity_percent
            maximum = editing.film_grain_maximum_intensity_percent
        elif preset_id == cls._VIGNETTE_PRESET_ID:
            minimum = editing.vignette_minimum_intensity_percent
            maximum = editing.vignette_maximum_intensity_percent
        else:
            return None

        tension_level = (
            scene.tension_level
            if scene.tension_level is not None
            else cls._DEFAULT_TENSION_LEVEL
        )

        tension_level = max(0, min(100, tension_level))

        return round(minimum + (maximum - minimum) * (tension_level / 100.0))

    @classmethod
    def _build_from_profile(
        cls,
        *,
        scene: Scene,
        profile: GenreProfile,
    ) -> SceneEditingDirectives:
        """Build directive objects from one genre profile."""

        duration_seconds = float(scene.estimated_duration_seconds)

        editing = profile.editing
        intensity = cls._intensity_for_scene(
            base_intensity=editing.effect_intensity,
            scene=scene,
        )

        transition_duration = editing.default_transition_duration_seconds

        camera_end = duration_seconds if duration_seconds > 0 else None

        visual_effects = [
            VisualEffectDirective(
                preset_id=preset_id,
                intensity=intensity,
                numeric_intensity_percent=(
                    cls._numeric_intensity_for_preset(
                        preset_id=preset_id,
                        scene=scene,
                        editing=editing,
                    )
                ),
                timing_mode=(DirectiveTimingMode.FULL_SCENE),
            )
            for preset_id in (editing.visual_preset_ids)
        ]

        # REQ-12 (top10 countdown rank cards), 2026-09-23: a scene
        # ranked by TopTenRankAssignmentService gets a persistent
        # corner badge for the duration of its own footage - additive,
        # every non-ranked scene's visual_effects list is unaffected.
        if scene.list_rank is not None:
            visual_effects = visual_effects + [
                VisualEffectDirective(
                    preset_id="visual.top10_rank_badge",
                    intensity=intensity,
                    rank_badge_text=str(scene.list_rank),
                    timing_mode=(DirectiveTimingMode.FULL_SCENE),
                )
            ]

        animations = [
            AnimationDirective(
                preset_id=preset_id,
                intensity=intensity,
                start_offset_seconds=0.0,
                duration_seconds=(duration_seconds if duration_seconds > 0 else None),
            )
            for preset_id in (editing.animation_preset_ids)
        ]

        sound_effects = GenreDirectiveGenerationService._build_sound_effects(
            preset_ids=(editing.sound_effect_preset_ids),
            scene_duration_seconds=(duration_seconds),
            volume_percent=70.0,
        )

        return SceneEditingDirectives(
            scene_number=scene.scene_number,
            genre_preset_id=profile.genre_id,
            camera=CameraDirective(
                preset_id=(editing.camera_preset_id),
                intensity=intensity,
                start_offset_seconds=0.0,
                end_offset_seconds=camera_end,
            ),
            transition_in=TransitionDirective(
                preset_id=(editing.transition_in_preset_id),
                duration_seconds=(
                    transition_duration
                    if (editing.transition_in_preset_id != "transition.cut")
                    else 0.0
                ),
                intensity=(editing.effect_intensity),
            ),
            transition_out=TransitionDirective(
                preset_id=(editing.transition_out_preset_id),
                duration_seconds=(
                    transition_duration
                    if (editing.transition_out_preset_id != "transition.cut")
                    else 0.0
                ),
                intensity=(editing.effect_intensity),
            ),
            visual_effects=visual_effects,
            animations=animations,
            music=MusicDirective(
                preset_id=(editing.music_preset_id),
                intensity=(editing.effect_intensity),
                volume_percent=(editing.default_music_volume_percent),
                duck_under_voice=True,
                enabled=(editing.music_preset_id != "music.none"),
            ),
            sound_effects=sound_effects,
            subtitles=SubtitleDirective(
                preset_id=(editing.subtitle_preset_id),
                animation_preset_id=(editing.subtitle_animation_preset_id),
                enabled=True,
                burn_into_video=True,
            ),
            status=EditingDirectiveStatus.DRAFT,
            metadata={
                "generated_from_genre_profile": True,
                "genre_profile_id": (profile.genre_id),
                "genre_profile_version": (profile.version),
                "maximum_active_effects": (editing.maximum_active_effects),
            },
        )

    @staticmethod
    def _build_sound_effects(
        *,
        preset_ids: list[str],
        scene_duration_seconds: float,
        volume_percent: float,
    ) -> list[SoundEffectDirective]:
        """
        Build evenly distributed default SFX cues.

        These are genre-level suggestions. A later scene-planning
        layer may replace their timing with semantic script cues.
        """

        if not preset_ids:
            return []

        cue_count = len(preset_ids)

        return [
            SoundEffectDirective(
                preset_id=preset_id,
                timing_mode=(DirectiveTimingMode.RELATIVE_PERCENT),
                relative_position_percent=((index + 1) / (cue_count + 1) * 100.0),
                start_offset_seconds=0.0,
                volume_percent=volume_percent,
                enabled=(scene_duration_seconds > 0),
                metadata={
                    "timing_source": ("genre_default_distribution"),
                },
            )
            for index, preset_id in enumerate(preset_ids)
        ]

    @staticmethod
    def _apply_camera_override(
        *,
        merged: SceneEditingDirectives,
        overrides: SceneEditingDirectives,
    ) -> None:
        """Replace camera when it differs from model defaults."""

        if (
            overrides.camera.preset_id != "camera.none"
            or overrides.camera.start_offset_seconds != 0.0
            or overrides.camera.end_offset_seconds is not None
            or overrides.camera.zoom_start is not None
            or overrides.camera.zoom_end is not None
        ):
            merged.camera = overrides.camera.model_copy(deep=True)

    @staticmethod
    def _apply_transition_overrides(
        *,
        merged: SceneEditingDirectives,
        overrides: SceneEditingDirectives,
    ) -> None:
        """Replace non-default transition directives."""

        if (
            overrides.transition_in.preset_id != "transition.cut"
            or overrides.transition_in.duration_seconds != 0.0
        ):
            merged.transition_in = overrides.transition_in.model_copy(deep=True)

        if (
            overrides.transition_out.preset_id != "transition.cut"
            or overrides.transition_out.duration_seconds != 0.0
        ):
            merged.transition_out = overrides.transition_out.model_copy(deep=True)

    @staticmethod
    def _apply_music_override(
        *,
        merged: SceneEditingDirectives,
        overrides: SceneEditingDirectives,
    ) -> None:
        """Replace music when override is non-default."""

        if (
            overrides.music.preset_id != "music.none"
            or overrides.music.enabled is False
            or overrides.music.volume_percent != 25.0
            or overrides.music.fade_in_seconds != 0.0
            or overrides.music.fade_out_seconds != 0.0
        ):
            merged.music = overrides.music.model_copy(deep=True)

    @staticmethod
    def _apply_subtitle_override(
        *,
        merged: SceneEditingDirectives,
        overrides: SceneEditingDirectives,
    ) -> None:
        """Replace subtitles when override is non-default."""

        if (
            overrides.subtitles.preset_id != "subtitle.default"
            or (overrides.subtitles.animation_preset_id is not None)
            or overrides.subtitles.enabled is False
            or overrides.subtitles.burn_into_video is False
            or (overrides.subtitles.maximum_words_per_line != 8)
        ):
            merged.subtitles = overrides.subtitles.model_copy(deep=True)

    @staticmethod
    def _merge_directive_lists(
        *,
        base_items: list[Any],
        override_items: list[Any],
    ) -> list[Any]:
        """
        Merge directive lists by preset ID.

        Override directives replace matching genre defaults and
        new override IDs are appended.
        """

        merged_by_id = {
            item.preset_id: item.model_copy(deep=True) for item in base_items
        }

        ordered_ids = [item.preset_id for item in base_items]

        for item in override_items:
            if item.preset_id not in ordered_ids:
                ordered_ids.append(item.preset_id)

            merged_by_id[item.preset_id] = item.model_copy(deep=True)

        return [merged_by_id[preset_id] for preset_id in ordered_ids]
