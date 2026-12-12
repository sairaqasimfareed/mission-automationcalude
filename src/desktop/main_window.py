from __future__ import annotations

from uuid import UUID

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QAction, QCloseEvent
from PySide6.QtWidgets import QApplication, QMainWindow, QStackedWidget, QToolBar

from src.browser.login_window_check import find_login_windows
from src.desktop import services
from src.desktop.icons import app_icon, primary_icon
from src.desktop.job_store import JobStore
from src.desktop.notifications import NotificationCenter, install
from src.desktop.theme import ThemeMode, apply_theme
from src.desktop.views.dashboard_view import DashboardView
from src.desktop.views.google_flow_provider_panel_view import (
    GoogleFlowProviderPanelView,
)
from src.desktop.views.muse_provider_panel_view import MuseProviderPanelView
from src.desktop.views.project_form_view import ProjectFormView
from src.desktop.views.project_workspace_view import ProjectWorkspaceView
from src.desktop.views.provider_manager_view import ProviderManagerView
from src.desktop.views.settings_view import SettingsView
from src.desktop.views.voice_manager_view import VoiceManagerView
from src.services.opening_title_card_service import OpeningTitleCardService
from src.shared.logger import logger

# See MainWindow.closeEvent's own docstring - bounds how long closing
# the window will wait for an in-flight render before giving up and
# closing anyway, rather than hanging the app's close action forever
# on a genuine hang.
_CLOSE_RENDER_WAIT_TIMEOUT_SECONDS = 60.0


def _get_opening_title_card_service_or_none() -> OpeningTitleCardService | None:
    """
    REQ-4 (opening title card): services.get_opening_title_card_
    service() raises when no music-generation service is configured
    in this runtime (real, disclosed precondition - see that
    function's own docstring). Unlike most services this window
    constructs, that must never crash app startup itself - the same
    "the one place a person can fix a broken provider must never be
    the thing a broken provider locks them out of" reasoning already
    applied to ProviderStartupValidator (see [[windows_credential_
    store_exhaustion]]). None makes PackagingView show its own real,
    disclosed "not configured" message instead of a button.
    """

    try:
        return services.get_opening_title_card_service()
    except RuntimeError as error:
        logger.warning(f"Opening title card service unavailable: {error}")

        return None


class MainWindow(QMainWindow):
    """
    Mission Automation desktop control panel.

    Backend/UI boundary: this window and its views depend only on
    src.desktop.services (which wraps ContentPipeline,
    SEOPackageService, ThumbnailPackageService,
    PipelineCheckpointStorageService, and the durable JobStore).
    Nothing here imports FFmpeg, a provider SDK, or other
    implementation details directly - core services stay unaware a
    desktop UI exists.
    """

    def __init__(self, *, job_store: JobStore | None = None) -> None:
        super().__init__()

        self.setWindowTitle("Mission Automation")
        self.setWindowIcon(app_icon())
        self.resize(1180, 760)
        self.setMinimumSize(900, 600)

        self._job_store = (
            job_store if job_store is not None else services.get_job_store()
        )

        self._stack = QStackedWidget()
        self.setCentralWidget(self._stack)

        # Messages in the corner and the working bar at the bottom (see src/desktop/notifications.py).
        self._notifications = NotificationCenter(self)
        install(self._notifications)
        self.destroyed.connect(lambda *_args: install(None))

        self._dashboard_view = DashboardView(
            job_store=self._job_store,
            checkpoint_storage=services.get_checkpoint_storage_service(),
            on_open_project=self._open_project,
        )

        self._form_view = ProjectFormView(
            job_store=self._job_store,
            provider_profile_management_service=(
                services.get_provider_profile_management_service()
            ),
            on_created=self._open_project,
        )

        self._detail_view = ProjectWorkspaceView(
            job_store=self._job_store,
            reviewer_service=services.get_reviewer_service(),
            topic_candidate_generation_service=(
                services.get_topic_candidate_generation_service()
            ),
            fact_check_service=services.get_fact_check_service(),
            content_pipeline=services.get_content_pipeline(),
            content_intelligence_pipeline=(
                services.get_content_intelligence_pipeline()
            ),
            render_runtime_factory=services.get_render_runtime_factory(),
            asset_workflow_service=services.get_asset_workflow_service(),
            media_generation_pipeline=services.get_media_generation_pipeline(),
            final_export_service=services.get_final_export_service(),
            seo_package_service=services.get_seo_package_service(),
            thumbnail_package_service=services.get_thumbnail_package_service(),
            scene_video_generation_service=(
                services.get_scene_video_generation_service()
            ),
            scene_generation_dispatch_service=(
                services.get_scene_generation_dispatch_service()
            ),
            provider_registry=services.get_infrastructure().provider_registry,
            source_planning_service_factory=services.get_source_planning_service,
            login_window_check=find_login_windows,
            voice_polish_service_factory=services.get_voice_polish_service,
            opening_title_card_service=_get_opening_title_card_service_or_none(),
            on_back=self.show_dashboard,
        )

        self._settings_view = SettingsView(
            get_configuration=services.get_runtime_configuration,
            get_theme_mode=services.get_theme_preference_store().load,
            on_theme_mode_changed=self._handle_theme_mode_changed,
            get_style_line=services.get_style_line_store().load,
            save_style_line=services.get_style_line_store().save,
        )

        self._provider_manager_view = ProviderManagerView(
            management_service=services.get_provider_profile_management_service(),
        )

        self._google_flow_provider_panel_view = GoogleFlowProviderPanelView(
            management_service=services.get_provider_profile_management_service(),
            browser_worker=services.get_google_flow_browser_worker(),
        )

        self._muse_provider_panel_view = MuseProviderPanelView(
            management_service=services.get_provider_profile_management_service(),
            browser_worker=services.get_muse_browser_worker(),
        )

        self._voice_manager_view = VoiceManagerView(
            voice_provider_mapping_service=(
                services.get_voice_provider_mapping_service()
            ),
            voice_profile_registry=services.get_voice_profile_registry_service(),
            genre_profile_registry=services.get_runtime_configuration().genre_registry,
            voice_search_client=services.get_elevenlabs_voice_search_client(),
        )

        for view in (
            self._dashboard_view,
            self._form_view,
            self._detail_view,
            self._settings_view,
            self._provider_manager_view,
            self._google_flow_provider_panel_view,
            self._muse_provider_panel_view,
            self._voice_manager_view,
        ):
            self._stack.addWidget(view)

        self._build_toolbar()
        self.show_dashboard()

    def _build_toolbar(self) -> None:
        toolbar = QToolBar("Main")
        toolbar.setMovable(False)
        toolbar.setIconSize(QSize(18, 18))
        toolbar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.addToolBar(toolbar)

        dashboard_action = QAction(primary_icon("dashboard"), "Dashboard", self)
        dashboard_action.triggered.connect(self.show_dashboard)
        toolbar.addAction(dashboard_action)

        new_project_action = QAction(primary_icon("add"), "New Project", self)
        new_project_action.triggered.connect(self.show_new_project)
        toolbar.addAction(new_project_action)

        provider_manager_action = QAction(primary_icon("shield"), "Providers", self)
        provider_manager_action.triggered.connect(self.show_provider_manager)
        toolbar.addAction(provider_manager_action)

        google_flow_action = QAction(primary_icon("shield"), "Google Flow", self)
        google_flow_action.triggered.connect(self.show_google_flow_provider_panel)
        toolbar.addAction(google_flow_action)

        muse_action = QAction(primary_icon("shield"), "Muse", self)
        muse_action.triggered.connect(self.show_muse_provider_panel)
        toolbar.addAction(muse_action)

        voice_manager_action = QAction(primary_icon("audio"), "Voices", self)
        voice_manager_action.triggered.connect(self.show_voice_manager)
        toolbar.addAction(voice_manager_action)

        settings_action = QAction(primary_icon("settings"), "Settings", self)
        settings_action.triggered.connect(self.show_settings)
        toolbar.addAction(settings_action)

    def show_dashboard(self) -> None:
        self._dashboard_view.refresh()
        self._stack.setCurrentWidget(self._dashboard_view)

    def show_new_project(self) -> None:
        self._form_view.reset()
        self._stack.setCurrentWidget(self._form_view)

    def show_settings(self) -> None:
        self._settings_view.refresh()
        self._stack.setCurrentWidget(self._settings_view)

    def show_provider_manager(self) -> None:
        self._provider_manager_view.refresh()
        self._stack.setCurrentWidget(self._provider_manager_view)

    def show_google_flow_provider_panel(self) -> None:
        self._google_flow_provider_panel_view.refresh()
        self._stack.setCurrentWidget(self._google_flow_provider_panel_view)

    def show_muse_provider_panel(self) -> None:
        self._muse_provider_panel_view.refresh()
        self._stack.setCurrentWidget(self._muse_provider_panel_view)

    def show_voice_manager(self) -> None:
        self._voice_manager_view.refresh()
        self._stack.setCurrentWidget(self._voice_manager_view)

    def _open_project(self, job_id: UUID) -> None:
        self._detail_view.set_job(job_id)
        self._stack.setCurrentWidget(self._detail_view)

    def closeEvent(self, event: QCloseEvent) -> None:
        """
        Real, previously-undiagnosed crash fix, 2026-09-24 (see
        [[render_pause_test_crash]] memory): nothing here ever waited
        for an in-flight render before allowing the window to close.
        RenderOrchestratorService.execute() has no cancellation path
        anywhere in its call chain, so a real user closing the window
        mid-render let Python/Qt tear down a still-running QThread
        wrapper - PySide6 documents this as unsafe, and it crashes the
        process hard rather than failing gracefully (the exact crash a
        real-QThread-render test in test_desktop_app_integration.py
        hit reliably under CI load before being diagnosed and fixed
        the same way this method fixes it for a real user).

        Blocks briefly (pumping the event loop so the UI stays
        responsive - see RenderWorkspaceView.wait_for_pending_renders's
        own docstring for why that pumping has to happen at all)
        rather than refusing to close outright - a real cancel-in-
        progress-render UX is a separate, larger feature; this closes
        the specific safety gap without inventing one.
        """

        # A running Resume automation finishes the stage it is on (each finished
        # stage is already saved) before the window goes - never torn down
        # underneath Qt.
        content_studio = self._detail_view.content_studio

        if content_studio.has_pending_automation():
            if not content_studio.wait_for_pending_automation(
                timeout_ms=int(_CLOSE_RENDER_WAIT_TIMEOUT_SECONDS * 1000)
            ):
                logger.warning(
                    "Closing with an automation stage still running after "
                    f"{_CLOSE_RENDER_WAIT_TIMEOUT_SECONDS:.0f}s - every "
                    "stage that had finished was already saved."
                )

        render_workspace = self._detail_view.render_workspace

        if render_workspace.has_pending_renders():
            joined = render_workspace.wait_for_pending_renders(
                timeout_ms=int(_CLOSE_RENDER_WAIT_TIMEOUT_SECONDS * 1000)
            )

            if not joined:
                logger.warning(
                    "Closing with a render still in progress after "
                    f"{_CLOSE_RENDER_WAIT_TIMEOUT_SECONDS:.0f}s - waited as "
                    "long as reasonably possible without hanging the app."
                )

        # Export-variant/title-card generation (Packaging) run on their
        # own QThreads too, but - unlike the main render - have real
        # cancellation support, so closing cancels them first and then
        # joins, instead of waiting out a long FFmpeg pass.
        packaging = self._detail_view.packaging

        if packaging.has_pending_generations():
            packaging.cancel_pending_generations()

            if not packaging.wait_for_pending_generations(
                timeout_ms=int(_CLOSE_RENDER_WAIT_TIMEOUT_SECONDS * 1000)
            ):
                logger.warning(
                    "Closing with a Packaging generation still stopping after "
                    f"{_CLOSE_RENDER_WAIT_TIMEOUT_SECONDS:.0f}s."
                )

        smart_edit = self._detail_view.editing_timeline.smart_edit

        if smart_edit.has_pending():
            smart_edit.wait_for_pending(
                timeout_ms=int(_CLOSE_RENDER_WAIT_TIMEOUT_SECONDS * 1000)
            )

        self._shutdown_browser_workers()

        super().closeEvent(event)

    @staticmethod
    def _shutdown_browser_workers() -> None:
        """
        Real-world finding, 2026-09-29: neither Google Flow's nor
        Muse's real-browser Playwright worker was ever shut down on
        window close - the Node driver process each one owns was
        simply abandoned to the Python process's own exit rather than
        cleanly stopped, which is what produced a recurring "EPIPE:
        broken pipe" crash trace from the orphaned Node process,
        unrelated-looking but caused directly by this gap (see
        FlowBrowserWorker._close_everything's own docstring for the
        other half of this fix). Best-effort and non-fatal: a failure
        shutting down a browser worker must never block the window
        from actually closing.
        """

        for shutdown in (
            services.get_google_flow_browser_worker().shutdown,
            services.get_muse_browser_worker().shutdown,
        ):
            try:
                shutdown()
            except Exception:  # noqa: BLE001 - best-effort, never block close
                logger.warning(
                    "A browser worker did not shut down cleanly on close.",
                    exc_info=True,
                )

    def _handle_theme_mode_changed(self, mode: ThemeMode) -> None:
        """
        Persist and immediately apply a new theme preference (GUI-1).

        `QApplication.instance()` is always non-None here - this
        method only runs in response to a user interacting with an
        already-constructed SettingsView, which requires a running
        QApplication. apply_theme() re-colors the palette/stylesheet
        live; icons only fully catch up after a restart, per its own
        docstring - SettingsView's note text says so directly rather
        than silently under-delivering.
        """

        services.get_theme_preference_store().save(mode)

        app = QApplication.instance()
        if isinstance(app, QApplication):
            apply_theme(app, mode)
