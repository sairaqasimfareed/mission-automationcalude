from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from src.browser.flow_browser_worker import FlowBrowserWorker


def _chromium_available() -> bool:
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            browser.close()

        return True
    except Exception:
        return False


_HAS_CHROMIUM = _chromium_available()

requires_chromium = pytest.mark.skipif(
    not _HAS_CHROMIUM,
    reason="A real headless Chromium binary is not available on this machine.",
)


@pytest.fixture
def worker() -> Iterator[FlowBrowserWorker]:
    instance = FlowBrowserWorker()
    yield instance
    instance.shutdown()


@requires_chromium
def test_open_persistent_context_runs_on_a_dedicated_thread(
    worker: FlowBrowserWorker, tmp_path: Path
) -> None:
    calling_thread_name: str | None = None

    def _capture_thread_name() -> None:
        nonlocal calling_thread_name
        calling_thread_name = threading.current_thread().name

    worker.submit(_capture_thread_name).result(timeout=30)

    assert calling_thread_name is not None
    assert calling_thread_name != threading.main_thread().name
    assert "google-flow-browser" in calling_thread_name


@requires_chromium
def test_open_persistent_context_opens_a_real_context(
    worker: FlowBrowserWorker, tmp_path: Path
) -> None:
    profile_dir = tmp_path / "flow.primary"

    context = worker.open_persistent_context(
        "flow.primary", profile_dir, headless=True
    ).result(timeout=60)

    assert context is not None
    assert profile_dir.exists()

    is_open = worker.is_context_open("flow.primary").result(timeout=10)
    assert is_open is True


@requires_chromium
def test_open_persistent_context_reuses_an_already_open_context(
    worker: FlowBrowserWorker, tmp_path: Path
) -> None:
    profile_dir = tmp_path / "flow.primary"

    first = worker.open_persistent_context(
        "flow.primary", profile_dir, headless=True
    ).result(timeout=60)
    second = worker.open_persistent_context(
        "flow.primary", profile_dir, headless=True
    ).result(timeout=60)

    assert first is second


@requires_chromium
def test_open_persistent_context_recovers_from_a_context_closed_out_from_under_the_cache(
    worker: FlowBrowserWorker, tmp_path: Path
) -> None:
    """
    Real-world finding: a real operator hit Playwright's own "Target
    page, context or browser has been closed" through this app's
    Check Connection button - the cached context had died (closed
    externally, e.g. by the operator, by Chromium itself, or by a
    real, non-Playwright "Open Login" Chrome session sharing the same
    profile directory) without close_context() ever being called, so
    the stale entry stayed in the cache and every later call reused a
    dead reference. Simulated directly: close the underlying context
    without going through close_context() (which would correctly
    evict it) - open_persistent_context() must notice the reused
    reference is dead and transparently open a fresh, genuinely
    working context instead of handing back the dead one or raising.
    """

    profile_dir = tmp_path / "flow.primary"

    first = worker.open_persistent_context(
        "flow.primary", profile_dir, headless=True
    ).result(timeout=60)

    # Close the context directly, bypassing close_context() - this is
    # the "died out from under the cache" scenario, not a deliberate
    # close through this worker's own API.
    worker.submit(first.close).result(timeout=30)

    second = worker.open_persistent_context(
        "flow.primary", profile_dir, headless=True
    ).result(timeout=60)

    assert second is not first

    is_open = worker.is_context_open("flow.primary").result(timeout=10)
    assert is_open is True

    # The recovered context must be genuinely usable, not just a
    # non-raising return value.
    page = worker.submit(lambda: second.new_page()).result(timeout=30)
    assert page is not None


@requires_chromium
def test_is_context_open_reports_false_for_a_context_closed_out_from_under_the_cache(
    worker: FlowBrowserWorker, tmp_path: Path
) -> None:
    """Companion to the recovery test above: is_context_open() must
    also reflect real liveness, not just cache presence - the earlier
    version of this method (`profile_id in self._contexts`) would
    have reported True here even though the context is genuinely
    dead."""

    profile_dir = tmp_path / "flow.primary"

    context = worker.open_persistent_context(
        "flow.primary", profile_dir, headless=True
    ).result(timeout=60)

    worker.submit(context.close).result(timeout=30)

    is_open = worker.is_context_open("flow.primary").result(timeout=10)
    assert is_open is False


@requires_chromium
def test_close_context_actually_closes_it(
    worker: FlowBrowserWorker, tmp_path: Path
) -> None:
    profile_dir = tmp_path / "flow.primary"
    worker.open_persistent_context("flow.primary", profile_dir, headless=True).result(
        timeout=60
    )

    worker.close_context("flow.primary").result(timeout=30)

    is_open = worker.is_context_open("flow.primary").result(timeout=10)
    assert is_open is False


@requires_chromium
def test_two_independent_profiles_get_independent_contexts(
    worker: FlowBrowserWorker, tmp_path: Path
) -> None:
    first_context = worker.open_persistent_context(
        "flow.primary", tmp_path / "flow.primary", headless=True
    ).result(timeout=60)
    second_context = worker.open_persistent_context(
        "flow.secondary", tmp_path / "flow.secondary", headless=True
    ).result(timeout=60)

    assert first_context is not second_context


@requires_chromium
def test_shutdown_closes_every_open_context(
    worker: FlowBrowserWorker, tmp_path: Path
) -> None:
    worker.open_persistent_context(
        "flow.primary", tmp_path / "flow.primary", headless=True
    ).result(timeout=60)

    worker.shutdown()

    # Calling shutdown a second time (the fixture's own teardown) must
    # not raise - shutdown is idempotent.
    worker.shutdown()


def test_shutdown_without_ever_opening_anything_does_not_raise() -> None:
    worker = FlowBrowserWorker()

    worker.shutdown()


class _RaisingContext:
    """A context already dead (matches evict_context_from_worker_
    thread's own documented real-world case) - close() raises."""

    def close(self) -> None:
        raise RuntimeError("Target page, context or browser has been closed")


class _RecordingContext:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


def test_shutdown_closes_every_context_even_when_one_raises() -> None:
    """
    Real-world finding, 2026-09-29: one dead context raising on
    close() used to abort the whole shutdown loop early, skipping
    every remaining context - a real live-testing session that hits
    TargetClosedError-class staleness (already a documented, expected
    real occurrence elsewhere in this class) would leave every OTHER
    open context, and playwright.stop() itself, never actually called.
    """

    worker = FlowBrowserWorker()
    dead = _RaisingContext()
    alive = _RecordingContext()
    worker._contexts["dead"] = dead  # type: ignore[assignment]  # noqa: SLF001
    worker._contexts["alive"] = alive  # type: ignore[assignment]  # noqa: SLF001

    worker.shutdown()

    assert alive.closed is True
    assert worker._contexts == {}  # noqa: SLF001


# --- submit_with_recovery() ---


def test_submit_with_recovery_raises_on_timeout_and_unblocks_future_calls() -> None:
    """
    Real-world finding, 2026-09-12: a real operator hit this directly
    through Check Connection - a hung Playwright/CDP call blocked the
    ONE dedicated worker thread forever, and every subsequent call
    queued behind it, wedging the whole app until manually restarted.
    concurrent.futures' Future.result(timeout=...) only stops the
    CALLER from waiting longer - it does NOT cancel the still-running
    task, so a naive retry through the SAME executor would queue
    forever behind the stuck one. submit_with_recovery() must still
    raise on timeout (never silently swallow it), but recover the
    worker so a call made AFTER the timeout gets a genuinely fresh
    thread instead of queuing behind the permanently wedged old one.
    """

    worker = FlowBrowserWorker()

    def _slow() -> str:
        # Slower than the timeout below, but finite - a genuinely
        # infinite block here would leak a non-daemon thread that
        # could hang the whole test process at exit.
        time.sleep(2.0)
        return "finished too late"

    with pytest.raises(TimeoutError):
        worker.submit_with_recovery(_slow, timeout=0.2)

    # The old, now-abandoned thread is still out there running _slow
    # for another ~1.8s - a call made right now must get a genuinely
    # fresh thread, not queue behind it. A short timeout here is the
    # whole point: without real recovery, this second call would have
    # to wait out the old thread's remaining sleep first and would
    # itself time out - only a truly fresh thread finishes in time.
    result = worker.submit_with_recovery(lambda: "fresh thread works", timeout=0.5)

    assert result == "fresh thread works"

    worker.shutdown()


# --- the operator's own Chrome (same binary "Open Login" signs in with) ---


class _FakeChromium:
    def __init__(self, fail_with: Exception | None = None) -> None:
        self.calls: list[dict[str, object]] = []
        self._fail_with = fail_with

    def launch_persistent_context(self, **kwargs: object) -> _RecordingContext:
        self.calls.append(kwargs)

        if self._fail_with is not None and kwargs.get("executable_path"):
            raise self._fail_with

        return _RecordingContext()


class _FakePlaywright:
    def __init__(self, chromium: _FakeChromium) -> None:
        self.chromium = chromium

    def stop(self) -> None:
        pass


def _worker_with(
    chromium: _FakeChromium, chrome: str | None, tmp_path: Path
) -> tuple[FlowBrowserWorker, Path]:
    worker = FlowBrowserWorker(chrome_executable_finder=lambda: chrome)
    worker._playwright = _FakePlaywright(chromium)  # type: ignore[assignment]  # noqa: SLF001

    return worker, tmp_path / "profile"


def test_the_operators_chrome_is_launched_when_one_is_found(tmp_path: Path) -> None:
    chromium = _FakeChromium()
    worker, profile = _worker_with(chromium, r"C:\Chrome\chrome.exe", tmp_path)

    worker.open_persistent_context("p", profile).result(timeout=10)

    assert [c["executable_path"] for c in chromium.calls] == [r"C:\Chrome\chrome.exe"]
    worker.shutdown()


def test_the_bundled_chromium_is_used_when_no_chrome_is_found(tmp_path: Path) -> None:
    chromium = _FakeChromium()
    worker, profile = _worker_with(chromium, None, tmp_path)

    worker.open_persistent_context("p", profile).result(timeout=10)

    assert [c["executable_path"] for c in chromium.calls] == [None]
    worker.shutdown()


def test_a_chrome_that_cannot_start_falls_back_to_the_bundled_chromium(
    tmp_path: Path,
) -> None:
    from playwright.sync_api import Error as PlaywrightError

    chromium = _FakeChromium(fail_with=PlaywrightError("chrome.exe could not start"))
    worker, profile = _worker_with(chromium, r"C:\Chrome\chrome.exe", tmp_path)

    worker.open_persistent_context("p", profile).result(timeout=10)

    assert [c["executable_path"] for c in chromium.calls] == [
        r"C:\Chrome\chrome.exe",
        None,
    ]
    worker.shutdown()


def test_a_profile_already_open_elsewhere_is_reported_not_retried(
    tmp_path: Path,
) -> None:
    from playwright.sync_api import Error as PlaywrightError

    chromium = _FakeChromium(
        fail_with=PlaywrightError("Opening in existing browser session.")
    )
    worker, profile = _worker_with(chromium, r"C:\Chrome\chrome.exe", tmp_path)

    with pytest.raises(PlaywrightError, match="existing browser session"):
        worker.open_persistent_context("p", profile).result(timeout=10)

    assert len(chromium.calls) == 1
    worker.shutdown()
