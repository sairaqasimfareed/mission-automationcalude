from __future__ import annotations

import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from pathlib import Path
from typing import TypeVar

from playwright.sync_api import (
    Browser,
    BrowserContext,
    Playwright,
    sync_playwright,
)
from playwright.sync_api import Error as PlaywrightError

from src.browser.chromium_bootstrap import ensure_chromium_and_retry

T = TypeVar("T")


class FlowOperationTimedOut(TimeoutError):
    """
    Raised by submit_with_recovery() in place of the bare
    concurrent.futures.TimeoutError, carrying `label`/`elapsed_seconds`/
    `timeout_seconds` as real attributes rather than only a formatted
    message - GF-15 forbids this module (and every other Google Flow
    source file - see tests/test_google_flow_security.py) from logging
    anything itself, since a log call here could too easily end up
    interpolating page content or profile metadata into an uncontrolled
    stream. The caller (src/services/scene_video_generation_service.py,
    outside that file list, already the boundary that invokes
    submit/observe/download) is where this timing data actually gets
    logged - this exception is how it gets there without a logging call
    inside this module.
    """

    def __init__(
        self, label: str, elapsed_seconds: float, timeout_seconds: float
    ) -> None:
        self.label = label
        self.elapsed_seconds = elapsed_seconds
        self.timeout_seconds = timeout_seconds
        super().__init__(
            f"{label} timed out after {elapsed_seconds:.1f}s "
            f"(budget was {timeout_seconds:.1f}s)"
        )


# GF-0's own recorded decision: Playwright's Sync API, driven inside a
# single dedicated background thread - never asyncio, never the GUI
# thread. Playwright's Sync API requires every call touching one
# `sync_playwright()` session to happen on the exact thread that
# started it; a ThreadPoolExecutor(max_workers=1) is the simplest
# correct way to guarantee that without hand-rolling a queue/thread
# loop the standard library already provides.


def _profile_is_in_use(error: Exception) -> bool:
    text = str(error).lower()

    return "existing browser session" in text or "already in use" in text


class FlowBrowserWorker:
    """
    Owns Google Flow's real Playwright browser contexts on one
    dedicated worker thread.

    Every method that touches Playwright itself only ever runs inside
    that thread via `submit()` - callers on the GUI thread (or
    anywhere else) get back a concurrent.futures.Future rather than a
    Playwright object, so a multi-minute browser operation can never
    block the caller. `_playwright`/`_contexts` are only ever read or
    written from inside the worker thread; nothing outside this class
    should ever construct a Playwright object of its own.
    """

    def __init__(
        self, chrome_executable_finder: Callable[[], str | None] | None = None
    ) -> None:
        # Finds the operator's own installed Chrome. When given and it finds one, every window this
        # worker opens runs THAT Chrome - the same binary "Open Login" signs in with - instead of
        # Playwright's bundled Chromium. Two different browser versions on one profile folder cannot
        # share a session: Chromium 151 opened a profile Chrome 157 had just signed in and started
        # logged out (2026-11-15). None keeps the bundled Chromium (what the tests use).
        self._chrome_executable_finder = chrome_executable_finder
        self._executor = ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix="google-flow-browser",
        )
        self._playwright: Playwright | None = None
        self._contexts: dict[str, BrowserContext] = {}

    def submit_with_recovery(
        self, fn: Callable[[], T], *, timeout: float, label: str = "flow_operation"
    ) -> T:
        """
        Run one callable on the worker thread, waiting up to `timeout`
        seconds - and if it times out, recover the worker so the NEXT
        call gets a genuinely fresh thread instead of queuing forever
        behind a permanently wedged one.

        Real-world finding, 2026-09-12: a real operator hit this
        directly through Check Connection - the app went unresponsive,
        then finally reported a failure once its own timeout elapsed.
        Root cause: this class's worker thread is the ONE and ONLY
        thread that ever touches Playwright (by design, see this
        class's own docstring) via a ThreadPoolExecutor(max_workers=1).
        `Future.result(timeout=...)` only stops the CALLER from
        waiting any longer - it does NOT cancel the still-running task,
        because Python has no safe way to force-kill a running thread.
        If the underlying Chromium process died mid-call (or any other
        way a Playwright/CDP call can block forever), that one thread
        stays stuck running the old task forever, and since there is
        only one thread, every subsequently submit()'d task queues
        behind it and never runs - permanently wedging every future
        Google Flow operation for the rest of this process's lifetime,
        not just the one that happened to time out.

        Recovery means replacing this instance's executor (and its
        Playwright/context state, which only the OLD, now-abandoned
        thread may safely touch) with fresh ones. The old stuck thread
        itself cannot be killed and leaks until process exit - an
        accepted tradeoff, since the alternative (a permanently wedged
        app until manually restarted, exactly what a real operator
        just hit) is far worse.

        Real-world finding, 2026-09-14: every one of this session's
        real "browser open but doing nothing for minutes" incidents
        required killing the process and guessing where it was stuck,
        because nothing here ever recorded that a call had even
        started. `label` (the calling method's own name - "submit"/
        "observe"/"download"/"check_profile_health") plus elapsed time
        makes a stuck operation diagnosable - but GF-15 forbids this
        module from logging that itself (see FlowOperationTimedOut's
        own docstring), so a timeout is re-raised as that exception
        (label + elapsed + budget as real attributes) and left to the
        caller outside this file's forbidden-file list to log.
        """

        started_at = time.monotonic()
        future = self.submit(fn)

        try:
            result = future.result(timeout=timeout)
        except FutureTimeoutError:
            elapsed = time.monotonic() - started_at
            self._recover_from_stuck_worker()
            raise FlowOperationTimedOut(label, elapsed, timeout) from None

        return result

    def _recover_from_stuck_worker(self) -> None:
        """
        Must only ever be called from a thread OTHER than the stuck
        worker thread itself (submit_with_recovery's own caller, never
        from inside a callable passed to submit()) - see its own
        docstring for the full real-world finding this exists for.
        """

        self._executor = ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix="google-flow-browser",
        )
        # The abandoned thread may still be running, blocked forever -
        # never touch _playwright/_contexts from here (this method
        # runs on the caller's thread, not the worker thread); just
        # drop the references so the NEW thread lazily reinitializes
        # everything fresh on its own first real use.
        self._playwright = None
        self._contexts = {}

    def submit(self, fn: Callable[[], T]) -> Future[T]:
        """
        Run one callable on the worker thread.

        The callable itself is responsible for using self's own
        internal Playwright/context state (via the methods below) -
        this is the one and only crossing point from any other thread
        into the worker thread.
        """

        return self._executor.submit(fn)

    def open_persistent_context(
        self,
        profile_id: str,
        profile_directory: Path,
        *,
        headless: bool = False,
    ) -> Future[BrowserContext]:
        """
        Open (or return the already-open) persistent Chromium context
        for one account profile.

        headless=False is what a real, visible window needs (e.g. an
        operator watching Check Connection succeed). A caller driving
        an already-authenticated profile for real generation work
        later may prefer headless=True.

        For a caller already running inside the worker thread, use
        open_persistent_context_from_worker_thread() instead - this
        method submits to the worker thread itself, matching every
        other public method on this class.
        """

        return self.submit(
            lambda: self.open_persistent_context_from_worker_thread(
                profile_id, profile_directory, headless=headless
            )
        )

    def open_persistent_context_from_worker_thread(
        self,
        profile_id: str,
        profile_directory: Path,
        *,
        headless: bool = False,
    ) -> BrowserContext:
        """
        Same operation as open_persistent_context(), for a caller that
        is already running inside the worker thread (i.e. from within
        a function passed to submit()) - matches
        launch_ephemeral_browser()'s own contract and exists for the
        identical reason: a second submit() from inside an already-
        running submitted callable would deadlock this single-worker
        pool (the one worker thread is busy running the outer
        callable, so the inner one could never start).
        """

        existing = self._contexts.get(profile_id)

        if existing is not None:
            if self._is_context_alive(existing):
                return existing

            # Real-world finding: a previously-cached context can die
            # out from under this cache without this worker ever being
            # told - closed by the operator, by Chromium itself, or by
            # a real, non-Playwright "Open Login" Chrome session
            # sharing this exact same profile directory (see this
            # module's own docstring on why that separate real-Chrome
            # path exists). Reusing a dead reference here made every
            # subsequent call raise Playwright's own "Target page,
            # context or browser has been closed" instead of
            # transparently recovering - confirmed via a real operator
            # repro through Check Connection. Evict the stale entry
            # and fall through to open a fresh context instead of
            # trusting the cache blindly.
            self._contexts.pop(profile_id, None)

        playwright = self._ensure_playwright()

        # Window sizing, corrected 2026-10-03. History: Playwright's own
        # default forces a fixed 1280x720 internal viewport even for a
        # visible window, which cut the real dashboard off at the bottom
        # (2026-09-07). The first fix passed an explicit viewport of
        # (screen width, screen height - 120) - that fixed the cut-off
        # but made Playwright size the OUTER window to the viewport
        # instead of maximizing it: measured on a 1366x768 screen the
        # window opened 1050x708, floating, not maximized (the Muse
        # window the operator reported). The correct combination is
        # no_viewport=True (the page follows the real window instead of
        # a fixed size) together with --start-maximized: measured
        # 1366x728 outer - the full work area above the taskbar - with
        # the page filling it. Headless contexts keep Playwright's own
        # fixed default - nothing is displayed there, and a fixed
        # viewport keeps automated interactions predictable. Safe for
        # every locator this codebase uses (role/name/CSS-based, never
        # coordinate-based).
        #
        # Installer packaging: Chromium is not bundled, so a first-ever
        # launch on a freshly-installed machine can genuinely hit "not
        # installed yet" here - ensure_chromium_and_retry() runs the
        # real "playwright install chromium" once and retries
        # transparently, rather than surfacing a raw Playwright error
        # the operator can't act on.
        def launch(executable_path: str | None) -> BrowserContext:
            if headless:
                return playwright.chromium.launch_persistent_context(
                    user_data_dir=str(profile_directory),
                    headless=True,
                    viewport={"width": 1280, "height": 720},
                    executable_path=executable_path,
                )

            return playwright.chromium.launch_persistent_context(
                user_data_dir=str(profile_directory),
                headless=False,
                no_viewport=True,
                args=["--start-maximized"],
                executable_path=executable_path,
            )

        real_chrome = (
            self._chrome_executable_finder()
            if self._chrome_executable_finder is not None
            else None
        )

        if real_chrome is None:
            context = ensure_chromium_and_retry(lambda: launch(None))
        else:
            try:
                context = launch(real_chrome)
            except PlaywrightError as error:
                # The profile being open elsewhere would fail the same way with any browser, so only
                # a Chrome that could not start at all falls back to the bundled Chromium.
                if _profile_is_in_use(error):
                    raise

                context = ensure_chromium_and_retry(lambda: launch(None))

        self._contexts[profile_id] = context

        return context

    def launch_ephemeral_browser(self, *, headless: bool) -> Browser:
        """
        Launch a plain, non-persistent browser instance - distinct
        from open_persistent_context's profile-bound persistent
        contexts, for callers (like the Google Flow adapter) that
        don't yet need a persistent, reusable profile.

        Must only ever be called from a callable already running
        inside the worker thread (i.e. from within a function passed
        to submit()) - unlike every other public method here, this
        one does NOT submit itself, so calling it directly from
        another thread would touch Playwright off its owning thread.
        Calling submit() a second time from inside an already-running
        submitted callable would deadlock this single-worker pool
        (the one worker thread is busy running the outer callable, so
        the inner one could never start) - this method exists
        specifically so callers already on the worker thread never
        need to.
        """

        playwright = self._ensure_playwright()

        return ensure_chromium_and_retry(
            lambda: playwright.chromium.launch(headless=headless)
        )

    def is_context_open(self, profile_id: str) -> Future[bool]:
        return self.submit(
            lambda: profile_id in self._contexts
            and self._is_context_alive(self._contexts[profile_id])
        )

    @staticmethod
    def _is_context_alive(context: BrowserContext) -> bool:
        """
        Liveness check for a cached persistent context.

        Real-world finding: a plain property read like `.pages` does
        NOT reliably raise on a context whose underlying browser
        process is already gone - confirmed directly against a real,
        closed Chromium persistent context, where `.pages` kept
        returning its last-known (stale) value instead of erroring.
        `BrowserContext.is_closed()` is Playwright's own real, direct
        answer to this exact question and is what must be used here,
        not an indirect probe.
        """

        return not context.is_closed()

    def close_context(self, profile_id: str) -> Future[None]:
        def _close() -> None:
            context = self._contexts.pop(profile_id, None)

            if context is not None:
                context.close()

        return self.submit(_close)

    def evict_context_from_worker_thread(self, profile_id: str) -> None:
        """
        Force a cached context out unconditionally, without relying on
        is_closed() - for a caller that already knows (from a real,
        just-failed operation, not a liveness guess) that the cached
        context can no longer be trusted. Same worker-thread-only
        contract as open_persistent_context_from_worker_thread() (see
        that method's own docstring for why - a second submit() from
        inside an already-running submitted callable would deadlock
        this single-worker pool).

        close() is best-effort here: a context that's ALREADY dead
        (the exact situation this exists for) can itself raise on
        close() - that's expected and safe to ignore, since the goal
        is only to make sure the next open_persistent_context_from_
        worker_thread() call is forced to launch a genuinely fresh
        one, not to guarantee a clean close of something already gone.
        """

        context = self._contexts.pop(profile_id, None)

        if context is not None:
            try:
                context.close()
            except Exception:  # noqa: BLE001 - already gone, discard and move on
                pass

    def shutdown(self, *, wait: bool = True) -> None:
        """
        Close every open context and stop Playwright itself, then shut
        down the worker thread. Safe to call more than once.
        """

        try:
            self.submit(self._close_everything).result()
        except RuntimeError:
            # The executor is already shut down - nothing left to
            # close through it.
            pass

        self._executor.shutdown(wait=wait)

    def _close_everything(self) -> None:
        """
        Real-world finding, 2026-09-29: a raise from any one context's
        close() (a context already dead - see
        evict_context_from_worker_thread's own docstring for why that
        is expected and safe to ignore) used to abort this whole loop
        early, skipping every remaining context AND the playwright.stop()
        call below entirely. That leaves the underlying Playwright
        Node driver process never cleanly stopped - orphaned rather
        than terminated - which is what produced a recurring, unrelated-
        looking "EPIPE: broken pipe" crash trace from the orphaned Node
        process later, once the Python process that owned its pipe
        exited. Each context now gets its own best-effort close, same
        discipline as evict_context_from_worker_thread already uses,
        and playwright.stop() always runs (and _playwright is always
        cleared) regardless of what happened above it.
        """

        for profile_id in list(self._contexts):
            context = self._contexts.pop(profile_id)

            try:
                context.close()
            except Exception:  # noqa: BLE001 - already gone, discard and move on
                pass

        if self._playwright is not None:
            try:
                self._playwright.stop()
            except Exception:  # noqa: BLE001 - best-effort, same reasoning above
                pass
            finally:
                self._playwright = None

    def _ensure_playwright(self) -> Playwright:
        """Must only ever be called from inside the worker thread."""

        if self._playwright is None:
            self._playwright = sync_playwright().start()

        return self._playwright
