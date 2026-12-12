"""Regression: an extraction notices at once that Chrome died under it.

A crash, or someone closing Chrome mid-run, closes every page at once: Playwright
fails the next call on each with "Target page, context or browser has been
closed", within 0.06 s of chrome.exe going away (measured with Playwright 1.63
and a CDP-attached Chrome 159). v4.5's _dn_eval() read that as a page not ready
yet and returned its default, so the step-1 gate, Turnstile and step-2 loops
polled the dead page until their budgets ran out: 30 s, 45 s plus the captcha
wait, 7 minutes. A page gone now ends the extraction there, and the link's own
retry runs it again on a fresh Chrome.

That retry has to find the fresh Chrome. BrowserGate hands every extractor the
handle it first got, and ensure_live_browser() respawned Chrome only for the
current handle: an extractor that came while another was respawning got its dead
handle back and failed again, and after one respawn nothing respawned Chrome a
second time. The fuckingfast browser step never respawned it at all.

Chrome is stubbed at the Playwright boundary.
"""
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

import moon_extract

DN_URL = "https://datanodes.to/abcd1234/pack.part01.rar"
FF_URL = "https://fuckingfast.co/abc123#pack.part01.rar"
DL_URL = "https://dl.fuckingfast.co/dl/abc123"
GONE = "Page.evaluate: Target page, context or browser has been closed"


class DatanodesPage:
    """A datanodes page that stays in one phase of the flow until Chrome dies."""

    def __init__(self, phase: str, error):
        self.phase = phase
        self.error = error
        self.closed = False
        self.reached = asyncio.Event()
        self.main_frame = object()

    def is_closed(self):
        return self.closed

    async def evaluate(self, js, arg=None):
        await asyncio.sleep(0.01)
        if self.closed:
            raise self.error(GONE)
        mx = moon_extract
        if js == mx.DN_SHAPE_JS:
            return "step1" if self.phase == "gate" else "step2"
        if js == mx.DN_GATE_JS:
            self.reached.set()
            return {"present": True, "ready": False}
        if js == mx.DN_STEP2_JS:
            if self.phase == "step2":
                self.reached.set()
            # The captcha on the Turnstile page; the countdown, no button yet, on step 2.
            return {"adblock": False, "hardFail": False, "solved": False,
                    "captcha": self.phase == "turnstile", "controls": []}
        if js == mx.DN_TOKEN_JS:
            self.reached.set()
            return 0
        if js in (mx.DN_DEAD_JS, mx.DN_HARD_FAIL_JS):
            return False
        return None

    async def goto(self, url, **kw):
        return SimpleNamespace(status=200)

    async def route(self, pattern, handler):
        pass

    def on(self, event, handler):
        pass

    async def wait_for_load_state(self, *args, **kw):
        pass

    async def close(self):
        self.closed = True


class OnePageContext:
    def __init__(self, page):
        self.page = page

    async def new_page(self):
        return self.page

    async def cookies(self):
        return []


@pytest.mark.parametrize("phase", ["gate", "turnstile", "step2"])
def test_an_extraction_ends_as_soon_as_chrome_dies_under_it(
    monkeypatch, playwright_error, phase
):
    for budget in ("DN_STEP1_GATE_TIMEOUT", "DN_MANUAL_CAPTCHA_TIMEOUT",
                   "DN_CAPTCHA_AUTO_TIMEOUT", "DN_STEP2_TIMEOUT"):
        monkeypatch.setattr(moon_extract, budget, 60.0)
    monkeypatch.setattr(moon_extract, "SHOW_CHROME", False)

    async def scenario():
        page = DatanodesPage(phase, playwright_error)
        flow = asyncio.ensure_future(moon_extract._extract_datanodes_on_context(
            OnePageContext(page), DN_URL, False))
        await asyncio.wait_for(page.reached.wait(), 5)
        page.closed = True                      # chrome.exe is gone
        started = time.monotonic()
        try:
            await asyncio.wait_for(flow, 5)
        except asyncio.TimeoutError:
            raise AssertionError("still polling the page 5 s after Chrome died") from None
        except moon_extract.PageGone:
            return time.monotonic() - started
        raise AssertionError("the extraction carried on without its page")

    assert asyncio.run(scenario()) < 2


# ── the retry finds a fresh Chrome ────────────────────────────────────────────

class ChromeProcess:
    def terminate(self):
        pass

    def kill(self):
        pass

    def wait(self, timeout=None):
        return 0


class Browser:
    """A CDP-attached Chrome. A dead one has no contexts and refuses new ones."""

    def __init__(self, error, page_factory):
        self.error = error
        self.connected = True
        self.context = SimpleNamespace(new_page=self._new_page, close=self._noop)
        self.page_factory = page_factory
        self.pages = 0

    @property
    def contexts(self):
        return [self.context] if self.connected else []

    def is_connected(self):
        return self.connected

    async def _new_page(self):
        if not self.connected:
            raise self.error("BrowserContext.new_page: " + GONE.split(": ", 1)[1])
        self.pages += 1
        return self.page_factory()

    async def _noop(self):
        pass

    async def new_context(self, **kw):
        raise self.error("Browser.new_context: " + GONE.split(": ", 1)[1])

    async def close(self):
        self.connected = False


class FuckingfastPage:
    """A fuckingfast page whose download button answers with the file's URL."""

    def __init__(self):
        self.handlers = {}
        self.closed = False

    def on(self, event, handler):
        self.handlers[event] = handler

    async def route(self, pattern, handler):
        pass

    async def goto(self, url, **kw):
        return SimpleNamespace(status=200)

    def is_closed(self):
        return self.closed

    async def evaluate(self, js, arg=None):
        if js == moon_extract.FF_READY_JS:
            return True
        if js == moon_extract.FF_CLICK_JS:
            answer = SimpleNamespace(url=f"{moon_extract.FF_HOST}/f/abc123/go",
                                     headers={"hx-redirect": DL_URL})
            asyncio.ensure_future(self.handlers["response"](answer))
            return True
        return None

    async def close(self):
        self.closed = True


@pytest.fixture
def chrome(monkeypatch, playwright_error):
    """Real open_browser(), ensure_live_browser() and lane pool over a stub Chrome."""
    attached: list[Browser] = []

    async def spawn(exe, port, profile, headless):
        await asyncio.sleep(0.2)                # Chrome takes a moment to answer
        moon_extract._CHROME_PROC = ChromeProcess()
        return True

    async def connect_over_cdp(endpoint):
        browser = Browser(playwright_error, FuckingfastPage)
        attached.append(browser)
        return browser

    async def no_fallback(**kw):
        raise AssertionError("fell back to Playwright's Chromium")

    for name, value in (
        ("USE_REAL_CHROME", True), ("_CDP_BROWSER", None), ("_CHROME_PROC", None),
        ("_PW_INSTANCE", None), ("_LAST_LAUNCH_ARGS", []), ("_lanes", []),
        ("_lane_queue", None), ("_lanes_lock", asyncio.Lock()),
        ("_BROWSER_LOCK", asyncio.Lock()),
    ):
        monkeypatch.setattr(moon_extract, name, value)
    monkeypatch.setattr(moon_extract, "find_chrome", lambda: "chrome.exe")
    monkeypatch.setattr(moon_extract, "_cdp_alive", lambda port: None)
    monkeypatch.setattr(moon_extract, "_spawn_chrome", spawn)
    pw = SimpleNamespace(chromium=SimpleNamespace(connect_over_cdp=connect_over_cdp,
                                                  launch=no_fallback))
    return SimpleNamespace(pw=pw, attached=attached)


def test_extractors_holding_the_dead_chrome_get_the_respawned_one(chrome):
    async def scenario():
        first, shared = await moon_extract.open_browser(chrome.pw, [])
        assert shared
        first.connected = False                 # Chrome crashed
        # Every extraction retries with the handle BrowserGate gave it at the start.
        retried = await asyncio.gather(*(moon_extract.ensure_live_browser(first)
                                         for _ in range(3)))
        second = chrome.attached[-1]
        second.connected = False                # and crashed again later on
        again = await moon_extract.ensure_live_browser(first)
        return retried, again

    retried, again = asyncio.run(scenario())
    second = chrome.attached[1]
    assert retried == [second, second, second], "a retry got the dead Chrome back"
    assert len(chrome.attached) == 3, "the second crash was not respawned"
    assert again is chrome.attached[2] and again.is_connected()


def test_the_fuckingfast_browser_step_reaches_a_respawned_chrome(chrome):
    async def scenario():
        first, _ = await moon_extract.open_browser(chrome.pw, [])
        async with moon_extract.acquire_lane(first):
            pass                                # the lane pool now runs on the first Chrome
        first.connected = False                 # Chrome crashed

        async def gate_get():
            return first                        # BrowserGate keeps the handle it first got

        return await asyncio.wait_for(
            moon_extract._ff_browser_extract(gate_get, FF_URL, "abc123"), 5)

    assert asyncio.run(scenario()) == DL_URL
    first, second = chrome.attached
    assert second.pages == 1
