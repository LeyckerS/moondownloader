"""Test: every "GB" readout in the GUI divides bytes by the same (decimal) unit.

Regression test for #173. `web/app.js` labelled the byte counter "GB" in three
places, but two of them divided by 2 ** 30 (GiB) and the phase line divided by
1e9 (GB). The CLI prints the same counter as decimal GB (moon_cli.py divides by
1e9), so the GUI disagreed with both the CLI and its own phase line.

The check reads the source of web/app.js and looks at every line that converts
`bytes_total` into a GB value. None of them may divide by 2 ** 30.
"""
from __future__ import annotations

import pathlib
import re

APP_JS = pathlib.Path(__file__).resolve().parent.parent / "web" / "app.js"


def test_gui_gb_readouts_all_use_decimal_gigabytes():
    lines = APP_JS.read_text(encoding="utf-8").splitlines()
    conversions = [
        (number, line.strip())
        for number, line in enumerate(lines, start=1)
        if "bytes_total" in line and re.search(r"/\s*(1e9|2\s*\*\*\s*30)\b", line)
    ]

    assert conversions, "no bytes_total -> GB conversion found; this test needs updating"
    for number, line in conversions:
        assert "2 ** 30" not in line, (
            f"web/app.js:{number} divides bytes by 2 ** 30 (GiB), "
            f"but the readout is labelled GB: {line}"
        )
