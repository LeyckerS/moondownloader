"""Regression: a Chrome that open_browser() gives up on is closed, not left behind.

open_browser() starts Chrome with a debugging port and waits up to 30 s for it to
answer. When it never does, or the CDP attach fails, it falls back to Playwright's
Chromium. v4.5 left the Chrome it had started running behind that fallback: the
run's teardown closes only the Chromium it was handed, so the spawned Chrome
outlived the run and kept the dedicated profile locked.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

import moon_extract


class ChromeProcess:
    def __init__(self):
        self.terminated = False

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.terminated = True

    def wait(self, timeout=None):
        return 0


@pytest.fixture
def launch(monkeypatch):
    """open_browser() over a stub Chrome launch; returns the pieces to steer it."""
    state = SimpleNamespace(process=ChromeProcess(), answers=False, attach_error=None,
                            chromium=[])

    async def spawn(exe, port, profile, headless):
        moon_extract._CHROME_PROC = state.process
        return state.answers

    async def connect_over_cdp(endpoint):
        raise state.attach_error

    async def launch_chromium(**kw):
        state.chromium.append(object())
        return state.chromium[-1]

    for name, value in (
        ("USE_REAL_CHROME", True), ("_CDP_BROWSER", None), ("_CHROME_PROC", None),
        ("_PW_INSTANCE", None), ("_LAST_LAUNCH_ARGS", []),
        ("_BROWSER_LOCK", asyncio.Lock()), ("DN_HEADLESS", moon_extract.DN_HEADLESS),
    ):
        monkeypatch.setattr(moon_extract, name, value)
    monkeypatch.setattr(moon_extract, "find_chrome", lambda: "chrome.exe")
    monkeypatch.setattr(moon_extract, "_cdp_alive", lambda port: None)
    monkeypatch.setattr(moon_extract, "_spawn_chrome", spawn)
    state.pw = SimpleNamespace(chromium=SimpleNamespace(connect_over_cdp=connect_over_cdp,
                                                        launch=launch_chromium))
    return state


def test_a_chrome_that_never_answers_is_closed_before_the_fallback(launch):
    browser, shared = asyncio.run(moon_extract.open_browser(launch.pw, []))

    assert (browser, shared) == (launch.chromium[0], False)
    assert launch.process.terminated
    assert moon_extract._CHROME_PROC is None


def test_a_chrome_the_attach_cannot_reach_is_closed_before_the_fallback(
    launch, playwright_error
):
    launch.answers = True
    launch.attach_error = playwright_error("connect ECONNREFUSED 127.0.0.1:9222")

    browser, shared = asyncio.run(moon_extract.open_browser(launch.pw, []))

    assert (browser, shared) == (launch.chromium[0], False)
    assert launch.process.terminated
    assert moon_extract._CHROME_PROC is None
