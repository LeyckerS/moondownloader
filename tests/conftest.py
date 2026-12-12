"""Shared pytest fixtures for no-Chrome regression tests."""
from __future__ import annotations

import asyncio
import pathlib
import sys
import types

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import moon_cli  # noqa: E402
import moon_engine  # noqa: E402
import moon_extract  # noqa: E402


@pytest.fixture
def browser_calls(monkeypatch):
    calls = {"playwright": 0, "open_browser": 0, "close_browser": 0, "shutdown_chrome": 0}

    async def fake_ff(url, get_browser=None):
        await asyncio.sleep(0.01)
        # fuckingfast is handed the getter, never a live browser: since the
        # captcha fallback landed it may need a window, but only after /go has
        # actually refused the HTTP path. Being given a browser here would mean
        # the dispatcher opened one up front again.
        if get_browser is not None and not callable(get_browser):
            raise AssertionError("extract_fuckingfast got a browser, not a getter")
        return url.replace("fuckingfast.co", "dl.fuckingfast.co") + "?fake"

    async def fake_dn(browser, url):
        await asyncio.sleep(0.01)
        if browser is None:
            raise AssertionError("extract_datanodes got no browser")
        return url + "?fake", "", None

    async def fake_download(*a, **kw):
        await asyncio.sleep(0.01)
        return True, "", 1024

    async def fake_start_playwright():
        calls["playwright"] += 1
        return object()

    async def fake_open_browser(pw, args, headless=None):
        calls["open_browser"] += 1
        return object(), True

    async def fake_close_browser(browser, shared=None):
        calls["close_browser"] += 1

    async def fake_shutdown_chrome():
        calls["shutdown_chrome"] += 1

    monkeypatch.setattr(moon_extract, "_start_playwright", fake_start_playwright)
    monkeypatch.setattr(moon_extract, "open_browser", fake_open_browser)
    monkeypatch.setattr(moon_extract, "close_browser", fake_close_browser)
    monkeypatch.setattr(moon_extract, "shutdown_chrome", fake_shutdown_chrome)

    for host in (moon_engine, moon_cli):
        # Every stub in this loop must cover both moon_engine and moon_cli.
        # Break that and the engine keeps the real function — it will actually
        # try to make network requests, because monkeypatch never replaced its
        # download_file. See #160: the loop is the only place any of this
        # happens, precisely so one of them cannot be left out again.
        monkeypatch.setattr(host, "extract_fuckingfast", fake_ff)
        monkeypatch.setattr(host, "extract_datanodes", fake_dn)
        monkeypatch.setattr(host, "close_ff_session", lambda: asyncio.sleep(0))
        monkeypatch.setattr(host, "download_file", fake_download)

    return calls


@pytest.fixture
def playwright_error(monkeypatch):
    """Playwright's Error class, for tests that drive moon_extract's page code.

    moon_extract imports Playwright's error classes inside the functions under
    test, and the no-chrome CI job installs no Playwright, so a stand-in module
    takes its place there. Where Playwright is installed, the real classes are used.
    """
    try:
        from playwright.async_api import Error
    except ImportError:
        api = types.ModuleType("playwright.async_api")
        api.Error = type("Error", (Exception,), {})
        api.TimeoutError = type("TimeoutError", (api.Error,), {})
        package = types.ModuleType("playwright")
        package.__path__ = []
        package.async_api = api
        monkeypatch.setitem(sys.modules, "playwright", package)
        monkeypatch.setitem(sys.modules, "playwright.async_api", api)
        Error = api.Error
    return Error
