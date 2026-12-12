"""Regression: the Start/Stop button does nothing while the run is stopping.

Between Stop and the end of the run the button reads "Closing…". v4.5 left it
live: a click there, or Ctrl+Enter, fell through to start(), which got "already
running" back from the engine, showed it as a toast and set the GUI to idle until
the next snapshot. The button is disabled while stopping now, a click that still
gets through never reaches start(), and a snapshot the engine answered before it
saw Stop no longer turns "Closing…" back into "Stop".

web/app.js runs in a browser, so this reads its source, as test_show_chrome.py
and test_gui_gb_units.py do.
"""
from __future__ import annotations

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
APP = (ROOT / "web" / "app.js").read_text(encoding="utf-8")


def body(head: str) -> str:
    """The brace-balanced block that opens at the end of head."""
    start = APP.index(head) + len(head) - 1
    assert APP[start] == "{", head
    depth = 0
    for i in range(start, len(APP)):
        depth += {"{": 1, "}": -1}.get(APP[i], 0)
        if depth == 0:
            return APP[start:i + 1]
    raise AssertionError(f"no closing brace for {head!r}")


def test_the_button_is_disabled_while_the_run_is_stopping():
    run_state = body("function setRunState(state) {")
    assert re.search(r'\bb\.disabled\s*=\s*state\s*===\s*"stopping"', run_state), run_state


def test_a_click_while_stopping_never_reaches_start():
    click = body('$("#btnStart").addEventListener("click", async () => {')
    guard = re.search(r'if\s*\(ui\.runState\s*===\s*"stopping"\)\s*return;', click)
    assert guard, click
    # Before anything a Start click does: emptying the LOG panel, then start().
    assert guard.start() < click.index('$("#log").textContent = ""')
    assert guard.start() < click.index("bridge.api.start(")


def test_a_snapshot_from_before_stop_does_not_relabel_the_button():
    poll = body("async function poll() {")
    end = poll.index("setRunState(snap.state)")
    condition = poll[poll.rindex("if (", 0, end):end]
    assert re.search(r'ui\.runState\s*===\s*"stopping"\s*&&\s*snap\.state\s*===\s*"running"',
                     condition), condition
