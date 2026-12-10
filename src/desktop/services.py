from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from src.browser.flow_browser_worker import FlowBrowserWorker
from src.browser.manual_signin_bootstrap import find_real_chrome_executable
from src.config.settings import settings as default_settings
from src.desktop.job_store import JsonJobStore
from src.desktop.theme_preference_store import ThemePreferenceStore
from src.entrypoint import build_production_runtime
from src.models.asset_index import AssetIndex
from src.models.provider_profile import (
    ProviderCategory,
    ProviderHealthStatus,
    ProviderProfile,
)
from src.models.voice_profile import VoiceProfile
from src.providers.dry_run_thumbnail_image_provider import (
    DryRunThumbnailImageProvider,
)
from src.providers.dry_run_voice_provider import DryRunVoiceProvider
from src.providers.elevenlabs_voice_search_client import ElevenLabsVoiceSearchClient
from src.providers.google_flow.real_adapter import GoogleFlowRealUIAdapter
from src.providers.muse.real_adapter import MuseRealUIAdapter
from src.services.application_infrastructure_factory import (
    ApplicationInfrastructure,
)
from src.services.asset_storage_service import AssetStorageService
from src.services.content_intelligence_pipeline import ContentIntelligencePipeline
from src.services.content_pipeline import ContentPipeline
from src.services.dynamic_voice_selection_service import DynamicVoiceSelectionService
from src.services.fact_check_service import FactCheckService
from src.services.factory.provider_adapter_factory import ProviderAdapterFactory
from src.services.final_export.final_export_service import FinalExportService
from src.services.frame_extraction_service import FrameExtractionService
from src.services.google_flow_account_router_service import (
    GoogleFlowAccountRouterService,
)
from src.services.google_flow_generation_orchestrator_service import (
    GoogleFlowGenerationOrchestratorService,
)
from src.services.health.provider_health_service import ProviderHealthService
from src.services.media_generation_pipeline import MediaGenerationPipeline
from src.services.muse_account_router_service import MuseAccountRouterService
from src.services.muse_generation_orchestrator_service import (
    MuseGenerationOrchestratorService,
)
from src.services.muse_scene_video_generation_service import (
    MuseSceneVideoGenerationService,
)
from src.services.opening_title_card_service import OpeningTitleCardService
from src.services.pipeline_checkpoint_storage_service import (
    PipelineCheckpointStorageService,
)
from src.services.production_application_factory import (
    ProductionApplicationRuntime,
)
from src.services.project_render_runtime_factory import (
    ProjectRenderRuntimeFactory,
)
from src.services.provider_profile_management_service import (
    ProviderProfileManagementService,
    ProviderSecretResolutionChecker,
)
from src.services.reference_frame_selection_service import (
    ReferenceFrameSelectionService,
)
from src.services.registry.provider_profile_repository import (
    JsonProviderProfileRepository,
)
from src.services.registry.provider_registry import ProviderRegistry
from src.services.registry.voice_provider_mapping_repository import (
    JsonVoiceProviderMappingRepository,
)
from src.services.reviewer_service import ReviewerService
from src.services.runtime_configuration_loader import (
    RuntimeConfiguration,
    RuntimeConfigurationLoader,
)
from src.services.runtime_configuration_validator import (
    RuntimeConfigurationValidator,
)
from src.services.scene_asset_and_timeline_infrastructure_factory import (
    SceneAssetAndTimelineInfrastructureFactory,
)
from src.services.scene_asset_workflow_service import (
    SceneAssetWorkflowService,
)
from src.services.scene_generation_dispatch_service import (
    SceneGenerationDispatchService,
)
from src.services.scene_reference_service import SceneReferenceService
from src.services.scene_video_generation_service import SceneVideoGenerationService
from src.services.secrets.keyring_secret_store import KeyringSecretStore
from src.services.secrets.provider_secret_manager import ProviderSecretManager
from src.services.seo.seo_description_generation_service import (
    SEODescriptionGenerationService,
)
from src.services.seo.seo_package_service import SEOPackageService
from src.services.seo.seo_title_generation_service import (
    SEOTitleGenerationService,
)
from src.services.source_planning_service import (
    AssetSearchAvailabilityChecker,
    SourcePlanningService,
)
from src.services.style_line_store import StyleLineStore
from src.services.thumbnail.thumbnail_concept_generation_service import (
    ThumbnailConceptGenerationService,
)
from src.services.thumbnail.thumbnail_package_service import (
    ThumbnailPackageService,
)
from src.services.title_card_image_generation_service import (
    TitleCardImageGenerationService,
)
from src.services.title_card_music_generation_service import (
    TitleCardMusicGenerationService,
)
from src.services.topic_candidate_generation_service import (
    TopicCandidateGenerationService,
)
from src.services.voice_polish_service import VoicePolishService
from src.services.voice_profile_registry_service import VoiceProfileRegistryService
from src.services.voice_provider_mapping_service import VoiceProviderMappingService
from src.shared.logger import logger

CHECKPOINT_STORAGE_ROOT = Path("data/checkpoints")
THUMBNAIL_STORAGE_ROOT = Path("data/thumbnails")
FINAL_EXPORT_STORAGE_ROOT = Path("data/final_exports")
PROVIDER_PROFILE_STORAGE_PATH = Path("data/provider_profiles.json")
PROJECTS_STORAGE_ROOT = Path("data/projects")
THEME_PREFERENCE_STORAGE_PATH = Path("data/desktop_preferences.json")
STYLE_LINE_STORAGE_PATH = Path("data/style_line.json")
VOICE_PROVIDER_MAPPING_STORAGE_PATH = Path("data/voice_provider_mappings.json")
EXTRACTED_FRAME_STORAGE_ROOT = Path("data/extracted_frames")


@lru_cache
def get_runtime_configuration() -> RuntimeConfiguration:
    """
    Load and validate runtime configuration once per process.

    Reuses RuntimeConfigurationLoader/RuntimeConfigurationValidator
    from the Sprint 21 production entrypoint boundary rather than
    inventing separate desktop-specific configuration loading.

    Real-world finding, 2026-09-12: this function's only real caller
    (MainWindow.__init__) uses just `.genre_registry` - a
    self-contained default with no external dependency at all - yet
    the bare RuntimeConfigurationLoader() default strictly requires
    either a real OPENAI_API_KEY/CLAUDE_API_KEY/GOOGLE_API_KEY env var
    (this desktop app instead always supplies its own real,
    keyring-backed LLM profiles a different way - see
    get_production_runtime()'s own require_llm_key=False, applied for
    the exact same reason) and a real production voice-provider
    adapter (which this app also never configures via env vars - see
    that same function's require_voice_provider=False). A real
    operator hit this directly: the app failed to even open its main
    window with "No production voice-provider adapter is configured"
    despite already having a real, working ElevenLabs setup, purely
    because this narrower, genre-registry-only call path never
    received the same relaxation already applied to the real
    production path.
    """

    configuration = RuntimeConfigurationLoader(
        require_llm_key=False, require_voice_provider=False
    ).load()

    RuntimeConfigurationValidator(
        secret_store=configuration.secret_store,
        provider_profiles=configuration.provider_profiles,
        voice_profiles=configuration.voice_profiles,
        checkpoint_storage_root=configuration.checkpoint_storage_root,
    ).validate()

    return configuration


def _not_set_up_llm_profile() -> ProviderProfile:
    """A disabled stand-in used when no provider has been set up yet (a fresh install), so the
    app can open and the operator can add one in Providers. Seen live, 2026-10-26: "Production
    application requires at least one provider profile" closed the app on a new machine.
    """

    return ProviderProfile(
        profile_id="provider.llm.not_set_up",
        display_name="No AI provider set up yet",
        provider_name="openai",
        category=ProviderCategory.LLM,
        enabled=False,
    )


@lru_cache
def get_production_runtime() -> ProductionApplicationRuntime:
    """
    Build the full production runtime (voice, asset, render, checkpoint
    composition) once per process.

    Reuses build_production_runtime() from the Sprint 21 entrypoint
    boundary - the same composition root used by the CLI - so the
    desktop app never maintains a second, divergent path for
    provider/voice/render infrastructure. This also runs
    ProviderStartupValidator: without it, every provider profile's
    health_status stays UNKNOWN forever, so ProviderProfile.usable is
    always False and every LLM call fails with "No usable LLM provider
    profiles are available" - a real bug found by exercising this path
    end to end, not just a test artifact.

    Desktop-persisted provider profiles are loaded and dispatched into
    real voice/music/sound-effect adapters (ProviderAdapterFactory)
    BEFORE build_production_runtime() runs, and passed in as
    overrides - RuntimeConfigurationLoader has no visibility into
    desktop-configured profiles on its own, so without this ordering
    a real ElevenLabs/generic-HTTP provider added through Provider
    Manager would have no effect on what actually generates content.
    When no usable profile exists for a category (today's common
    case), every override evaluates to None and this reproduces the
    prior dry-run/unset behavior exactly.

    checkpoint_storage_root is passed explicitly so render results can
    be resumed: a scene render that pauses waiting for a manual-upload
    decision needs a persisted checkpoint, or the next execute() call
    re-runs already-completed stages (like voice generation) against a
    job that already has voice tracks, which fails - a real bug found
    by exercising the manual-upload path end to end.

    secret_store uses KeyringSecretStore instead of
    RuntimeConfigurationLoader's InMemorySecretStore default, so
    provider secrets created through the desktop Provider Manager
    survive an app restart. Provider profiles saved through Provider
    Manager are then seeded into the shared provider_registry here,
    before anything else reads it, so they are usable for real content
    generation from app launch - not only once the user happens to
    open the Provider Manager screen.
    """

    desktop_profiles = _get_provider_profile_repository().load_all()

    # Real financial-risk fix, 2026-09-30: every override below this
    # point (LLM provider_profiles, voice/music/sound-effect providers,
    # the real stock-search asset workflow, the ElevenLabs dynamic
    # voice-search client, and the post-build provider_registry.
    # register() loop) used to unconditionally prefer whatever real,
    # keyring-backed adapters were configured through Provider Manager,
    # with zero regard for Settings.MISSION_AUTOMATION_DRY_RUN -
    # RuntimeConfigurationLoader's own dry-run-aware fallbacks (used by
    # every other caller) were built only to be silently thrown away by
    # this desktop composition root. That gap caused two real incidents
    # in one session: a real Anthropic call (real credits spent) and a
    # real ElevenLabs call (HTTP 401) during ordinary pytest runs that
    # construct a real MainWindow, purely because this machine already
    # has real provider profiles configured. dry_run is now this
    # function's own hard override for every real-provider axis;
    # outside dry-run, every line below is byte-for-byte the prior
    # behavior.
    dry_run = default_settings.MISSION_AUTOMATION_DRY_RUN

    secret_store = KeyringSecretStore()

    secret_manager = ProviderSecretManager(secret_store=secret_store)

    report = ProviderAdapterFactory(
        secret_manager=secret_manager,
    ).build(desktop_profiles)

    for warning in report.warnings:
        logger.warning(warning)

    # 2026-09-11 real fix ("don't hardcode a voice per genre, I want
    # it flexible") - built here, before the full provider_registry
    # exists (that only comes into being inside build_production_
    # runtime() below), directly from the raw desktop-persisted
    # profiles, to avoid the circularity of calling
    # get_elevenlabs_voice_search_client() (which itself calls
    # get_infrastructure() -> this very function) from inside this
    # function. None when no real, enabled ElevenLabs voice provider
    # is configured yet - dynamic selection then simply never fires,
    # reproducing prior behavior exactly.
    voice_search_client = (
        None
        if dry_run
        else _build_elevenlabs_voice_search_client(
            voice_profiles=[
                profile
                for profile in desktop_profiles
                if profile.category == ProviderCategory.VOICE
            ],
            secret_manager=secret_manager,
        )
    )

    runtime = build_production_runtime(
        checkpoint_storage_root=CHECKPOINT_STORAGE_ROOT,
        secret_store=secret_store,
        # 2026-09-11 real fix, found live running the first real
        # non-dry-run end-to-end test: supplying the real,
        # desktop-persisted profiles directly at construction (rather
        # than only via the post-hoc registry.register() loop below)
        # both satisfies ProductionApplicationFactory's own "at least
        # one provider profile" guard when require_llm_key=False below
        # would otherwise leave the loader's own list empty, and lets
        # ProviderStartupValidator (which runs inside
        # build_production_runtime(), before this function ever sees
        # the result) actually validate these real profiles instead of
        # silently skipping them. `or None` on a fresh install with no
        # profiles configured yet falls back to the loader's own
        # dry-run placeholder, exactly like every other override here.
        provider_profiles=(
            None if dry_run else (desktop_profiles or [_not_set_up_llm_profile()])
        ),
        # Real bug found and fixed 2026-09-23: this comment's own
        # stated intent ("falls back to the loader's own dry-run
        # placeholder") only actually happens when dry_run=True -
        # RuntimeConfigurationLoader._build_voice_providers() returns
        # a real EMPTY list (not a placeholder) whenever dry_run=False
        # and require_voice_provider=False (this function's own call
        # below), which is exactly the real, non-dry-run desktop app's
        # normal state. A real operator hit this directly: every
        # desktop-persisted voice/music/sound provider profile failing
        # to resolve its secret (e.g. after external Windows Credential
        # Manager cleanup) left report.voice_providers empty, which
        # then hard-crashed MainWindow() construction itself via
        # ProductionApplicationFactory's own "at least one voice
        # provider" requirement - with no way to even reach Provider
        # Manager to fix the broken secret, since the window never
        # opened. Falling back to an explicit DryRunVoiceProvider here
        # (rather than relying on the loader's own inconsistent
        # fallback) guarantees the app can always open - real voice
        # generation then correctly degrades to placeholder behavior
        # until the user re-configures the failing profile via
        # Provider Manager, instead of the whole app being unusable.
        voice_providers=(
            [DryRunVoiceProvider()]
            if dry_run
            else (report.voice_providers or [DryRunVoiceProvider()])
        ),
        music_providers=(None if dry_run else (report.music_providers or None)),
        sound_effect_providers=(
            None if dry_run else (report.sound_effect_providers or None)
        ),
        asset_workflow_service=(
            SceneAssetAndTimelineInfrastructureFactory(
                stock_search_providers=report.stock_video_providers or None,
            ).build_scene_asset_workflow_service()
            if (not dry_run and report.stock_video_providers)
            else None
        ),
        # 2026-09-11 real fix, found live while verifying dynamic voice
        # selection actually reaches a genre-specific profile: without
        # this, RuntimeConfigurationLoader's own deliberately-minimal
        # default ([voice.neutral_narrator] only - see
        # test_load_includes_default_voice_profile) silently starved
        # the real resolution registry, so EVERY genre-specific
        # voice_profile_id (e.g. "voice.horror_whisper") fell back to
        # neutral_narrator in real generation before any pin or
        # dynamic search was ever consulted - the entire voice-gap
        # initiative's genre-awareness never actually reached real
        # generation. _default_voice_profiles() is the same full
        # built-in set get_voice_profile_registry_service() (Voice
        # Manager's own registry) uses, so what Voice Manager shows is
        # guaranteed to be what real generation actually resolves.
        voice_profiles=_default_voice_profiles(),
        # Voice gap #1 (2026-09-09 audit) - a real voice_id registered
        # through Voice Manager now actually reaches real generation,
        # not just persisted storage nothing reads.
        voice_provider_mapping_service=get_voice_provider_mapping_service(),
        # 2026-09-11 - a voice not explicitly pinned above is still
        # resolved live from ElevenLabs at generation time instead of
        # requiring a human to have registered one first.
        dynamic_voice_selection_service=(
            DynamicVoiceSelectionService(search_client=voice_search_client)
            if voice_search_client is not None
            else None
        ),
        # 2026-09-11 real fix, found live running the first real
        # non-dry-run end-to-end test: this desktop composition root
        # always registers its own real, keyring-backed LLM profiles
        # into runtime.infrastructure.provider_registry below, and has
        # no OPENAI_API_KEY/CLAUDE_API_KEY/GOOGLE_API_KEY env var to
        # offer (nor should it duplicate a Provider-Manager-stored
        # secret into one) - require_llm_key=False lets the loader
        # succeed with an empty starting LLM list instead of raising;
        # the real profiles registered just below are what generation
        # actually uses.
        require_llm_key=False,
        # Same real fix, same reason, for the voice-provider axis:
        # this desktop composition root always supplies its own real
        # voice_providers override just above (report.voice_providers
        # or None) - it must never be blocked by the loader's own
        # unconditional "no voice provider configured" raise, which
        # fires before that override is ever applied.
        require_voice_provider=False,
        # Real bug found and fixed 2026-09-23, same class as the two
        # above but one layer deeper: a desktop-persisted LLM provider
        # profile's secret_reference can go stale outside this app's
        # control (external Windows Credential Manager cleanup, in the
        # real case that surfaced this) - ProviderStartupValidator then
        # correctly finds zero healthy LLM profiles and hard-raises,
        # which crashes MainWindow() construction itself with no way
        # to even reach Provider Manager to fix the broken secret,
        # since the window never opens. This desktop entrypoint is the
        # ONLY place a person can fix a broken provider profile, so it
        # must never be the thing that broken profile locks them out
        # of - see build_production_runtime()'s own docstring for why
        # CLI callers keep the fail-fast default.
        require_healthy_llm_provider=False,
        # REQ-12 (top10 countdown rank cards), 2026-09-23: same real,
        # already-accepted composition DryRunThumbnailImageProvider
        # already uses for thumbnails (get_thumbnail_package_service())
        # - no real, non-dry-run image provider is wired into this app
        # yet for ANY image-generation path, a pre-existing, disclosed
        # gap this reuses rather than worsens. Supplying it here is
        # what makes Top10CountdownService real and reachable from the
        # actual render pipeline, not just constructible in isolation.
        thumbnail_image_provider=DryRunThumbnailImageProvider(),
    )

    for profile in ([] if dry_run else desktop_profiles):
        runtime.infrastructure.provider_registry.register(profile, replace=True)

    if not dry_run:
        check_unknown_profiles_at_start(
            runtime.infrastructure.provider_registry, secret_manager
        )

    return runtime


def check_unknown_profiles_at_start(
    registry: ProviderRegistry, secret_manager: ProviderSecretManager
) -> list[str]:
    """Run the same configuration check as Provider Manager's "Test configuration" button
    for every enabled API-key profile still marked "unknown", so no click is needed after a
    restart. Live, 2026-10-09: the health status is not saved, a profile that is "unknown"
    is refused by the content steps ("No usable LLM provider profiles are available"), and
    the operator had to click the button after every start.

    It only verifies that the stored key exists (the button's own check); it cannot tell
    that the provider accepts it. Browser-account (external UI) profiles are left alone:
    they authenticate through their own login flow. Returns the ids it checked."""

    health = ProviderHealthService(registry)
    checker = ProviderSecretResolutionChecker(secret_manager)
    checked: list[str] = []

    for profile in registry.list_all():
        if (
            not profile.enabled
            or profile.health_status != ProviderHealthStatus.UNKNOWN
            or profile.category == ProviderCategory.EXTERNAL_UI_VIDEO
            or not profile.secret_reference
        ):
            continue

        try:
            health.check_profile(profile.profile_id, checker)
        except (
            Exception
        ) as error:  # noqa: BLE001 - a failed check must not stop the app
            logger.warning(
                "The start-up check of provider profile %s failed: %s",
                profile.profile_id,
                type(error).__name__,
            )
            continue

        checked.append(profile.profile_id)

    return checked


@lru_cache
def _get_provider_profile_repository() -> JsonProviderProfileRepository:
    return JsonProviderProfileRepository(PROVIDER_PROFILE_STORAGE_PATH)


@lru_cache
def get_infrastructure() -> ApplicationInfrastructure:
    """Return the shared provider/LLM infrastructure."""

    return get_production_runtime().infrastructure


@lru_cache
def get_content_pipeline() -> ContentPipeline:
    """Return the shared content pipeline (research/script/scenes)."""

    return get_production_runtime().application.content_pipeline


@lru_cache
def get_content_intelligence_pipeline() -> ContentIntelligencePipeline:
    """
    Return the shared genre-aware Content Intelligence pipeline
    (audience promise through script generation).
    """

    return get_production_runtime().content_intelligence_pipeline


@lru_cache
def get_reviewer_service() -> ReviewerService:
    """
    Return the shared Reviewer LLM service (Content Studio Redesign,
    Phase 4) - wired to the same LLMService instance every other
    content-generation service uses, so a reviewer profile is subject
    to the same budget gating and provider fallback chain.
    """

    return ReviewerService(llm_service=get_infrastructure().llm_service)


@lru_cache
def get_topic_candidate_generation_service() -> TopicCandidateGenerationService:
    """
    Return the shared Topic Intelligence generation service (Content
    Studio Redesign, Phase 5) - wired to the same LLMService instance
    every other content-generation service uses, so topic generation
    is subject to the same budget gating and provider fallback chain.
    """

    return TopicCandidateGenerationService(llm_service=get_infrastructure().llm_service)


@lru_cache
def get_fact_check_service() -> FactCheckService:
    """
    Return the shared fact-check service (Content Studio Redesign,
    Phase 8) - wired to the same LLMService instance every other
    content-generation service uses, so a "Fact Check Again" call is
    subject to the same budget gating and provider fallback chain.
    """

    return FactCheckService(llm_service=get_infrastructure().llm_service)


@lru_cache
def get_render_runtime_factory() -> ProjectRenderRuntimeFactory:
    """Return the shared per-project render runtime factory."""

    return get_production_runtime().application.render_runtime_factory


@lru_cache
def get_asset_workflow_service() -> SceneAssetWorkflowService:
    """
    Return the shared scene asset workflow service.

    Lets the UI call search_stock() directly against an in-memory
    SceneAssetState (already populated by an earlier render attempt)
    without a full render execute() round trip - only submitting the
    final decision (manual upload or a selected stock candidate) goes
    through execute()'s user_input.
    """

    return get_production_runtime().asset_workflow_service


@lru_cache
def get_media_generation_pipeline() -> MediaGenerationPipeline:
    """
    Return the shared standalone voice/timeline/music/sound-effect
    generation pipeline - the same underlying services the render
    pipeline's Voice/Music/SoundEffect stages call, callable one stage
    at a time outside a full render.
    """

    runtime = get_production_runtime()

    return MediaGenerationPipeline(
        voice_directive_generation_service=runtime.voice_directive_generation_service,
        voice_resolution_runtime=runtime.voice_resolution_runtime,
        voice_generation_service=runtime.voice_generation_service,
        voice_timeline_service=runtime.voice_timeline_service,
        genre_timeline_service=runtime.genre_timeline_service,
        music_generation_service=runtime.music_generation_service,
        sound_effect_generation_service=runtime.sound_effect_generation_service,
    )


@lru_cache
def get_final_export_service() -> FinalExportService:
    """Return the shared final export package orchestrator."""

    return FinalExportService(export_root=FINAL_EXPORT_STORAGE_ROOT)


def get_source_planning_service() -> SourcePlanningService:
    """The planner that advises, per scene, stock footage or an AI clip. Not cached: it reads the stock sources
    of the current runtime, which the operator can change in the Providers tab."""

    return SourcePlanningService(
        llm_service=get_infrastructure().llm_service,
        availability_checker=AssetSearchAvailabilityChecker(
            getattr(get_asset_workflow_service(), "asset_search_service", None)
        ),
    )


def get_voice_polish_service() -> VoicePolishService:
    """The service that writes each scene's spoken version (tags, dashes, ellipses). Not cached, like the planner."""

    return VoicePolishService(llm_service=get_infrastructure().llm_service)


@lru_cache
def get_seo_package_service() -> SEOPackageService:
    """Return the shared SEO package orchestrator."""

    llm_service = get_infrastructure().llm_service

    return SEOPackageService(
        title_generation_service=SEOTitleGenerationService(
            llm_service=llm_service,
        ),
        description_generation_service=SEODescriptionGenerationService(
            llm_service=llm_service,
        ),
    )


@lru_cache
def get_thumbnail_package_service() -> ThumbnailPackageService:
    """Return the shared thumbnail package orchestrator."""

    return ThumbnailPackageService(
        concept_generation_service=ThumbnailConceptGenerationService(
            llm_service=get_infrastructure().llm_service,
        ),
        image_provider=DryRunThumbnailImageProvider(),
        storage_root=THUMBNAIL_STORAGE_ROOT,
    )


@lru_cache
def get_opening_title_card_service() -> OpeningTitleCardService:
    """
    Return the shared REQ-4 opening-title-card orchestrator.

    Reuses the same real concept-generation/image-provider composition
    get_thumbnail_package_service() already uses (DryRunThumbnailImage
    Provider - no real, non-dry-run image provider is wired into this
    app yet for ANY image-generation path, thumbnails included; this
    is a pre-existing, disclosed gap, not something this wiring makes
    worse) and the shared production music-generation service.
    """

    runtime = get_production_runtime()

    if runtime.music_generation_service is None:
        raise RuntimeError(
            "Opening title card requires a configured music "
            "generation service - none is available in this runtime."
        )

    return OpeningTitleCardService(
        image_generation_service=TitleCardImageGenerationService(
            concept_generation_service=ThumbnailConceptGenerationService(
                llm_service=get_infrastructure().llm_service,
            ),
            image_provider=DryRunThumbnailImageProvider(),
        ),
        music_generation_service=TitleCardMusicGenerationService(
            music_generation_service=runtime.music_generation_service,
        ),
        genre_profile_registry=runtime.genre_registry,
    )


@lru_cache
def get_provider_profile_management_service() -> ProviderProfileManagementService:
    """
    Return the shared provider profile management service.

    Wired to the same provider_registry and provider_secret_manager as
    the rest of the running application (via get_infrastructure()), so
    a profile created or edited through Provider Manager is
    immediately usable for real content generation, not just visible
    in the management screen.
    """

    infrastructure = get_infrastructure()

    return ProviderProfileManagementService(
        registry=infrastructure.provider_registry,
        repository=_get_provider_profile_repository(),
        secret_manager=infrastructure.provider_secret_manager,
    )


@lru_cache
def _get_voice_provider_mapping_repository() -> JsonVoiceProviderMappingRepository:
    return JsonVoiceProviderMappingRepository(VOICE_PROVIDER_MAPPING_STORAGE_PATH)


@lru_cache
def get_voice_provider_mapping_service() -> VoiceProviderMappingService:
    """
    Voice gap #2 (2026-09-09 audit) - the real, persisted per-profile
    voice_id mappings Voice Manager reads and edits. Same
    data/*.json local-storage convention as
    PROVIDER_PROFILE_STORAGE_PATH.
    """

    service = VoiceProviderMappingService(
        repository=_get_voice_provider_mapping_repository()
    )
    service.load()

    return service


def _default_voice_profiles() -> list[VoiceProfile]:
    """
    The full built-in voice-profile set both real generation
    (get_production_runtime()) and Voice Manager
    (get_voice_profile_registry_service()) resolve against.

    2026-09-11 real fix, found live: RuntimeConfiguration.voice_profiles
    (RuntimeConfigurationLoader's own default) is deliberately just
    [voice.neutral_narrator] - see test_load_includes_default_voice_profile
    - never intended as the full genre-linked set a real desktop render
    should resolve against. Both real call sites here now share this
    one function instead of each reading RuntimeConfiguration.voice_profiles
    independently, so they can never again silently diverge.
    """

    return VoiceProfileRegistryService.with_default_profiles().list_all()


@lru_cache
def get_voice_profile_registry_service() -> VoiceProfileRegistryService:
    """
    Voice Manager's own registry of this app's built-in voice
    profiles - built from the exact same voice_profiles real
    generation resolves against (_default_voice_profiles()), so
    Voice Manager can never show a profile the real pipeline
    wouldn't also resolve.
    """

    return VoiceProfileRegistryService(profiles=_default_voice_profiles())


def _build_elevenlabs_voice_search_client(
    *,
    voice_profiles: list[ProviderProfile],
    secret_manager: ProviderSecretManager,
) -> ElevenLabsVoiceSearchClient | None:
    """
    Real, shared resolution logic behind get_elevenlabs_voice_search_client()
    - factored out (2026-09-11) so get_production_runtime() can build the
    same real client for DynamicVoiceSelectionService without calling
    get_infrastructure()/get_production_runtime() itself (that would
    recurse: get_production_runtime() is what constructs the
    infrastructure get_elevenlabs_voice_search_client() reads).

    voice_profiles is any iterable of already-VOICE-category provider
    profiles (get_elevenlabs_voice_search_client() passes the real
    provider_registry's; get_production_runtime() passes the raw
    desktop-persisted profiles filtered to VOICE, before the full
    registry exists yet).
    """

    profile = next(
        (
            candidate
            for candidate in voice_profiles
            if candidate.provider_name.strip().lower() == "elevenlabs"
            and candidate.enabled
            and candidate.secret_reference
        ),
        None,
    )

    if profile is None or not profile.secret_reference:
        return None

    try:
        api_key = secret_manager.resolve_secret(profile.secret_reference)
    except Exception:
        return None

    return ElevenLabsVoiceSearchClient(
        api_key=api_key,
        base_url=profile.base_url or "https://api.elevenlabs.io",
    )


@lru_cache
def get_elevenlabs_voice_search_client() -> ElevenLabsVoiceSearchClient | None:
    """
    Real ElevenLabs voice-search client for Voice Manager's
    "Suggest voices" feature (2026-09-09 follow-up to voice gap #2) -
    the user explicitly chose auto-suggest-then-confirm over fully
    automatic or fully manual voice selection.

    Resolves the real, currently-configured, enabled ElevenLabs voice
    provider's real API key the exact same way ProviderAdapterFactory
    does for real generation (ProviderSecretManager.resolve_secret()
    against the real provider_registry), so a suggestion search always
    authenticates with the same real credentials real generation
    would - never a second, separately-typed key.

    Returns None when no real, enabled ElevenLabs voice provider is
    configured yet (or its secret fails to resolve) - Voice Manager's
    "Suggest voices" button disables itself in that case rather than
    failing on click. Cached like every other factory here: if a
    voice provider is added or changed after this first resolves,
    picking that up needs a fresh process, matching this module's
    existing @lru_cache behavior for provider-derived services.
    """

    infrastructure = get_infrastructure()

    return _build_elevenlabs_voice_search_client(
        voice_profiles=list(
            infrastructure.provider_registry.list_by_category(ProviderCategory.VOICE)
        ),
        secret_manager=infrastructure.provider_secret_manager,
    )


@lru_cache
def get_google_flow_account_router_service() -> GoogleFlowAccountRouterService:
    """
    Google Flow External UI Automation, GF-13: routes against the
    SAME shared provider_registry every other provider category
    already uses (get_provider_profile_management_service()'s own
    registry) - a Flow account configured through the desktop panel
    is immediately visible to routing, not a second, disconnected
    registry.
    """

    return GoogleFlowAccountRouterService(get_infrastructure().provider_registry)


@lru_cache
def get_google_flow_browser_worker() -> FlowBrowserWorker:
    """
    The one shared FlowBrowserWorker for the whole desktop process -
    a second instance would mean a second, separately-owned Playwright
    session (and worker thread) with no way to coordinate which one
    actually holds a given profile's persistent Chromium context.
    """

    return FlowBrowserWorker(chrome_executable_finder=find_real_chrome_executable)


@lru_cache
def get_google_flow_real_ui_adapter() -> GoogleFlowRealUIAdapter:
    """
    The one shared, real-product Google Flow adapter for the whole
    desktop process - built from real, verified selectors
    (docs/GOOGLE_FLOW_REAL_UI_FINDINGS.md), never the fixture-shaped
    GoogleFlowUIAdapter.

    Uses a base_url_resolver, not a fixed base_url - this single
    instance can be shared across every configured Flow account (the
    account router picks which one to use per request), so it needs
    each account's OWN saved project URL
    (ProviderProfile.metadata["flow_url"] - the exact same value the
    desktop panel's Flow URL field manages), not one URL forced onto
    every account. Raises a clear error rather than guessing when an
    account has no flow_url saved yet.
    """

    provider_registry = get_infrastructure().provider_registry

    def _resolve_base_url(profile_id: str) -> str:
        profile = provider_registry.get(profile_id)
        flow_url = profile.metadata.get("flow_url")

        if not flow_url:
            raise ValueError(
                f"Google Flow account '{profile_id}' has no Flow URL saved "
                "yet - set one (a specific project URL) in the Google Flow "
                "panel and Save before generating."
            )

        return flow_url

    return GoogleFlowRealUIAdapter(
        worker=get_google_flow_browser_worker(),
        base_url_resolver=_resolve_base_url,
        # Real-world finding, 2026-09-14: this adapter backs
        # SceneVideoGenerationService's automated submit/poll/download
        # loop, and headless=True here meant the operator could never
        # actually see it working - the very first live run through
        # this path stalled during submission with no way to tell
        # whether Flow's real UI was stuck, waiting, or behaving
        # differently under a headless browser (Google's product is
        # known to treat headless Chromium differently). Matches the
        # Google Flow provider panel's own Check Connection/Open Login
        # actions, which have always forced headless=False for exactly
        # this reason - an operator needs to see what's happening.
        headless=False,
    )


@lru_cache
def get_google_flow_generation_orchestrator_service() -> (
    GoogleFlowGenerationOrchestratorService
):
    """
    The one real caller tying routing, the durable ledger, and the
    real adapter together for the desktop process - GF-11/GF-12's own
    "canonical generation orchestrator". No budget_service wired yet:
    ProviderBudgetService has no existing desktop-process factory to
    reuse, and inventing one speculatively (rather than when a real
    caller needs it) would be scope creep beyond this wiring step -
    submit_new_attempt() already handles budget_service=None correctly
    (skips reservation entirely), so this is a disclosed, safe gap,
    not a silent one.
    """

    return GoogleFlowGenerationOrchestratorService(
        provider=get_google_flow_real_ui_adapter(),
        account_router=get_google_flow_account_router_service(),
    )


@lru_cache
def get_frame_extraction_service() -> FrameExtractionService:
    """
    Shared frame-extraction utility for real visual continuity
    (Phase 2/4/5) - stateless (a thin ffmpeg subprocess wrapper), so
    caching is a convenience rather than a correctness requirement,
    matching every other stateless service factory in this file.
    """

    return FrameExtractionService()


@lru_cache
def get_scene_reference_service() -> SceneReferenceService:
    """One SceneReferenceService for the generation services: it takes the reference of a
    scene that names no character or place, from an earlier clip in the same setting.
    The same storage root the Clips tab's own picker uses."""

    return SceneReferenceService(
        selection_service=get_reference_frame_selection_service(),
        storage_root=Path("data/extracted_frames"),
    )


@lru_cache
def get_reference_frame_selection_service() -> ReferenceFrameSelectionService:
    """
    Picks each character's reference frame by looking for a clear, front-facing
    face (local OpenCV detector - no LLM, no network). Stateless apart from the
    lazily loaded model, so one shared instance is fine. Where OpenCV or the
    model file is missing it reports itself unavailable and references fall
    back to the last frame, as before.
    """

    return ReferenceFrameSelectionService()


@lru_cache
def get_extracted_frame_asset_storage_service() -> AssetStorageService:
    """
    Shared storage wrapper for frames this codebase extracts itself
    from already-generated clips (visual continuity self-consistency
    references - see SceneVideoGenerationService's own
    _extract_reference_for_new_identities/_extract_seam_reference).

    Deliberately a SEPARATE AssetStorageService from
    get_asset_workflow_service()'s own manual-upload/stock one - these
    are never user-provided assets (IndexedAssetSource.GENERATED, not
    MANUAL_UPLOAD) and have no reason to share that index.

    Real-world finding, 2026-09-28: the AssetIndex constructed here is
    just a placeholder now, not the real store - SceneVideoGeneration
    Service._sync_extracted_frame_asset_index() repoints this shared
    instance's own .asset_index at the CURRENT job's own
    VideoJob.extracted_frame_asset_index before every store/resolve
    call, since that field (unlike this process-lifetime singleton) is
    what actually survives an app restart. Cached here purely so
    get_scene_video_generation_service()'s otherwise-fresh-per-call
    instances share one real AssetStorageService object to repoint,
    not because this factory's own AssetIndex is itself load-bearing
    any more.
    """

    return AssetStorageService(
        storage_root=EXTRACTED_FRAME_STORAGE_ROOT,
        asset_index=AssetIndex(),
    )


def get_scene_video_generation_service() -> SceneVideoGenerationService:
    """
    Return the real submit/poll/download/attach loop driving Google
    Flow generation across every planned scene - the "queue/worker
    loop" GoogleFlowGenerationOrchestratorService's own docstring says
    a caller must build, wired here for the desktop process.

    Not cached: SceneVideoGenerationService itself holds no per-call
    state (poll_interval_seconds/max_poll_attempts are fixed
    construction-time defaults), so a fresh instance per call is
    equivalent to a cached one, and matches
    get_google_flow_generation_orchestrator_service()'s own choice not
    to cache. frame_extraction_service/asset_storage_service ARE their
    own cached singletons (see their own factories above) so these
    otherwise-fresh instances share one real AssetStorageService
    object - but the real cross-scene (and cross-restart) continuity
    state itself now lives on VideoJob.extracted_frame_asset_index,
    not on this cached service (see _sync_extracted_frame_asset_
    index()'s own docstring).
    """

    return SceneVideoGenerationService(
        orchestrator=get_google_flow_generation_orchestrator_service(),
        asset_workflow_service=get_asset_workflow_service(),
        registry=get_infrastructure().provider_registry,
        provider=get_google_flow_real_ui_adapter(),
        profile_management_service=get_provider_profile_management_service(),
        frame_extraction_service=get_frame_extraction_service(),
        reference_frame_selection_service=get_reference_frame_selection_service(),
        asset_storage_service=get_extracted_frame_asset_storage_service(),
        scene_reference_service=get_scene_reference_service(),
    )


def get_muse_account_router_service() -> MuseAccountRouterService:
    """Same reasoning as get_google_flow_account_router_service() -
    routes against the same shared provider_registry."""

    return MuseAccountRouterService(get_infrastructure().provider_registry)


@lru_cache
def get_muse_browser_worker() -> FlowBrowserWorker:
    """
    A SEPARATE FlowBrowserWorker instance from get_google_flow_
    browser_worker() - despite the shared (generic, despite its
    filename) class, Muse and Google Flow are two unrelated real
    products; sharing one worker's page/context cache across both
    would mean one provider's profile_id could theoretically collide
    with the other's in the same dict, and conflates two independent
    real browser sessions that have no reason to coordinate.
    """

    return FlowBrowserWorker(chrome_executable_finder=find_real_chrome_executable)


@lru_cache
def get_muse_real_ui_adapter() -> MuseRealUIAdapter:
    """
    The one shared, real-product Muse adapter for the whole desktop
    process - built from a live, screenshot-verified walkthrough
    2026-09-29 (see locators.py's own docstring for which selectors
    are still best-effort/pending further verification).

    A fixed base_url (unlike Google Flow's per-account
    base_url_resolver) - confirmed live that Muse has no per-project
    URL concept the way Flow does; every account uses the same
    muse.ai chat surface.
    """

    return MuseRealUIAdapter(
        worker=get_muse_browser_worker(),
        base_url="https://muse.ai",
        # Same real-world reasoning as Google Flow's own adapter
        # factory: an operator needs to see what's happening (this
        # account's real login/OTP step is manual, never automated).
        headless=False,
    )


@lru_cache
def get_muse_generation_orchestrator_service() -> MuseGenerationOrchestratorService:
    """Same reasoning as get_google_flow_generation_orchestrator_
    service() - no budget_service wired yet, same disclosed, safe gap."""

    return MuseGenerationOrchestratorService(
        provider=get_muse_real_ui_adapter(),
        account_router=get_muse_account_router_service(),
    )


def get_muse_scene_video_generation_service() -> MuseSceneVideoGenerationService:
    """
    Return the real submit/poll/download/attach loop driving Muse
    generation across every planned scene - same reasoning as
    get_scene_video_generation_service() (not cached; frame_extraction_
    service/asset_storage_service ARE their own cached singletons,
    and are the SAME shared instances Google Flow's own service uses -
    reference frames extracted via either provider are visible to
    both, since the real continuity state lives on VideoJob.
    extracted_frame_asset_index, not on either cached service).
    """

    return MuseSceneVideoGenerationService(
        orchestrator=get_muse_generation_orchestrator_service(),
        asset_workflow_service=get_asset_workflow_service(),
        frame_extraction_service=get_frame_extraction_service(),
        reference_frame_selection_service=get_reference_frame_selection_service(),
        asset_storage_service=get_extracted_frame_asset_storage_service(),
        scene_reference_service=get_scene_reference_service(),
    )


def get_scene_generation_dispatch_service() -> SceneGenerationDispatchService:
    """
    Return the per-scene account picker's own dispatch layer, tying
    Google Flow's and Muse's fully independent scene-video-generation
    services together for the GUI - see
    SceneGenerationDispatchService's own docstring for why a scene's
    Scene.preferred_profile_id decides which one actually drives it.
    Not cached, matching both underlying services' own choice not to
    cache (this class holds no per-call state either).
    """

    return SceneGenerationDispatchService(
        registry=get_infrastructure().provider_registry,
        flow_service=get_scene_video_generation_service(),
        muse_service=get_muse_scene_video_generation_service(),
    )


@lru_cache
def get_job_store() -> JsonJobStore:
    """
    Return the shared, durable project store.

    Backed by JSON files under PROJECTS_STORAGE_ROOT rather than
    InMemoryJobStore's process-lifetime dict, so projects and their
    downstream artifacts (SEO package, thumbnail, render result,
    final export package) survive an app restart.
    """

    return JsonJobStore(storage_root=PROJECTS_STORAGE_ROOT)


@lru_cache
def get_checkpoint_storage_service() -> PipelineCheckpointStorageService:
    """
    Return the shared checkpoint storage service.

    Reuses the production runtime's own checkpoint storage service
    (built from the same CHECKPOINT_STORAGE_ROOT) rather than a second,
    separate instance pointed at the same directory.
    """

    runtime_checkpoint_storage_service = (
        get_production_runtime().checkpoint_storage_service
    )

    if runtime_checkpoint_storage_service is not None:
        return runtime_checkpoint_storage_service

    return PipelineCheckpointStorageService(
        storage_root=CHECKPOINT_STORAGE_ROOT,
    )


@lru_cache
def get_theme_preference_store() -> ThemePreferenceStore:
    """
    Return the shared theme-preference store (GUI-1: Light/System
    theme).

    Backed by THEME_PREFERENCE_STORAGE_PATH, following the same
    data/*.json local-storage convention as PROVIDER_PROFILE_STORAGE_PATH.
    """

    return ThemePreferenceStore(path=THEME_PREFERENCE_STORAGE_PATH)


@lru_cache
def get_style_line_store() -> StyleLineStore:
    """The shared store of the style line added in front of every clip prompt (Settings)."""

    return StyleLineStore(path=STYLE_LINE_STORAGE_PATH)
