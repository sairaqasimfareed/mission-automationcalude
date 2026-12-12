from __future__ import annotations

from datetime import UTC, datetime

from pydantic import Field, field_validator, model_validator

from src.models.approval import ApprovalPolicyConfig
from src.models.artifact_lifecycle import ArtifactVersionRecord
from src.models.asset_index import AssetIndex
from src.models.asset_state import SceneAssetState
from src.models.audience_promise import AudiencePromise
from src.models.audio_inclusion_preferences import AudioInclusionPreferences
from src.models.audio_timeline import AudioTimeline
from src.models.audio_track import AudioTrackType
from src.models.base import MissionBaseModel
from src.models.cinematic_prompt import CinematicPromptPackage
from src.models.clip_attachment_verification import ClipAttachmentVerificationReport
from src.models.clip_length_fix import ClipLengthFix
from src.models.content_decision_record import ContentDecisionRecord
from src.models.continuity_bible import ContinuityBible, ContinuityValidationResult
from src.models.creative_direction import CreativeDirection
from src.models.delivery_cue import DeliveryCue
from src.models.editing_directives import SceneEditingDirectives
from src.models.editorial_critique import EditorialCritique
from src.models.editorial_profile import EditorialProfile
from src.models.enums import (
    JobStatus,
    Platform,
    ProductionMode,
    ScriptOrigin,
    WorkflowStage,
)
from src.models.final_preview import FinalPreview
from src.models.generated_script import GeneratedScript
from src.models.google_flow_generation import GoogleFlowGenerationAttempt
from src.models.hook import HookCandidate, HookEvaluation
from src.models.information_reveal_map import InformationRevealMap
from src.models.invalidation import StaleArtifact
from src.models.manual_audio_requirement import ManualAudioRequirement
from src.models.media_strategy import (
    SceneSourceType,
    VisualStrategy,
    VoiceStatus,
    VoiceStrategy,
)
from src.models.muse_generation import MuseGenerationAttempt
from src.models.music_mode import MusicMode
from src.models.originality import OriginalityResult
from src.models.packaging_hypothesis import PackagingHypothesis
from src.models.picture_brightness import PictureBrightness
from src.models.policy import PolicyComplianceReport
from src.models.production_ambiguity import ProductionAmbiguity
from src.models.production_semantic_brief import ProductionSemanticBrief
from src.models.project_look import ProjectLook
from src.models.project_pace import ProjectPace
from src.models.prompt_edit import PromptEdit
from src.models.provider_preferences import ProviderPreferences
from src.models.re_hook import ReHookPlan
from src.models.reference_mode import ReferenceMode
from src.models.render_result import RenderResult
from src.models.render_speed import RenderSpeed
from src.models.research import ResearchResult, ResearchStatus
from src.models.research_plan import ResearchPlan
from src.models.retention_audit import RetentionAuditReport
from src.models.scene import Scene
from src.models.scene_detail import SceneDetailPlan
from src.models.scene_visual import SceneVisualPlan
from src.models.script import Script, ScriptStatus
from src.models.script_intake import ScriptIntakeResult
from src.models.script_lock import ScriptLock
from src.models.script_quality_report import ScriptQualityReport
from src.models.script_show_cue import ScriptShowCue
from src.models.script_version import ScriptVersionHistory
from src.models.shot_planning import CinematicShotPlan
from src.models.smart_edit import SmartEditPlan
from src.models.sound_design_plan import SoundDesignPlan
from src.models.source_suggestion import SceneSourcePlan
from src.models.specification_enums import AspectRatio
from src.models.story_angle import StoryAngle, StoryAngleEvaluation
from src.models.story_blueprint import StoryBlueprint
from src.models.story_treatment import StoryTreatment
from src.models.suggestions import IdentitySuggestion, LookSuggestion
from src.models.thumbnail import ThumbnailTextPosition
from src.models.topic_candidate import TopicCandidate
from src.models.video_clip import VideoClip
from src.models.video_provider import VideoProvider
from src.models.video_timeline import VideoTimeline
from src.models.visual_continuity import VisualContinuityBible
from src.models.voice_polish import VoicePolishPlan
from src.models.voice_tuning import VoiceTuning
from src.models.writing_directives import WritingDirectiveSet


class VideoJob(MissionBaseModel):
    """Central workflow object for one Mission Automation video."""

    project_name: str
    channel_name: str
    niche: str
    topic: str

    platform: Platform = Platform.YOUTUBE
    language: str = "English"
    target_country: str = "United States"
    production_mode: ProductionMode = ProductionMode.PREMIUM

    # Real-world finding, 2026-09-14: nothing anywhere let a user
    # choose this - project_render_runtime_factory.py/
    # render_workflow_stage_factory.py/TimelinePipelineStage all
    # defaulted output_resolution to "1920x1080" at every layer, with
    # no caller ever overriding it, so every render silently upscaled
    # from whatever a scene's real source actually was (Google Flow's
    # own clips render at 720p). A plain WIDTHxHEIGHT string, matching
    # VideoTimeline.output_resolution's own convention exactly (that
    # field is the resolved OUTPUT of building the timeline; this one
    # is the upstream, user-facing choice that drives it) - the GUI
    # constrains the picker to a fixed preset list rather than free
    # text, so no format validator is needed here.
    output_resolution: str = "1920x1080"

    # The shape of the video, chosen when the project is created (16:9, or 9:16 for
    # TikTok / Reels / Shorts). Drives the prompts (Muse is told to make a true
    # vertical clip, Flow's aspect control is set), the shot planning's composition
    # advice, and the sizes the title card and export variants use. LANDSCAPE adds
    # nothing to a prompt - it is every provider's default.
    aspect_ratio: AspectRatio = AspectRatio.LANDSCAPE

    # Seconds the picture stays after each narrated line (see
    # src/services/scene_hold.py). None = the genre's own default; 0 = off.
    scene_hold_seconds: float | None = Field(default=None, ge=0.0, le=3.0)
    # How much room the video gives the viewer (see src/models/project_pace.py). NORMAL = no change.
    pace: ProjectPace = ProjectPace.NORMAL

    # This project's own ElevenLabs voice settings (speed, stability, similarity, style, model mode). Each one
    # left empty keeps the genre's own (see src/models/voice_tuning.py), so a project that sets nothing is unchanged.
    voice_tuning: VoiceTuning = Field(default_factory=VoiceTuning)

    # The source planner's advice per scene: which clips can use stock footage and which need an AI clip, with
    # short stock search phrases (see src/services/source_planning_service.py). Advice only; empty by default.
    source_plan: SceneSourcePlan = Field(default_factory=SceneSourcePlan)

    # What the operator chose for a stock or uploaded clip shorter than its scene: slow it down (at most 15%) or
    # hold its last frame (at most 2 s). Applied to a copy when the clips are prepared for render; never automatic.
    clip_length_fixes: dict[int, ClipLengthFix] = Field(default_factory=dict)
    # Emotion tags the operator wrote in the script ([stern] ...), taken out of the script text and kept here
    # (see src/services/delivery_cues.py). Only the voice step puts them back.
    delivery_cues: list[DeliveryCue] = Field(default_factory=list)

    # The spoken version of each scene's narration (same words plus emotion tags, dashes and ellipses), made by
    # VoicePolishService and reviewed by the operator. Used only when the voice request is built.
    voice_polish: VoicePolishPlan = Field(default_factory=VoicePolishPlan)
    # "Smart editing" (Project settings): pick a transition, filter and effect per scene before rendering.
    smart_editing_enabled: bool = True
    smart_edit_plan: SmartEditPlan | None = None

    # `[SHOW: ...]` visuals written into the imported script, taken out of its text at import (see
    # src/services/show_cues.py). When scenes are planned they are matched to scenes and become the
    # scene visuals.
    script_show_cues: list[ScriptShowCue] = Field(default_factory=list)

    # Character-Oriented Video mode: the project's script is `NAME: line` dialogue spoken on
    # camera by characters (lip-synced by the video provider) instead of narrator voiceover.
    # Project-level and genre-independent. Set when the project is created; it decides how the
    # imported script is read and how the scenes are planned and prompted.
    character_oriented: bool = False

    # Bring the clips toward one shared look when rendering (each clip's own
    # correction is measured by ClipColorMatchingService and kept on the clip).
    color_matching_enabled: bool = False
    # Which clip files the corrections were measured from (see
    # ClipColorMatchingService.fingerprint). A regenerated clip changes it, so the
    # corrections are known to be out of date. None = never measured.
    color_matching_fingerprint: str | None = None

    # One continuous composed track, or one piece per mood (the default).
    music_mode: MusicMode = MusicMode.PIECES

    # Distinct from production_mode above (render quality/cost
    # tradeoff) - this controls how much human review each content
    # decision point requires. Defaults to the conservative
    # "Custom Approval" preset (see ApprovalPolicyConfig.
    # review_critical_stages) rather than a bare ApprovalPolicyConfig()
    # construction, so the default is nameable the same way a user
    # picks it from the settings panel.
    approval_policy: ApprovalPolicyConfig = Field(
        default_factory=ApprovalPolicyConfig.review_critical_stages
    )

    # Content Studio Redesign, Phase 2: project-level Primary/Reviewer/
    # Fallback LLM roles and per-category provider preferences.
    # ProjectSpecification already carried a ProviderPreferences value
    # at creation time, but ProjectSpecificationJobMapper silently
    # discarded it - VideoJob never actually persisted it before this
    # field existed.
    provider_preferences: ProviderPreferences = Field(
        default_factory=ProviderPreferences
    )

    # How this project's script was (or will be) obtained - see
    # ScriptOrigin. Every project defaults to INTERNAL until the
    # "Import Approved Script" alternate path (Phase 15) exists.
    script_origin: ScriptOrigin = ScriptOrigin.INTERNAL

    genre_id: str = "genre.default"

    # Neither field previously existed on VideoJob - ProjectSpecification
    # captures a preferred duration at creation time but VideoJob never
    # persisted it, and there was no target-audience concept at all.
    # Every content-intelligence service downstream needs both.
    target_duration_seconds: int = Field(default=600, gt=0)
    target_audience: str = "general audience"

    status: JobStatus = JobStatus.PENDING
    current_stage: WorkflowStage = WorkflowStage.RESEARCH

    visual_strategy: VisualStrategy = VisualStrategy.HYBRID
    default_visual_source: SceneSourceType = SceneSourceType.MANUAL_UPLOAD
    maximum_visual_budget: float = 0.0

    voice_strategy: VoiceStrategy = VoiceStrategy.MANUAL_UPLOAD
    voice_status: VoiceStatus = VoiceStatus.PENDING
    voice_file: str | None = None
    voice_provider: str | None = None
    voice_script_version: int | None = None

    manual_audio_requirements: list[ManualAudioRequirement] = Field(
        default_factory=list
    )

    research: ResearchResult | None = None
    script: Script | None = None
    originality_review: OriginalityResult | None = None

    # Content Intelligence engine artifacts (sprints 2-7 + A1-A3). Kept
    # alongside the fields above rather than replacing them - the
    # older research/script pipeline stays available until the new
    # engine is proven end-to-end (see ContentIntelligencePipeline).
    editorial_profile_snapshot: EditorialProfile | None = None

    # Content Studio Redesign, Phase 5: Topic Intelligence Workspace.
    # `topic` above remains the free-text seed idea typed at project
    # creation; these fields hold the AI-scored candidates generated
    # from it and whichever one (AI-generated or user-authored via
    # TopicCandidate.custom()) was actually selected. Deliberately not
    # wired into ContentIntelligencePipeline.run_all() yet - selecting
    # a topic candidate does not change `topic` itself, so the
    # existing pipeline keeps working unchanged whether or not a
    # project has used this workspace (see content_studio_view.py's
    # Topic card for the honest-scoping note on why this stays a
    # standalone panel rather than a new pipeline stage for now).
    topic_candidates: list[TopicCandidate] = Field(default_factory=list)
    selected_topic_candidate: TopicCandidate | None = None

    audience_promise: AudiencePromise | None = None
    research_plan: ResearchPlan | None = None
    story_angles: list[StoryAngle] = Field(default_factory=list)
    story_angle_evaluations: list[StoryAngleEvaluation] = Field(default_factory=list)
    selected_story_angle: StoryAngle | None = None

    # Content Studio Redesign, Phase 6: Audience & Creative Strategy
    # Workspace. Separate from selected_story_angle above (which the
    # pipeline still auto-picks via story angle evaluation scoring) -
    # creative_direction is only set once a human explicitly confirms
    # (or overrides via Select/Combine/Write My Own) a narrative
    # thesis and constraints for that choice, and is versioned/
    # approved independently per the redesign's own requirement.
    creative_direction: CreativeDirection | None = None
    reveal_map: InformationRevealMap | None = None
    story_blueprint: StoryBlueprint | None = None
    retention_audit: RetentionAuditReport | None = None
    hook_candidates: list[HookCandidate] = Field(default_factory=list)
    hook_evaluations: list[HookEvaluation] = Field(default_factory=list)
    selected_hook: HookEvaluation | None = None
    re_hook_plan: ReHookPlan | None = None

    # Content Studio Redesign, Phase 11: Script Workspace - Writing
    # Directives. project_writing_rules/user_writing_directives are
    # the raw, human-edited inputs (PROJECT/USER sources);
    # writing_directives is the resolved artifact
    # WritingDirectivesService.resolve() produces from them plus the
    # genre defaults and the fixed system directives - distinct from
    # Story Architecture per this phase's own goal.
    project_writing_rules: list[str] = Field(default_factory=list)
    user_writing_directives: list[str] = Field(default_factory=list)
    writing_directives: WritingDirectiveSet | None = None

    generated_script: GeneratedScript | None = None
    editorial_critique: EditorialCritique | None = None
    script_quality_report: ScriptQualityReport | None = None
    packaging_hypothesis: PackagingHypothesis | None = None
    script_version_history: ScriptVersionHistory | None = None
    # Content Studio Redesign, Phase 14: the hard Content Production /
    # Media Production boundary. None means the script is not locked.
    script_lock: ScriptLock | None = None
    # Content Studio Redesign, Phase 15: set only for a script that
    # entered via Script Intake (paste/upload) rather than Content
    # Production - None means no external script was ever imported.
    script_intake_result: ScriptIntakeResult | None = None
    # Content Studio Redesign, Phase 16: production-relevant questions
    # the script's own text does not settle - append-only, like every
    # other audit trail in this codebase.
    production_ambiguities: list[ProductionAmbiguity] = Field(default_factory=list)
    continuity_bible: ContinuityBible | None = None
    continuity_validation: ContinuityValidationResult | None = None
    # Post-Script-Approval Production Plan, Phase 1: time-bounded
    # production intent for the locked script - None until generated,
    # requires script_lock to exist first.
    production_semantic_brief: ProductionSemanticBrief | None = None
    # Post-Script-Approval Production Plan, Phase 2: the authoritative
    # per-clip visual state machine - None until generated, requires
    # scenes to exist first.
    visual_continuity_bible: VisualContinuityBible | None = None
    # Post-Script-Approval Production Plan, Phase 3: one shot
    # specification per planned clip - None until generated, requires
    # a visual continuity bible to exist first.
    cinematic_shot_plan: CinematicShotPlan | None = None
    # Post-Script-Approval Production Plan, Phase 4: one resolved,
    # provider-facing prompt per shot - None until compiled, requires
    # a cinematic shot plan to exist first. Quality scores are added
    # by a separate evaluation pass and may be absent even once the
    # package itself exists.
    cinematic_prompt_package: CinematicPromptPackage | None = None

    # Real-world finding, 2026-09-28: visual-continuity reference
    # frames this codebase extracts itself (see
    # SceneVideoGenerationService._extract_reference_for_new_identities/
    # _extract_seam_reference) used to be registered only in a
    # process-lifetime AssetIndex singleton (get_extracted_frame_
    # asset_storage_service() in desktop/services.py) - the real files
    # were persisted correctly, but the index recording which asset id
    # maps to which file was not, so every app restart silently lost
    # every reference recorded so far even though the files themselves
    # were still on disk. This field is the real fix: the index now
    # lives on VideoJob itself, so it round-trips through JsonJobStore
    # exactly like scene_asset_states/flow_generation_attempts already
    # do - one canonical persistence layer, no second store.
    extracted_frame_asset_index: AssetIndex = Field(default_factory=AssetIndex)

    content_decisions: list[ContentDecisionRecord] = Field(default_factory=list)
    stale_artifacts: list[StaleArtifact] = Field(default_factory=list)

    # Content Studio Redesign, Phase 1: the canonical artifact-lifecycle
    # ledger. Append-only, same convention as content_decisions/
    # stale_artifacts above - a version's status advances by replacing
    # its entry in this list (matching id, new status), never by
    # deleting anything. Deliberately not yet wired into any real
    # content-intelligence stage - see docs/CONTENT_STUDIO_REDESIGN_BASELINE.md;
    # this field exists so ArtifactLifecycleService/
    # ArtifactDependencyGraphService have somewhere real to persist to
    # once a workspace starts registering versions into it.
    artifact_versions: list[ArtifactVersionRecord] = Field(default_factory=list)

    scenes: list[Scene] = Field(default_factory=list)
    scene_asset_states: list[SceneAssetState] = Field(default_factory=list)
    video_clips: list[VideoClip] = Field(default_factory=list)
    scene_editing_overrides: dict[int, SceneEditingDirectives] = Field(
        default_factory=dict
    )

    audio_timeline: AudioTimeline | None = None
    video_timeline: VideoTimeline | None = None
    render_result: RenderResult | None = None

    # REQ-10(a): independent, per-project, genre-independent mux-time
    # audio inclusion toggles - see AudioInclusionPreferences' own
    # docstring. Real dataclass default (not None) so an existing job
    # loaded from storage before this field existed gets today's
    # real, implicit behavior (every generated track type included)
    # rather than an extra None-check at every call site.
    audio_inclusion_preferences: AudioInclusionPreferences = Field(
        default_factory=AudioInclusionPreferences
    )

    # REQ-00 Stage 1: a video-only render's own result, kept distinct
    # from render_result (which still means the real, final composite
    # render - Stage 2's audio mux and Stage 3's subtitle burn-in don't
    # exist yet, so render_result stays the only thing anything today
    # treats as "the finished video"). Populated only by
    # RenderPipelineStage.execute_video_only(), which nothing calls
    # yet - no real caller (REQ-0A's review gate, Stage 2's own mux
    # service) is built yet either.
    video_only_render_result: RenderResult | None = None

    # REQ-3 (cinematic letterboxing), 2026-09-22: real per-project
    # override switch on top of the genre's own
    # GenreEditingProfile.letterbox_enabled_by_default. None (the
    # default) means "inherit the genre's own default" - an existing
    # job loaded from storage before this field existed keeps behaving
    # exactly as its genre already specifies, no extra migration
    # needed. True/False is an explicit user choice that always wins
    # over the genre default, resolved once per render by whichever
    # caller builds the render workflow (RenderWorkflowStageFactory.
    # build(), same resolution-order pattern as transition_duration_
    # seconds' own genre-profile lookup).
    letterbox_enabled: bool | None = None

    # Subtitle on/off toggle, 2026-09-23: real per-project switch for
    # whether the final video burns subtitles in at all - defaults to
    # True, reproducing every render's real prior behavior (subtitles
    # were always unconditionally baked in before this field existed).
    # Reuses RenderGraphBuilderService/FilterGraphBuilderService's own
    # include_subtitles relaxation (REQ-00 Stage 1 built it; this is
    # the first caller to expose it as a real per-project choice on
    # the LIVE composite render() path rather than an all-or-nothing
    # Stage 1/Stage 2 split). Takes effect on the NEXT render, not
    # retroactively on an already-rendered video.
    subtitles_enabled: bool = True

    # Which external video generator produces this project's clips
    # (2026-10-03). The project-level default: a scene's own
    # preferred_profile_id (an explicit account choice) still wins for
    # that scene. Defaults to Google Flow, which is what "Auto" always
    # routed to before this field existed, so every existing job keeps
    # its exact behaviour. Drives how a scene is split into clips and
    # how its prompt is worded (Flow: 4/6/8s clips; Muse: 10s clip
    # trimmed to length) - see VideoProviderRules.
    video_provider: VideoProvider = VideoProvider.GOOGLE_FLOW

    # Caption style manual override, 2026-09-26: real per-project
    # switch on top of the genre's own GenreEditingProfile.
    # subtitle_preset_id - same "None inherits the genre default"
    # resolution-order pattern as letterbox_enabled above. None (the
    # default) means "use whatever the genre auto-selects," matching
    # every job's real behavior before this field existed. When set,
    # must be a real registered subtitle.* preset ID (see
    # EffectRegistryService.list_by_category(EffectCategory.SUBTITLE))
    # - applied to every scene uniformly via ProjectRenderRuntimeFactory.
    # build()'s own overrides_by_scene construction, since
    # GenreEditingProfile.subtitle_preset_id itself is one fixed value
    # per genre, never scene-varying.
    subtitle_style_override_preset_id: str | None = None

    # REQ-4 (opening title card), 2026-09-22: real per-project opt-in
    # - unlike letterboxing above, there is no genre default here, and
    # it defaults OFF. Genre doesn't decide whether to spend real,
    # billed generation cost (a dedicated title-card image AND a
    # dedicated music sting, every enabled render) - that's a per-
    # project decision only the user makes, matching the explicit,
    # opt-in shape of REQ-10(a)'s own "Generate voiceover/music/SFX"
    # buttons rather than REQ-1/2/3's genre-default-with-override
    # shape.
    title_card_enabled: bool = False

    # Manual override for the title card's own title text. None (the
    # default) means "resolve automatically" - the real resolution
    # order (SEOPackage.selected_title if one has been generated for
    # this job, else topic) lives in resolve_title_card_text()
    # (src/services/title_card_text_resolution_service.py), not here,
    # since SEOPackage is stored separately from VideoJob (via the job
    # store, not an embedded field) and this model has no business
    # reaching into that storage itself.
    title_card_text: str | None = None

    # Manual override for the title card's own text block position.
    # None (the default) means CENTER, the design default. Reuses
    # ThumbnailTextPosition (the same concept thumbnails already use)
    # rather than a new title-card-only position type.
    title_card_text_position: ThumbnailTextPosition | None = None

    # Manual override for the title card's own background image -
    # 2026-09-23, added alongside REQ-12's own manual-background-image
    # option for the same real gap. None (the default) means "generate
    # a dedicated AI image" (OpeningTitleCardService's own existing
    # behavior, unchanged) - a real local file path here is used
    # directly instead, skipping image generation entirely.
    title_card_image_path: str | None = None

    # An operator-supplied finished clip used as the title card INSTEAD
    # of a generated one (2026-10-02). When set it wins over
    # title_card_image_path and no card is generated at all; the
    # title text/position overrides do not apply to it.
    title_card_clip_path: str | None = None

    # Export-variant branding uploads, 2026-10-02. Both are optional and
    # independent; None (the default) keeps ExportVariantRenderService's
    # own existing generated output unchanged. They only ever affect
    # export variants made for a platform - never the main render.
    #
    # A real image used as the persistent watermark instead of the
    # generated text watermark.
    cta_watermark_image_path: str | None = None

    # A real short clip appended after the content instead of the
    # generated text end-card (no end-card is built when this is set).
    cta_end_clip_path: str | None = None

    # False = no watermark over the video at all (the end card or CTA clip is still added). A platform
    # variant always carried a watermark before; an operator who wants only the end CTA turns it off.
    cta_watermark_enabled: bool = True

    # A video edited outside the app (CapCut...) that took the render output's place for packaging: the
    # kept copy of it and its checksum (see src/services/edited_video_service.py). None = the app's own render.
    edited_video_path: str | None = None
    edited_video_checksum: str | None = None

    # REQ-12 (top10 countdown rank cards), 2026-09-23: set at project
    # creation time (New Project form, only shown for genre.top10) -
    # same "None means auto-generate, a real path means use this
    # instead" shape as title_card_image_path above. One background
    # image is shared across all 10 rank cards by design (guarantees
    # visual consistency across the whole countdown - see
    # voice_profile_differentiation memory's own real-world finding on
    # why 10 independently-generated Flow clips would risk visual
    # drift), so this is a single path, not a per-rank list.
    top10_countdown_background_image_path: str | None = None

    # REQ-12: whether each rank card includes a real "Number {N}."
    # voiceover line, independent of the main render's own voiceover/
    # music/SFX toggles (AudioInclusionPreferences) - those govern the
    # main render's audio; this is a distinct, smaller element (a
    # handful of short generated lines, not the narration track).
    # Defaults on when the countdown feature itself is active
    # (genre_id == "genre.top10" - there is no separate master enable
    # toggle; the format IS the countdown, unlike title_card_enabled's
    # genre-agnostic opt-in).
    top10_countdown_include_numbering_voiceover: bool = True

    # Scene planning: merge short neighbouring scenes into fewer, longer clips so fewer clips
    # have to be generated. Off = the planner behaves exactly as it always did. keep_beat_lines
    # leaves a one-line dramatic beat (a whole segment of four words or fewer) as its own scene.
    # Voice cast: the script names its speakers ("JUDGE: ...", "VOICE (Joan of Arc): ...") and each is read by
    # its own voice, as voice-over. voice_cast maps a speaker's name (lower case) to a voice profile id; a
    # speaker with no entry, and every unlabelled line, is read by the project's usual narrator voice.
    # How long a render may take (see src/models/render_speed.py). FINAL = the full look, as always.
    render_speed: RenderSpeed = RenderSpeed.FINAL
    # How bright the picture is (see src/models/picture_brightness.py). STANDARD = the genre's own look.
    picture_brightness: PictureBrightness = PictureBrightness.STANDARD

    # How reference pictures are obtained: automatically from generated clips (the default), or only the
    # pictures the operator uploads (see src/models/reference_mode.py).
    reference_mode: ReferenceMode = ReferenceMode.AUTO

    # The operator's own series style brief, pasted once (the look, locked sets, a recurring persona, colour
    # rules, how flashbacks differ). Every visual step is told it as binding; it is NOT part of the script and
    # is never spoken. See genre_visual_mood.visual_direction.
    style_brief: str = ""

    voice_cast_enabled: bool = False
    voice_cast: dict[str, str] = Field(default_factory=dict)

    merge_short_scenes: bool = False
    # Short scenes: the script is written in short sentences and the planner cuts scenes at about
    # 6 s of narration (more, shorter clips; merging is ignored). Off = planning as it always was.
    short_scenes: bool = False
    # This project's own style line (see src/services/style_line_store.py); empty = the default saved in
    # Settings. Added as the first words of every compiled prompt.
    style_line: str = ""
    keep_beat_lines: bool = True

    # Content-aware sound design (scene-specific SFX cues + a music
    # mood curve, generated from the actual script) - optional. None
    # means the render pipeline falls back to genre-level
    # SoundEffectDirective/MusicDirective behavior unchanged.
    sound_design_plan: SoundDesignPlan | None = None

    final_previews: list[FinalPreview] = Field(default_factory=list)

    # Google Flow External UI Automation, GF-1: the durable, restart-safe
    # attempt ledger. Append-only in spirit, same convention as
    # content_decisions/scene_asset_states above - an attempt advances by
    # replacing its entry in this list (matching id, new state_history),
    # never by deleting anything; a deliberate regeneration always adds a
    # brand-new entry rather than replacing an existing one.
    # GoogleFlowGenerationLedgerService is the only intended writer.
    flow_generation_attempts: list[GoogleFlowGenerationAttempt] = Field(
        default_factory=list
    )

    # Muse (muse.ai) External UI Automation - a second, parallel
    # EXTERNAL_UI_VIDEO provider ledger, deliberately its own list
    # rather than merged into flow_generation_attempts above (that
    # would type-confuse two providers' concrete attempt models into
    # one list). Same append-only convention;
    # MuseGenerationLedgerService is the only intended writer.
    muse_generation_attempts: list[MuseGenerationAttempt] = Field(default_factory=list)

    # The last "did every scene get the right clip?" check
    # (ClipAttachmentVerificationService). Derived from the clips and ledgers
    # above and recomputable at any time; kept here so a bulk generation left
    # unattended still has its verdict waiting after an app restart.
    # clip_signature on the report says which clips it covered.
    clip_verification_report: ClipAttachmentVerificationReport | None = None

    # The video-wide visual style (lighting, colour palette, camera feel),
    # repeated word for word in every scene's compiled prompt so the look
    # does not drift between separately generated clips. None = not set.
    project_look: ProjectLook | None = None

    # The scene-specific paragraph of each clip's prompt (where things stand in the frame,
    # the light, textures, camera movement, sound), written once per scene and kept so it
    # survives a restart. A detail written from a narration/shot/setting that has since
    # changed is stale and the compiler ignores it. None = not written yet.
    scene_detail_plan: SceneDetailPlan | None = None

    # Prompts the operator wrote by hand in the Prompts tab (one per scene and clip part); sent
    # instead of the automatic prompt, which is never overwritten.
    prompt_edits: list[PromptEdit] = Field(default_factory=list)

    # What the operator wants each scene to SHOW (pasted or typed), treated as an instruction by
    # the continuity bible, shot plan, scene text and compiled prompt. A visual written for
    # narration that has since changed is stale and ignored (see src/models/scene_visual.py).
    scene_visual_plan: SceneVisualPlan | None = None

    # Candidates the app proposes on its own for the operator to accept or discard
    # (see src/models/suggestions.py). Their status is kept here so a discarded one is
    # not proposed again and the list survives a restart.
    look_suggestions: list[LookSuggestion] = Field(default_factory=list)
    identity_suggestions: list[IdentitySuggestion] = Field(default_factory=list)

    # How the video opens and what recurs through it, proposed on request and applied only
    # when the operator accepts (see src/models/story_treatment.py). None = never asked.
    story_treatment: StoryTreatment | None = None

    policy_report: PolicyComplianceReport | None = None

    retry_count: int = 0
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)

    # When each error message first appeared (UTC ISO text; "" = unknown, for the errors
    # that were already there when dating began). Stamped when the project is saved - see
    # stamp_errors - because errors are added in many places and carry no time of their own.
    error_first_seen: dict[str, str] = Field(default_factory=dict)
    # When dating began for this project (None = it has not been saved since it existed).
    errors_dating_started: str | None = None

    @field_validator("genre_id")
    @classmethod
    def validate_genre_id(cls, value: str) -> str:
        normalized = value.strip().lower()

        if not normalized.startswith("genre."):
            raise ValueError("Genre ID must start with 'genre.'.")

        if normalized == "genre.":
            raise ValueError("Genre ID requires a name.")

        return normalized

    @field_validator("subtitle_style_override_preset_id")
    @classmethod
    def validate_subtitle_style_override_preset_id(
        cls, value: str | None
    ) -> str | None:
        if value is None:
            return None

        normalized = value.strip().lower()

        if not normalized.startswith("subtitle."):
            raise ValueError("Caption style override must start " "with 'subtitle.'.")

        if normalized == "subtitle.":
            raise ValueError("Caption style override requires a name.")

        return normalized

    def stamp_errors(self, now: datetime | None = None) -> None:
        """Record when each error first appeared and forget the ones that are gone.
        The first time this runs for a project, errors that already exist are marked
        "unknown" rather than given today's date (they happened earlier); an error that
        appears after that is dated."""

        stamp = (now or datetime.now(UTC)).isoformat()

        if self.errors_dating_started is None:
            self.errors_dating_started = stamp

            for message in self.errors:
                self.error_first_seen.setdefault(message, "")
        else:
            for message in self.errors:
                self.error_first_seen.setdefault(message, stamp)

        for message in [m for m in self.error_first_seen if m not in self.errors]:
            del self.error_first_seen[message]

    def clear_errors(self) -> None:
        """Empty the error list and its dates."""

        self.errors.clear()
        self.error_first_seen.clear()

    @property
    def master_orientation(self) -> AspectRatio:
        """The orientation of this project's finished render: 9:16 for a vertical
        project, landscape for everything else."""

        return (
            AspectRatio.PORTRAIT
            if self.aspect_ratio == AspectRatio.PORTRAIT
            else AspectRatio.LANDSCAPE
        )

    @property
    def nominal_clip_resolution(self) -> str:
        """The size recorded for a generated clip, in the project's own orientation."""

        if self.aspect_ratio == AspectRatio.PORTRAIT:
            return "1080x1920"

        return "1920x1080"

    @property
    def current_scene_visuals(self) -> dict[int, str]:
        """{scene number: the operator's visual} for every scene whose visual is still current."""

        if self.scene_visual_plan is None:
            return {}

        return self.scene_visual_plan.current_texts(self.scenes)

    @model_validator(mode="after")
    def validate_workflow_state(self) -> VideoJob:
        """Prevent invalid workflow and media states."""

        if self.script is not None:
            if self.research is None:
                raise ValueError("A script cannot exist without research.")

            if self.research.status != ResearchStatus.APPROVED:
                raise ValueError("A script requires approved research.")

        if self.originality_review is not None:
            if self.script is None:
                raise ValueError("Originality review requires a script.")

            if self.script.status != ScriptStatus.APPROVED:
                raise ValueError("Originality review requires an approved script.")

        if self.scenes:
            # Content Studio Redesign, Phase 19: this check predates
            # ContentIntelligencePipeline.run_scene_planning(), which
            # derives scenes from generated_script (the new pipeline's
            # own script artifact), not the legacy script field
            # ContentPipeline produces - a project that never touches
            # ContentPipeline at all (every new-pipeline project) has
            # scenes with self.script always None by construction, so
            # this validator must accept either provenance rather than
            # only the legacy one. Found via a real round-trip
            # failure: a run_all()-completed job could not be
            # serialized and reloaded through JsonJobStore at all.
            if self.script is None and self.generated_script is None:
                raise ValueError("Scenes cannot exist without a script.")

            if self.script is not None and self.script.status != ScriptStatus.APPROVED:
                raise ValueError("Scene planning requires an approved script.")

        if self.scene_asset_states and not self.scenes:
            raise ValueError("Scene asset states cannot exist without scenes.")

        if self.scene_asset_states:
            scene_numbers = {scene.scene_number for scene in self.scenes}

            state_numbers = {state.scene_number for state in self.scene_asset_states}

            if not state_numbers.issubset(scene_numbers):
                raise ValueError(
                    "Every scene asset state must reference "
                    "an existing scene number."
                )

        if self.video_clips and not self.scenes:
            raise ValueError("Video clips cannot exist without planned scenes.")

        if self.scene_editing_overrides:
            scene_numbers = {scene.scene_number for scene in self.scenes}
            override_numbers = set(self.scene_editing_overrides)

            if not override_numbers.issubset(scene_numbers):
                raise ValueError(
                    "Every scene editing override must reference "
                    "an existing scene number."
                )

            mismatched = {
                scene_number
                for scene_number, override in self.scene_editing_overrides.items()
                if override.scene_number != scene_number
            }

            if mismatched:
                raise ValueError(
                    "Scene editing override scene_number must match " "its dict key."
                )

        if (
            self.voice_strategy == VoiceStrategy.MANUAL_UPLOAD
            and self.voice_status == VoiceStatus.READY
            and not self.voice_file
        ):
            raise ValueError("Manual voiceover cannot be READY without a file.")

        if (
            self.voice_strategy == VoiceStrategy.AUTO_GENERATE
            and self.voice_status == VoiceStatus.READY
            and not self.voice_file
        ):
            raise ValueError("Generated voiceover cannot be READY without a file.")

        if self.audio_timeline is not None and not self.voice_file:
            # A failed voice run clears voice_file but used to leave the earlier run's timeline
            # behind; the saved project then could not be opened at all (live, 2026-10-26). Repair
            # it on load: a failed voice drops the stale timeline, otherwise the file of the first
            # voiceover track stands in; a timeline with no voice track at all is dropped.
            stand_in = (
                None
                if self.voice_status == VoiceStatus.FAILED
                else next(
                    (
                        track.source_file
                        for track in self.audio_timeline.tracks
                        if track.track_type == AudioTrackType.VOICEOVER
                        and track.source_file
                    ),
                    None,
                )
            )

            if stand_in:
                self.voice_file = stand_in
            else:
                self.audio_timeline = None

        if self.video_timeline is not None and not self.video_clips:
            raise ValueError("Video timeline requires ready video clips.")

        if self.render_result is not None:
            if self.video_timeline is None:
                raise ValueError("Render result requires a video timeline.")

            if self.audio_timeline is None:
                raise ValueError("Render result requires an audio timeline.")

        if self.video_only_render_result is not None and self.video_timeline is None:
            raise ValueError("Video-only render result requires a video timeline.")

        if self.policy_report is not None:
            if self.policy_report.source_mode != self.production_mode:
                raise ValueError(
                    "Policy source_mode must match " "VideoJob production_mode."
                )

        return self
