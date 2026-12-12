"""Regression: the GUI's LOG panel shows what the captcha step asks of the person.

Two messages from dn_solve_turnstile() are for whoever runs the batch: in a shown
Chrome, the prompt to tick the Turnstile box; in a hidden one, the hint to switch
on Show Chrome and run the link again. v4.5 printed both to the console only. The
GUI has no console, so a link there failed with nothing to say why. The engine
now puts both in the LOG panel, and the console still prints them for the CLI.
"""
from __future__ import annotations

import asyncio
import contextlib
import pathlib
import time

import pytest

import moon_engine
import moon_extract

ROOT = pathlib.Path(__file__).resolve().parents[1]
HINT = "switch on 'Show Chrome' (MOON_SHOW_CHROME=1) and run the link again"
PROMPT = "Tick the 'Verify you are human' checkbox in the browser window"


@pytest.fixture
def unsolvable_turnstile(monkeypatch):
    async def nothing_on_the_page(page, js, arg=None, default=None, tries=4):
        await asyncio.sleep(0.02)
        return default

    async def no_click(page):
        return ""

    monkeypatch.setattr(moon_extract, "_dn_eval", nothing_on_the_page)
    monkeypatch.setattr(moon_extract, "_dn_click_turnstile", no_click)
    monkeypatch.setattr(moon_extract, "DN_CAPTCHA_AUTO_TIMEOUT", 0.01)
    # start() pushes the GUI's settings into moon_extract: put them back afterwards.
    for name in ("DN_LANES", "CHROME_PATH", "DN_API_KEY", "DN_MANUAL_CAPTCHA_TIMEOUT",
                 "DN_HEADLESS", "SHOW_CHROME"):
        monkeypatch.setattr(moon_extract, name, getattr(moon_extract, name))
    yield
    for pattern in ("moontech_*.log", "moontech_*.json", "moon_log_*.txt",
                    "moon_log_*.json", "failed_links.txt"):
        for path in ROOT.glob(pattern):
            with contextlib.suppress(OSError):
                path.unlink()


def run_a_link_that_needs_a_tick(monkeypatch, tmp_path, *, show: bool):
    """One GUI run whose only link meets a Turnstile nobody ticks; returns the engine."""
    async def extract(url, get_browser=None):
        # start() set the GUI's captcha wait (30 s at least); a shown window waits that long.
        moon_extract.DN_MANUAL_CAPTCHA_TIMEOUT = 0.05
        await moon_extract.dn_solve_turnstile(object(), False)
        return None

    monkeypatch.setattr(moon_engine, "extract_fuckingfast", extract)
    engine = moon_engine.Engine()
    res = engine.start({"links": ["https://fuckingfast.co/abc123#pack.part01.rar"],
                        "mode": "download", "out_folder": str(tmp_path), "workers": 2,
                        "retries": 0, "dn_apikey": "", "dn_show_chrome": show})
    assert res.get("ok"), res
    deadline = time.monotonic() + 10
    while engine._get("_running"):
        assert time.monotonic() < deadline, "the run did not end"
        time.sleep(0.01)
    return engine


def test_a_hidden_chrome_says_in_the_log_how_to_tick_the_captcha(
    unsolvable_turnstile, monkeypatch, tmp_path, capsys
):
    log = run_a_link_that_needs_a_tick(monkeypatch, tmp_path, show=False).snapshot(0)["log"]

    assert [tag for line, tag in log if HINT in line] == ["warn"]
    assert not any(PROMPT in line for line, _tag in log)
    assert HINT in capsys.readouterr().out


def test_a_shown_chrome_asks_in_the_log_for_the_tick(
    unsolvable_turnstile, monkeypatch, tmp_path, capsys
):
    log = run_a_link_that_needs_a_tick(monkeypatch, tmp_path, show=True).snapshot(0)["log"]

    assert [tag for line, tag in log if PROMPT in line] == ["warn"]
    assert not any(HINT in line for line, _tag in log)
    assert PROMPT in capsys.readouterr().out


def test_once_the_run_is_over_only_the_console_is_told(
    unsolvable_turnstile, monkeypatch, tmp_path, capsys
):
    engine = run_a_link_that_needs_a_tick(monkeypatch, tmp_path, show=False)
    capsys.readouterr()

    # A CLI-style call after the GUI run: the finished run's log stays as it was.
    moon_extract.SHOW_CHROME = False
    assert asyncio.run(moon_extract.dn_solve_turnstile(object(), False)) is False

    assert HINT in capsys.readouterr().out
    assert sum(HINT in line for line, _tag in engine.snapshot(0)["log"]) == 1
