from __future__ import annotations

import re

from src.models.continuity_bible import ContinuityBible
from src.models.scene import Scene
from src.models.visual_continuity import (
    CanonicalEntityIdentity,
    CanonicalEntityType,
    ClipContinuityEntry,
    VisualContinuityBible,
    VisualState,
)
from src.services.llm.labeled_block_parser import extract_labeled_field, split_blocks
from src.services.llm.llm_service import LLMService
from src.shared.llm.models import LLMProvider
from src.shared.llm.request import LLMRequest

_PRONOUN = re.compile(r"\b(?:he|she|they|him|her|his|hers|them|their)\b")

# Words in an entity's name that say nothing about which one it is.
_GENERIC_NAME_WORDS = frozenset({"unnamed", "the", "and", "with", "from"})


def _name_words(name: str) -> list[str]:
    """The words of an entity's name that identify it: lower case, 4+ letters, a bracketed note
    ("Unnamed scholar (atlas drift)") left out. A plural also matches its singular."""

    plain = re.sub(r"\([^()]*\)", " ", name).lower()
    words = [
        word
        for word in re.findall(r"[a-z]+", plain)
        if len(word) >= 4 and word not in _GENERIC_NAME_WORDS
    ]

    return [word[:-1] if word.endswith("s") else word for word in words]


# A line that opens a scene's block ("SCENE: 4", "**SCENE:** 4", "### SCENE: 4").
_SCENE_BLOCK_START = re.compile(
    r"^(?=[ \t]*(?:[#>*_`\-][ \t]*)*SCENE[*_`]*[ \t]*:)", re.IGNORECASE | re.MULTILINE
)


def _scene_blocks(content: str) -> list[str]:
    """One text block per scene. The blocks are asked to be separated by a line of dashes, but a model
    that writes them back to back (a blank line, or nothing) left the whole answer as ONE block, and only
    the first scene was read: the other sixteen scenes of a 17-scene project got placeholder entries and
    no characters or places at all (live, 2026-10-28). Every "SCENE:" line starts a block.
    """

    return [
        part
        for block in split_blocks(content)
        for part in _SCENE_BLOCK_START.split(block)
        if part.strip()
    ]


_REQUIRED_LABELS = (
    "SCENE",
    "WARDROBE",
    "CONDITION",
    "LOCATION",
    "TIME_OF_DAY",
    "WEATHER",
    "LIGHTING",
    "PROPS",
    "VEHICLES",
    "SHOT_ACTION",
    "ENTITIES_PRESENT",
    "ON_SCREEN_ENTITIES",
)

_DRY_RUN_RESPONSE = "\n---\n".join(
    [
        (
            "SCENE: 1\n"
            "WARDROBE: Dry-run wardrobe.\n"
            "CONDITION: Dry-run condition.\n"
            "LOCATION: Dry-run location.\n"
            "TIME_OF_DAY: Dry-run time of day.\n"
            "WEATHER: Dry-run weather.\n"
            "LIGHTING: Dry-run lighting.\n"
            "PROPS: dry-run prop\n"
            "VEHICLES: none\n"
            "SHOT_ACTION: Dry-run shot action for development and "
            "testing purposes only.\n"
            "ENTITIES_PRESENT: Dry-run character\n"
            "ON_SCREEN_ENTITIES: Dry-run character"
        ),
    ]
)


class VisualContinuityService:
    """
    Post-Script-Approval Production Plan, Phase 2: "Create the
    authoritative visual state machine across every clip boundary."

    Canonical identities are not re-extracted from scratch - they're
    built directly from the pre-existing ContinuityBible's own
    characters/locations (already extracted once by
    ContinuityBibleExtractionService), so this service only asks the
    LLM for what that bible does not already provide: per-scene
    OUTGOING visual state. Each scene's incoming_state is then derived
    by this service itself as the previous scene's outgoing_state (a
    fresh VisualState() for the first scene, since nothing precedes
    it) - "enforce adjacent handoff equality for contiguous clips"
    holds by construction this way rather than needing the LLM to
    independently produce two matching numbers, and
    VisualContinuityValidationService still checks it mechanically
    rather than only trusting that design intent.
    """

    def __init__(
        self,
        *,
        llm_service: LLMService,
        profile_ids: list[str] | None = None,
        estimated_cost_usd: float = 0.0,
    ) -> None:
        if estimated_cost_usd < 0:
            raise ValueError("Estimated visual continuity cost cannot be negative.")

        self.llm_service = llm_service
        self.profile_ids = profile_ids
        self.estimated_cost_usd = estimated_cost_usd

    def build(
        self,
        *,
        scenes: list[Scene],
        continuity_bible: ContinuityBible,
        script_lock_hash: str,
        genre_direction: str = "",
        scene_visuals: dict[int, str] | None = None,
    ) -> VisualContinuityBible:
        if not scenes:
            raise ValueError("Visual continuity requires at least one scene.")

        identities = self._identities_from_continuity_bible(continuity_bible)

        request = LLMRequest(
            provider=LLMProvider.OPENAI,
            model="provider-default-model",
            prompt=self._build_prompt(
                scenes, continuity_bible, genre_direction, scene_visuals
            ),
            system_prompt=(
                "You are a script supervisor tracking on-screen visual "
                "continuity across a sequence of shots, the same role "
                "a film production's continuity supervisor plays. For "
                "each scene, describe the OUTGOING visual state at the "
                "end of that scene's action, in your own words, based "
                "only on what the narration and known entities support - "
                "do not invent detail the material does not support."
            ),
            prompt_version="visual_continuity_prompt_v1.2.0",
            dry_run_response=_DRY_RUN_RESPONSE,
            metadata={
                "agent": "VisualContinuityService",
                "workflow": "visual_continuity",
                "topic": continuity_bible.topic,
            },
        )

        service_result = self.llm_service.generate(
            request,
            estimated_cost_usd=self.estimated_cost_usd,
            profile_ids=self.profile_ids,
        )

        if not service_result.is_success:
            error_message = (
                service_result.result.error_message
                or "All configured LLM providers failed."
            )

            raise RuntimeError(f"Visual continuity build failed: {error_message}")

        content = (service_result.result.content or "").strip()

        if not content:
            raise RuntimeError(
                "Visual continuity build provider returned empty content."
            )

        outgoing_by_scene = self._parse_outgoing_states(content)

        clip_entries = self._without_unmentioned_entities(
            self._build_clip_entries(scenes, outgoing_by_scene),
            scenes,
            identities,
            scene_visuals or {},
        )

        return VisualContinuityBible(
            script_lock_hash=script_lock_hash,
            identities=identities,
            clip_entries=clip_entries,
        )

    @staticmethod
    def _identities_from_continuity_bible(
        continuity_bible: ContinuityBible,
    ) -> list[CanonicalEntityIdentity]:
        identities = [
            CanonicalEntityIdentity(
                entity_type=CanonicalEntityType.PERSON,
                name=entry.name,
                canonical_description=entry.description,
            )
            for entry in continuity_bible.characters
        ]
        identities.extend(
            CanonicalEntityIdentity(
                entity_type=CanonicalEntityType.LOCATION,
                name=entry.name,
                canonical_description=entry.description,
            )
            for entry in continuity_bible.locations
        )

        return identities

    @staticmethod
    def _build_prompt(
        scenes: list[Scene],
        continuity_bible: ContinuityBible,
        genre_direction: str = "",
        scene_visuals: dict[int, str] | None = None,
    ) -> str:
        known_entities = (
            ", ".join(
                entry.name
                for entry in (*continuity_bible.characters, *continuity_bible.locations)
            )
            or "none known"
        )

        scene_lines = "\n".join(
            f"SCENE {scene.scene_number}: {scene.narration_for_prompt}"
            + (
                f"\n  REQUIRED ON-SCREEN VISUAL (the operator's own instruction): "
                f"{(scene_visuals or {})[scene.scene_number]}"
                if scene.scene_number in (scene_visuals or {})
                else ""
            )
            for scene in sorted(scenes, key=lambda s: s.scene_number)
        )

        genre_note = (
            "Genre treatment - let the LIGHTING, TIME_OF_DAY, WEATHER and CONDITION "
            "you describe follow it, without adding any person, event or object the "
            f"narration does not contain: {genre_direction}\n\n"
            if genre_direction
            else ""
        )

        visual_note = (
            "A scene marked REQUIRED ON-SCREEN VISUAL shows exactly that: its SHOT_ACTION "
            "is that visual, and every person, creature or place it names counts as "
            "present and on screen (use the names above when they match).\n\n"
            if scene_visuals
            else ""
        )

        return (
            f"Topic: {continuity_bible.topic}\n"
            f"Known recurring people/locations: {known_entities}\n\n"
            f"Scenes in order:\n{scene_lines}\n\n"
            f"{genre_note}"
            f"{visual_note}"
            "Write every value out in full: never the words 'same', 'as before', "
            "'as previous scene' or 'similar' - each scene is generated on its own "
            "and cannot see another.\n\n"
            "For each scene, return one block separated by a line of "
            "three or more dashes, with exactly these labeled lines:\n"
            "SCENE: <the scene number>\n"
            "WARDROBE: <what any people present are wearing at the "
            "end of the scene's action>\n"
            "CONDITION: <physical/emotional condition at the end>\n"
            "LOCATION: <where the scene ends>\n"
            "TIME_OF_DAY: <time of day at the end>\n"
            "WEATHER: <weather at the end>\n"
            "LIGHTING: <lighting quality at the end>\n"
            "PROPS: <comma-separated visible props, or 'none'>\n"
            "VEHICLES: <comma-separated visible vehicles, or 'none'>\n"
            "SHOT_ACTION: <what physically happens on screen during "
            "this scene, in your own words>\n"
            "ENTITIES_PRESENT: <comma-separated names from the known "
            "people/locations list who/that appear in this scene, or "
            "'none'>\n"
            "ON_SCREEN_ENTITIES: <comma-separated names, a SUBSET of "
            "ENTITIES_PRESENT, who/that are actually VISIBLE in this "
            "scene's own shot - not merely mentioned, referenced, or "
            "narrating over other visuals. A first-person narrator "
            "whose voice-over plays under an unrelated graphic, data "
            "visualization, or other footage that never shows them is "
            "present but NOT on screen for that scene. A location is "
            "on screen only if the shot is actually set there, not "
            "merely referenced in narration. Use 'none' if nothing "
            "from ENTITIES_PRESENT is actually visible in the shot "
            "itself.>"
        )

    @staticmethod
    def _parse_outgoing_states(
        content: str,
    ) -> dict[int, tuple[VisualState, str, list[str], list[str]]]:
        outgoing_by_scene: dict[int, tuple[VisualState, str, list[str], list[str]]] = {}

        for block in _scene_blocks(content):
            fields = {
                label: extract_labeled_field(block, label) for label in _REQUIRED_LABELS
            }

            if fields["SCENE"] is None or fields["SHOT_ACTION"] is None:
                continue

            try:
                scene_number = int(fields["SCENE"].strip())
            except ValueError:
                continue

            if scene_number < 1:
                continue

            def _list_field(raw: str | None) -> list[str]:
                if raw is None:
                    return []

                cleaned = raw.strip()

                if not cleaned or cleaned.lower() == "none":
                    return []

                return [item.strip() for item in cleaned.split(",") if item.strip()]

            state = VisualState(
                wardrobe=fields["WARDROBE"] or "unspecified",
                condition=fields["CONDITION"] or "unspecified",
                location=fields["LOCATION"] or "unspecified",
                time_of_day=fields["TIME_OF_DAY"] or "unspecified",
                weather=fields["WEATHER"] or "unspecified",
                lighting=fields["LIGHTING"] or "unspecified",
                props=_list_field(fields["PROPS"]),
                vehicles=_list_field(fields["VEHICLES"]),
            )

            entity_names = _list_field(fields["ENTITIES_PRESENT"])
            # Defensive subset guarantee - never trust the LLM's own
            # ON_SCREEN_ENTITIES list to have actually honored the
            # "must be a subset of ENTITIES_PRESENT" instruction.
            on_screen_entity_names = [
                name
                for name in _list_field(fields["ON_SCREEN_ENTITIES"])
                if name in entity_names
            ]

            outgoing_by_scene[scene_number] = (
                state,
                fields["SHOT_ACTION"] or "",
                entity_names,
                on_screen_entity_names,
            )

        return outgoing_by_scene

    @staticmethod
    def _without_unmentioned_entities(
        entries: list[ClipContinuityEntry],
        scenes: list[Scene],
        identities: list[CanonicalEntityIdentity],
        scene_visuals: dict[int, str],
    ) -> list[ClipContinuityEntry]:
        """`entries` with every entity removed from a scene whose own narration (or the one just
        before or after it) never mentions it.

        Live, 2026-10-29 (Moving Desert): the model put "James" on screen in a scene about a
        desert label, "Mitchell" in a scene about Indigenous nations and "Rocky Mountains" in a
        question - each one-scene-early or late, so every prompt described the wrong subject. An
        entity is kept when a significant word of its name is in the scene's text or a neighbour's
        (the model is often one scene off), or, for a person, when the scene says he/she/they.
        """

        types = {identity.name: identity.entity_type for identity in identities}
        text = {
            scene.scene_number: (
                scene.narration + " " + scene_visuals.get(scene.scene_number, "")
            ).lower()
            for scene in scenes
        }

        def mentioned(name: str, number: int) -> bool:
            words = _name_words(name)
            nearby = " ".join(
                text.get(near, "") for near in (number - 1, number, number + 1)
            )

            if any(re.search(rf"\b{re.escape(word)}", nearby) for word in words):
                return True

            return (
                types.get(name) == CanonicalEntityType.PERSON
                and _PRONOUN.search(text.get(number, "")) is not None
            )

        return [
            entry.model_copy(
                update={
                    "entity_names": [
                        name
                        for name in entry.entity_names
                        if mentioned(name, entry.scene_number)
                    ],
                    "on_screen_entity_names": [
                        name
                        for name in entry.on_screen_entity_names
                        if mentioned(name, entry.scene_number)
                    ],
                }
            )
            for entry in entries
        ]

    @staticmethod
    def _build_clip_entries(
        scenes: list[Scene],
        outgoing_by_scene: dict[int, tuple[VisualState, str, list[str], list[str]]],
    ) -> list[ClipContinuityEntry]:
        entries: list[ClipContinuityEntry] = []
        previous_outgoing = VisualState()

        for scene in sorted(scenes, key=lambda s: s.scene_number):
            parsed = outgoing_by_scene.get(scene.scene_number)

            if parsed is None:
                # No parseable block for this scene - carry the
                # previous state forward unchanged rather than
                # fabricating a plausible-looking one, and record a
                # shot action derived from the scene's own narration
                # so the entry is still usable.
                outgoing_state = previous_outgoing
                shot_action = scene.camera_direction or scene.narration
                entity_names: list[str] = []
                on_screen_entity_names: list[str] = []
            else:
                outgoing_state, shot_action, entity_names, on_screen_entity_names = (
                    parsed
                )

            entries.append(
                ClipContinuityEntry(
                    scene_number=scene.scene_number,
                    incoming_state=previous_outgoing,
                    shot_action=shot_action or scene.narration,
                    outgoing_state=outgoing_state,
                    entity_names=entity_names,
                    on_screen_entity_names=on_screen_entity_names,
                )
            )

            previous_outgoing = outgoing_state

        return entries
