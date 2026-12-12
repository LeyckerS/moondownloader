"""Regression: Stop ends a run promptly, whatever the extractor and stream settings.

v4.4 stuck on STOPPING for good once the extractors outnumbered the datanodes
pages, as with 32 extractors on 8 pages:

* stop() closed Chrome while 24 extractors sat in acquire_lane() waiting for a
  page. shutdown_chrome() swapped the lane pool for None under them, the 8
  extractions on a page handed their permits to None, and the 24 waited on the
  old pool forever. So did the run, and start() answered "already running".
* Those 8 took long to get there: a closed page reads as one that is not ready
  yet to the step-1 gate, Turnstile and step-2 loops, which poll on until their
  budgets (30 s to 420 s) run out.
* A download queued behind the stream limit started as soon as Stop freed a
  stream, with a kill event Stop never set, and ran to the end of the file.

Chrome is stubbed at the moon_extract boundary. The lane pool, BrowserGate,
shutdown_chrome() and the engine are the real code.
"""
from __future__ import annotations

import asyncio
import contextlib
import pathlib
import threading
import time

import pytest

import moon_engine
import moon_extract

ROOT = pathlib.Path(__file__).resolve().parents[1]
DN = [f"https://datanodes.to/code{n:02d}/pack.part{n:02d}.rar" for n in range(1, 41)]
FF = [f"https://fuckingfast.co/x{n}/pack.part{n:02d}.rar" for n in range(1, 7)]


class FakeContext:
    closed = False

    async def new_page(self):
        if self.closed:
            raise RuntimeError("Target page, context or browser has been closed")
        return object()

    async def close(self):
        self.closed = True

    async def add_init_script(self, script):
        pass


class FakeBrowser:
    def __init__(self):
        self.context = FakeContext()
        self.connected = True

    @property
    def contexts(self):
        return [self.context]

    def is_connected(self):
        return self.connected

    async def close(self):
        self.connected = False


class FakePlaywright:
    async def stop(self):
        pass


class FakeChromeProcess:
    terminated = False

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.terminated = True

    def wait(self, timeout=None):
        return 0


class Chrome:
    """Chrome at the moon_extract boundary, with page flows that never finish.

    A datanodes page sits in its countdown or captcha wait for minutes, so a flow
    here waits until it is cancelled: Stop cannot wait it out.
    """

    def __init__(self):
        self.hang_launch = False
        self.launched = threading.Event()
        self.process = None
        self.browser = None
        self.pages_open = 0

    async def start_playwright(self):
        return FakePlaywright()

    async def open_browser(self, pw, launch_args, headless=None):
        self.process = moon_extract._CHROME_PROC = FakeChromeProcess()
        self.launched.set()
        if self.hang_launch:
            await asyncio.Event().wait()        # never answers on its debugging port
        self.browser = moon_extract._CDP_BROWSER = FakeBrowser()
        return self.browser, True

    async def page_flow(self, context, url, headless, named=None):
        await context.new_page()
        self.pages_open += 1
        try:
            await asyncio.Event().wait()
        finally:
            self.pages_open -= 1


@pytest.fixture
def chrome(monkeypatch):
    fake = Chrome()
    monkeypatch.setattr(moon_extract, "_start_playwright", fake.start_playwright)
    monkeypatch.setattr(moon_extract, "open_browser", fake.open_browser)
    monkeypatch.setattr(moon_extract, "_extract_datanodes_on_context", fake.page_flow)
    # Module state a run changes, put back afterwards.
    for name, value in (
        ("_lanes", []),
        ("_lane_queue", None),
        ("_lanes_lock", asyncio.Lock()),
        ("_CDP_BROWSER", None),
        ("_CHROME_PROC", None),
        ("DN_API_KEY", ""),
        ("DN_LANES", moon_extract.DN_LANES),
        ("CHROME_PATH", moon_extract.CHROME_PATH),
        ("DN_MANUAL_CAPTCHA_TIMEOUT", moon_extract.DN_MANUAL_CAPTCHA_TIMEOUT),
    ):
        monkeypatch.setattr(moon_extract, name, value)
    yield fake
    for pattern in ("moontech_*.log", "moontech_*.json", "moon_log_*.txt",
                    "moon_log_*.json", "failed_links.txt"):
        for path in ROOT.glob(pattern):
            with contextlib.suppress(OSError):
                path.unlink()


def start(engine, links, out, **cfg) -> None:
    res = engine.start({"links": links, "mode": "download", "out_folder": str(out),
                        "retries": 3, "dn_apikey": "", **cfg})
    assert res.get("ok"), res


def wait_until(predicate, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.01)
    return True


def press_stop(engine) -> float:
    """Stop the run; return how long it took to end, or the 5 s budget."""
    started = time.monotonic()
    assert engine.stop() == {"ok": True}
    wait_until(lambda: not engine._get("_running"))
    return time.monotonic() - started


def statuses(engine) -> list[str]:
    with engine._lock:
        return [rec.status for rec in engine._tracked.values()]


def test_stop_cancels_extractions_on_a_page_and_waiting_for_one(chrome, tmp_path):
    engine = moon_engine.Engine()
    start(engine, DN, tmp_path, workers=32, dn_pages=8, dl_streams=48)
    assert wait_until(lambda: chrome.pages_open == 8
                      and statuses(engine).count("extracting") == 32)

    took = press_stop(engine)

    assert not engine._get("_running"), "the run is still stopping"
    assert took < 3
    snap = engine.snapshot()
    assert snap["state"] == "done"
    assert chrome.pages_open == 0
    assert chrome.process.terminated and not chrome.browser.connected
    assert statuses(engine).count("stopped") == 32
    # A link Stop interrupted is left for the next run, not reported as failed.
    assert snap["metrics"]["fail"] == 0
    assert not (ROOT / "failed_links.txt").exists()

    # A new session starts, gets a Chrome and its pages again, and stops again.
    start(engine, DN, tmp_path, workers=32, dn_pages=8, dl_streams=48)
    assert wait_until(lambda: chrome.pages_open == 8)
    assert press_stop(engine) < 3
    assert not engine._get("_running")


def test_stop_during_the_chrome_launch_still_closes_chrome(chrome, tmp_path):
    chrome.hang_launch = True
    engine = moon_engine.Engine()
    start(engine, DN[:4], tmp_path, workers=4, dn_pages=8, dl_streams=48)
    assert chrome.launched.wait(5)

    took = press_stop(engine)

    assert not engine._get("_running"), "the run is still stopping"
    assert took < 3
    assert chrome.process.terminated
    assert moon_extract._CHROME_PROC is None
    assert statuses(engine).count("stopped") == 4


def test_stop_starts_no_download_queued_behind_the_stream_limit(
    browser_calls, monkeypatch, tmp_path
):
    started = []

    async def fake_download(proxy_url, cookies, dest, rec, bytes_acc, kill_evt,
                            kills_so_far, telem=None, on_event=None, fatal_control=None):
        started.append(dest)
        pathlib.Path(dest + ".tmp").write_bytes(b"partial")
        await kill_evt.wait()
        return False, "stall_killed", 7

    monkeypatch.setattr(moon_engine, "download_file", fake_download)
    engine = moon_engine.Engine()
    try:
        start(engine, FF, tmp_path, workers=2, dl_streams=2)
        assert wait_until(lambda: len(started) == 2
                          and engine.snapshot()["metrics"]["extract_done"] == len(FF))

        took = press_stop(engine)

        assert not engine._get("_running"), "the run is still downloading"
        assert took < 3
        assert len(started) == 2
        assert statuses(engine).count("stopped") == len(FF)
        # What Stop interrupted stays on disk for the next run to resume.
        assert len(list(tmp_path.glob("*.tmp"))) == 2
    finally:
        for pattern in ("moontech_*.log", "moontech_*.json"):
            for path in ROOT.glob(pattern):
                with contextlib.suppress(OSError):
                    path.unlink()


def test_a_lane_permit_goes_back_to_the_pool_it_came_from(chrome):
    async def scenario():
        browser, _shared = await moon_extract.open_browser(None, [])
        async with moon_extract.acquire_lane(browser):
            await moon_extract.shutdown_chrome()    # Stop, with this page open

    asyncio.run(scenario())
