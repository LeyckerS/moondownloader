"""Regression: Completed counts the files that finished, not the ones Stop interrupted.

v4.5 counted every download Stop interrupted as completed. With 33 downloads in
flight and none finished, the GUI read "Completed 33/76" next to "0 ok", and its
"files remaining" fell by the same 33. A download Stop interrupts reads "stopped":
its .tmp stays on disk and the next run resumes it, so it is still a file remaining.
"""
from __future__ import annotations

import contextlib
import pathlib
import time

import moon_engine

ROOT = pathlib.Path(__file__).resolve().parents[1]
NAMES = ("done1.bin", "done2.bin", "broken3.bin", "busy4.bin", "busy5.bin", "busy6.bin")
LINKS = [f"https://fuckingfast.co/x{n}/{name}" for n, name in enumerate(NAMES, 1)]


def wait_until(predicate, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.01)
    return True


def test_stop_leaves_the_downloads_it_interrupted_out_of_completed(
    browser_calls, monkeypatch, tmp_path
):
    busy = []

    async def fake_download(proxy_url, cookies, dest, rec, bytes_acc, kill_evt,
                            kills_so_far, telem=None, on_event=None, fatal_control=None):
        name = pathlib.Path(dest).name
        if name.startswith("done"):
            pathlib.Path(dest).write_bytes(b"the whole file")
            return True, "ok", 0
        if name.startswith("broken"):
            return False, "HTTP 404", 0
        busy.append(name)
        pathlib.Path(dest + ".tmp").write_bytes(b"partial")
        await kill_evt.wait()
        return False, "stall_killed", 7

    monkeypatch.setattr(moon_engine, "download_file", fake_download)
    engine = moon_engine.Engine()
    try:
        res = engine.start({"links": LINKS, "mode": "download", "out_folder": str(tmp_path),
                            "workers": 2, "dl_streams": 6, "retries": 0, "dn_apikey": ""})
        assert res.get("ok"), res
        assert wait_until(lambda: len(busy) == 3
                          and engine.snapshot()["metrics"]["dl_done"] == 3)
        before = engine.snapshot()["metrics"]
        assert (before["ok"], before["fail"], before["active"]) == (2, 1, 3)

        assert engine.stop() == {"ok": True}
        assert wait_until(lambda: not engine._get("_running"))

        after = engine.snapshot()["metrics"]
        # Completed: the two saved files and the one that failed. The GUI's
        # "files remaining" is dl_total - dl_done: the three Stop interrupted.
        assert (after["dl_done"], after["dl_total"]) == (3, 6)
        assert (after["ok"], after["fail"]) == (2, 1)
        with engine._lock:
            status = {rec.filename: rec.status for rec in engine._tracked.values()}
        assert status == {
            "done1.bin": "ok", "done2.bin": "ok", "broken3.bin": "fail",
            "busy4.bin": "stopped", "busy5.bin": "stopped", "busy6.bin": "stopped",
        }
        assert sorted(p.name for p in tmp_path.glob("*.tmp")) == [
            "busy4.bin.tmp", "busy5.bin.tmp", "busy6.bin.tmp"]
    finally:
        for pattern in ("moontech_*.log", "moontech_*.json", "moon_log_*.txt",
                        "moon_log_*.json", "failed_links.txt"):
            for path in ROOT.glob(pattern):
                with contextlib.suppress(OSError):
                    path.unlink()
