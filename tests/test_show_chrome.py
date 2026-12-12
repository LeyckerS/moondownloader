"""Tests for the Show Chrome option: hidden (off-screen) by default, shown on request.

datanodes cannot run headless -- Turnstile hands a headless build no token -- so a
hidden Chrome is an ordinary window parked outside every monitor. What is under
test is the plumbing, not the window: which flags reach the Chrome command line,
how the setting travels from the GUI (settings.json -> bridge -> Engine ->
moon_extract.configure()) and from MOON_SHOW_CHROME, and that a hidden window
does not wait for a person who cannot see it. Chrome itself is stubbed at
subprocess.Popen, so this file runs in the no-chrome job like the rest.
"""
from __future__ import annotations

import asyncio
import json
import os
import pathlib
import re
import subprocess
import sys

import pytest

import moon_bridge
import moon_engine
import moon_extract

ROOT = pathlib.Path(__file__).resolve().parents[1]
INDEX = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
APP = (ROOT / "web" / "app.js").read_text(encoding="utf-8")


class _FakeProc:
    pid = 4242

    def poll(self):
        return None


def spawn_args(monkeypatch, tmp_path, *, show: bool, headless: bool = False) -> list[str]:
    """The command line _spawn_chrome() would hand to Popen, with Chrome stubbed out."""
    seen: list[list[str]] = []

    def fake_popen(args, **kw):
        seen.append(list(args))
        return _FakeProc()

    monkeypatch.setattr(moon_extract, "SHOW_CHROME", show)
    monkeypatch.setattr(moon_extract, "_CHROME_PROC", None)
    monkeypatch.setattr(moon_extract.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(moon_extract, "_cdp_alive", lambda port: "ws://stub")
    ok = asyncio.run(moon_extract._spawn_chrome("chrome.exe", 9333, str(tmp_path), headless))
    assert ok and len(seen) == 1
    return seen[0]


# ── the launch ───────────────────────────────────────────────────────────────

def test_hidden_is_the_default_without_the_variable():
    proc = subprocess.run(
        [sys.executable, "-c", "import moon_extract as m; print(m.SHOW_CHROME)"],
        cwd=str(ROOT), env={k: v for k, v in os.environ.items() if k != "MOON_SHOW_CHROME"},
        capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr[-800:]
    assert proc.stdout.strip() == "False"


def test_moon_show_chrome_reads_like_moon_debug():
    """One child process, one import per value: what a fresh interpreter computes."""
    values = ["1", "true", "yes", "on", "ON", "0", "", "  ", "no", "off", "false"]
    probe = (
        "import importlib, json, os, sys\n"
        "import moon_extract as m\n"
        "out = []\n"
        "for v in json.loads(sys.argv[1]):\n"
        "    os.environ['MOON_SHOW_CHROME'] = v\n"
        "    out.append(importlib.reload(m).SHOW_CHROME)\n"
        "print(json.dumps(out))\n"
    )
    proc = subprocess.run([sys.executable, "-c", probe, json.dumps(values)], cwd=str(ROOT),
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr[-800:]
    got = dict(zip(values, json.loads(proc.stdout.strip().splitlines()[-1])))
    assert got == {"1": True, "true": True, "yes": True, "on": True, "ON": True,
                   "0": False, "": False, "  ": False, "no": False, "off": False,
                   "false": False}


def test_hidden_launch_parks_the_window_off_screen(monkeypatch, tmp_path):
    args = spawn_args(monkeypatch, tmp_path, show=False)
    for flag in moon_extract.HIDDEN_WINDOW_ARGS:
        assert flag in args
    assert "--window-position=-32000,-32000" in args
    assert not any(a.startswith("--headless") for a in args)


def test_shown_launch_is_the_launch_as_it_was(monkeypatch, tmp_path):
    hidden = spawn_args(monkeypatch, tmp_path / "a", show=False)
    shown = spawn_args(monkeypatch, tmp_path / "b", show=True)
    assert not any(a.startswith("--window-position") for a in shown)
    assert not set(moon_extract.HIDDEN_WINDOW_ARGS) & set(shown)
    # Nothing else differs between the two modes but the profile path.
    strip = lambda args: [a for a in args if not a.startswith("--user-data-dir=")]  # noqa: E731
    assert [a for a in strip(hidden) if a not in moon_extract.HIDDEN_WINDOW_ARGS] == strip(shown)


def test_headless_wins_over_the_window_placement(monkeypatch, tmp_path):
    args = spawn_args(monkeypatch, tmp_path, show=False, headless=True)
    assert "--headless=new" in args
    assert not set(moon_extract.HIDDEN_WINDOW_ARGS) & set(args)


def test_only_a_hidden_launch_switches_translation_offers_off(monkeypatch, tmp_path):
    spawn_args(monkeypatch, tmp_path / "hidden", show=False)
    spawn_args(monkeypatch, tmp_path / "shown", show=True)
    prefs = json.loads((tmp_path / "hidden" / "Default" / "Preferences").read_text("utf-8"))
    assert prefs == {"translate": {"enabled": False}}
    assert not (tmp_path / "shown" / "Default" / "Preferences").exists()


@pytest.mark.parametrize("show,headless,placed", [(False, False, True), (True, False, False),
                                                  (False, True, False)])
def test_the_playwright_fallback_gets_the_same_placement(monkeypatch, show, headless, placed):
    monkeypatch.setattr(moon_extract, "SHOW_CHROME", show)
    monkeypatch.setattr(moon_extract, "DN_HEADLESS", moon_extract.DN_HEADLESS)
    kw = moon_extract.dn_launch_kwargs(["--no-sandbox"], headless)
    assert kw["headless"] is headless
    assert all((flag in kw["args"]) is placed for flag in moon_extract.HIDDEN_WINDOW_ARGS)


# ── the translate preference ─────────────────────────────────────────────────

def _prefs_path(profile: pathlib.Path) -> pathlib.Path:
    return profile / "Default" / "Preferences"


def test_translate_preference_merges_into_an_existing_profile(tmp_path):
    path = _prefs_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"profile": {"exit_type": "Crashed"},
                                "translate": {"blocked_languages": ["it"]}}), "utf-8")
    moon_extract._no_translate_offers(str(tmp_path))
    assert json.loads(path.read_text("utf-8")) == {
        "profile": {"exit_type": "Crashed"},
        "translate": {"blocked_languages": ["it"], "enabled": False}}
    assert not list(path.parent.glob("*.moon-tmp"))


def test_translate_preference_leaves_a_file_already_set_alone(tmp_path):
    path = _prefs_path(tmp_path)
    path.parent.mkdir(parents=True)
    raw = '{"translate":   {"enabled": false}}'
    path.write_text(raw, "utf-8")
    moon_extract._no_translate_offers(str(tmp_path))
    assert path.read_text("utf-8") == raw


@pytest.mark.parametrize("raw", ["{not json", "[]", '{"translate": "on"}'])
def test_translate_preference_never_rewrites_what_it_cannot_read(tmp_path, raw):
    path = _prefs_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text(raw, "utf-8")
    moon_extract._no_translate_offers(str(tmp_path))
    assert path.read_text("utf-8") == raw


# ── configure(), the Engine and the GUI host ─────────────────────────────────

def test_configure_applies_and_reports_show_chrome(monkeypatch):
    monkeypatch.setattr(moon_extract, "SHOW_CHROME", False)
    assert moon_extract.configure(show_chrome=True)["show_chrome"] is True
    assert moon_extract.SHOW_CHROME is True
    assert moon_extract.configure()["show_chrome"] is True, "an omitted value is left alone"
    assert moon_extract.configure(show_chrome=False)["show_chrome"] is False


def test_engine_defaults_to_hidden(monkeypatch):
    monkeypatch.setattr(moon_extract, "SHOW_CHROME", False)
    assert moon_engine.Engine()._cfg["dn_show_chrome"] is False


@pytest.mark.parametrize("junk", ["true", "false", 1, 0, None, [], {}])
def test_engine_takes_only_a_real_boolean(monkeypatch, junk):
    monkeypatch.setattr(moon_extract, "SHOW_CHROME", False)
    engine = moon_engine.Engine()
    assert engine.apply_cfg({"dn_show_chrome": True})["dn_show_chrome"] is True
    assert engine.apply_cfg({"dn_show_chrome": junk})["dn_show_chrome"] is True
    assert engine.apply_cfg({"dn_show_chrome": False})["dn_show_chrome"] is False
    assert engine.apply_cfg({"dn_show_chrome": junk})["dn_show_chrome"] is False


@pytest.mark.parametrize("show,banner", [(True, "window shown"), (False, "window hidden")])
def test_engine_start_hands_the_switch_to_the_extraction_layer(monkeypatch, tmp_path, show, banner):
    seen: dict = {}

    def fake_configure(**kw):
        seen.update(kw)
        return {"lanes": 1, "chrome": "chrome.exe", "api_key": False, "captcha_wait": 30,
                "headless": False, "show_chrome": kw["show_chrome"], "curl_cffi": True}

    monkeypatch.setattr(moon_engine._moon_extract, "configure", fake_configure)
    monkeypatch.setattr(moon_engine.Engine, "_guarded_run", lambda self, *a: None)
    engine = moon_engine.Engine()
    res = engine.start({"links": ["https://datanodes.to/abcdefgh1234"],
                        "out_folder": str(tmp_path), "dn_show_chrome": show})
    assert res.get("ok"), res
    assert seen["show_chrome"] is show
    assert any(line.startswith("   chrome: ") and line.endswith(banner)
               for line, _tag in engine._log_ring)


class _FakeEngine:
    _cfg = {"out_folder": "D:\\dl", "dn_chrome": "", "dn_apikey": "", "dn_show_chrome": False}


def test_settings_json_keeps_the_switch(monkeypatch, tmp_path):
    monkeypatch.setattr(moon_bridge, "HERE", tmp_path)
    monkeypatch.setattr(moon_bridge, "SETTINGS", tmp_path / "settings.json")
    assert "dn_show_chrome" in moon_bridge.SETTINGS_KEYS
    api = moon_bridge.Api(_FakeEngine())
    assert api.hello()["settings"]["dn_show_chrome"] is False, "no file: the engine's default"
    api.settings_save({"dn_show_chrome": True, "lang": "it"})
    assert api.settings_load()["dn_show_chrome"] is True
    assert api.hello()["settings"]["dn_show_chrome"] is True


# ── the GUI ──────────────────────────────────────────────────────────────────

def test_the_switch_sits_in_the_datanodes_panel_and_starts_off():
    start = INDEX.index("<h2><i class=\"dot-teal\"></i>datanodes.to</h2>")
    end = INDEX.index("fuckingfast.co</h2>")
    panel = INDEX[start:end]
    tag = panel[panel.index('<input type="checkbox" id="showChrome"'):]
    tag = tag[:tag.index(">") + 1]
    assert 'role="switch"' in tag
    assert "checked" not in tag, "Chrome must start hidden"
    for key in ("show_chrome", "show_chrome_hint", "show_chrome_note"):
        assert f'data-i18n="{key}"' in panel


def test_the_switch_is_read_saved_and_restored():
    assert 'dn_show_chrome: $("#showChrome").checked' in APP
    assert '$("#showChrome").checked = cfg.dn_show_chrome === true' in APP
    assert '$("#showChrome").addEventListener("change", scheduleSettingsSave)' in APP


@pytest.mark.parametrize("key", ["show_chrome", "show_chrome_hint", "show_chrome_note"])
def test_the_switch_is_labelled_in_every_language(key):
    labels = re.findall(rf"(?<![\w]){key}:", APP)
    assert len(labels) == 2, "one label per language, English and Italian"


# ── a hidden window has nobody to tick the captcha ───────────────────────────

def _solve_unsolvable_turnstile(monkeypatch, *, show: bool) -> bool:
    async def nothing_on_the_page(page, js, arg=None, default=None, tries=4):
        # Slower than the auto-click budget below, so the first pass already
        # reaches the hand-over branch inside the loop.
        await asyncio.sleep(0.02)
        return default

    async def no_click(page):
        return ""

    monkeypatch.setattr(moon_extract, "SHOW_CHROME", show)
    monkeypatch.setattr(moon_extract, "_dn_eval", nothing_on_the_page)
    monkeypatch.setattr(moon_extract, "_dn_click_turnstile", no_click)
    monkeypatch.setattr(moon_extract, "DN_CAPTCHA_AUTO_TIMEOUT", 0.01)
    monkeypatch.setattr(moon_extract, "DN_MANUAL_CAPTCHA_TIMEOUT", 1.0)
    return asyncio.run(moon_extract.dn_solve_turnstile(object(), False))


def test_hidden_window_stops_after_the_auto_clicks_and_says_how_to_show_it(monkeypatch, capsys):
    assert _solve_unsolvable_turnstile(monkeypatch, show=False) is False
    out = capsys.readouterr().out
    assert "MOON_SHOW_CHROME=1" in out
    assert "Tick the" not in out


def test_shown_window_still_waits_for_a_manual_tick(monkeypatch, capsys):
    assert _solve_unsolvable_turnstile(monkeypatch, show=True) is False
    out = capsys.readouterr().out
    assert "Tick the 'Verify you are human' checkbox" in out
    assert "MOON_SHOW_CHROME=1" not in out
