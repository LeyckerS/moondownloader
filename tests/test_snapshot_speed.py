"""Test: `Engine.snapshot()` publishes its speed as decimal MB/s, and an ETA
only when there is one.

Regression tests for #84 and #85. `snapshot()` divided the aggregate byte rate by
1_048_576 while every consumer labels it "MB/s": `web/app.js` prints it through
`fmtSpeed` and `moon_cli.py` through `_fmt_speed`, both of which scale down to
KB/s by 1024. The per-file rates beside it were already divided by 1e6, so the
aggregate line read 4.9% lower than the files it was summarising.

The ETA (#85) has its own rate, averaged over 10 s rather than the 3 s live
window, and it is None, not a number, when there is no meaningful estimate:
nothing moving yet, or two hours and more.

Nothing here sleeps. The sample timestamps are placed relative to a single
`time.monotonic()` reading and every expectation is derived from the rule

    speed_mbs  = bytes in the trailing 3.0 s / min(3.0, elapsed) / 1e6
    eta_s      = bytes left / (bytes in the trailing 10 s / min(10, elapsed))
    bytes left = file_bytes - done_bytes of every file in flight, or the average
                 known size while its size is unknown or already passed
                 + files not picked up yet * the average known size
    average    = over the files finished this run and the known sizes in flight
"""
from __future__ import annotations

import ast
import asyncio
import pathlib
import time

import pytest

import moon_engine
from moon_engine import Engine, FileRecord, RunFatalControl

MB = 1_000_000


def _engine(now: float, t0: float, sizes=(MB, MB, MB)) -> Engine:
    """An engine that has received `sizes` bytes over the last 0.2 s."""
    e = Engine()
    e._bytes_acc.extend((now - 0.1 * (len(sizes) - 1 - i), size)
                        for i, size in enumerate(sizes))
    e._t0 = now - t0
    return e


def _engine_at_2_mbs() -> Engine:
    """An engine whose 10 s ETA window holds 20 MB, so the ETA rate is 2.0 MB/s.

    Both samples sit well inside the window and the run started long ago, so
    the span is the full 10 s whatever the clock reads inside `snapshot()`.
    """
    e = Engine()
    now = time.monotonic()
    e._t0 = now - 1000.0
    e._bytes_acc.extend([(now - 5.0, 10 * MB), (now - 1.0, 10 * MB)])
    return e


def _finish(e: Engine, monkeypatch, tmp_path, sizes) -> None:
    """Finish one file per size through the engine's own `_do_dl`, as a run does.

    The transfer is stubbed to a completed one that leaves the record the way
    `download_file()` does on success: sized, and every byte done.
    """
    size_of = {f"done{i}": size for i, size in enumerate(sizes)}

    async def completed(proxy_url, cookies, dest, rec, *args, **kwargs):
        rec.file_bytes = rec.done_bytes = size_of[rec.url]
        return True, "ok", 0

    monkeypatch.setattr(moon_engine, "download_file", completed)

    async def run():
        for url in size_of:
            rec = FileRecord(url=url, filename=f"{url}.bin")
            await e._do_dl(url, "", rec.filename, url, rec, {}, asyncio.Semaphore(1),
                           str(tmp_path), None, lambda: None, [], asyncio.Queue(),
                           RunFatalControl())

    asyncio.run(run())


def test_snapshot_speed_is_the_window_average_in_decimal_mb():
    # 3 MB inside the trailing window, the span clamped to 3.0 s because the
    # run started long ago, so 3 MB / 3.0 s = 1.0 MB/s. Neither the peak of a
    # single sample (10 MB/s) nor the MiB reading of the same bytes (0.954) is
    # this number.
    now = time.monotonic()
    got = _engine(now, t0=1000.0).snapshot()["metrics"]["speed_mbs"]
    assert got == pytest.approx(1.0)


def test_snapshot_speed_uses_elapsed_time_until_the_window_fills(monkeypatch):
    # 1.5 s into the run the span is the run's own age, not the 3.0 s window:
    # 3 MB / 1.5 s = 2.0 MB/s. The engine's clock is pinned to the sample `now`
    # because on Windows `time.monotonic()` advances in 15.6 ms ticks: one
    # landing between that reading and the one inside `snapshot()` stretched
    # the span to 1.5156 s and read 1.979 MB/s instead of 2.0.
    now = time.monotonic()
    monkeypatch.setattr(moon_engine.time, "monotonic", lambda: now)
    got = _engine(now, t0=1.5).snapshot()["metrics"]["speed_mbs"]
    assert got == pytest.approx(2.0)


def test_snapshot_eta_reads_its_speed_back_at_the_same_1e6(monkeypatch, tmp_path):
    # One 3 MB file finished and two not picked up yet, at 2.0 MB/s: 6 MB
    # left, 3 s. The ETA turns its MB/s rate back into bytes, so it reads 3 s
    # under either divisor; what it catches is the divisor being changed on
    # one side only.
    e = _engine_at_2_mbs()
    e._dl_total = 3
    _finish(e, monkeypatch, tmp_path, [3 * MB])

    assert e.snapshot()["metrics"]["eta_s"] == pytest.approx(3.0)


def test_snapshot_eta_is_none_without_speed():
    """No bytes yet means no rate and no estimate: None, not the 0.0 main reported."""
    e = Engine()
    snap = e.snapshot()["metrics"]
    assert snap["eta_s"] is None


def test_snapshot_eta_is_none_past_two_hours():
    """#85: past two hours the ETA is not an estimate, so it is None, not a clamped 7200.

    The first case is the control: same rate, same single file, a real number just under
    the limit. That is what proves the two Nones after it come from the clamp rather than
    from the ETA branch being skipped.
    """
    e = _engine_at_2_mbs()
    rec = FileRecord(url="big", filename="big.bin", status="downloading")
    e._tracked["big"] = rec
    e._dl_total = 1

    rec.file_bytes = 14_398 * MB        # 7199 s at 2 MB/s
    assert e.snapshot()["metrics"]["eta_s"] == 7199.0
    rec.file_bytes = 14_400 * MB        # exactly 7200 s: the old clamp, shown as "2h 00m"
    assert e.snapshot()["metrics"]["eta_s"] is None
    rec.file_bytes = 1_000_000 * MB     # 1 TB
    assert e.snapshot()["metrics"]["eta_s"] is None


@pytest.mark.parametrize("status", ["ok", "fail", "aborted", "stopped"])
def test_snapshot_eta_ignores_terminal_states(status):
    """A file that has ended must not leave its unfetched bytes in the ETA.

    One file is still downloading with 50 MB to go; the other ended in `status` with
    90 MB it will never fetch. At 2 MB/s only the first counts: 25 s. Without the
    terminal-state filter the same setup gives 70 s.
    """
    e = _engine_at_2_mbs()
    e._tracked["active"] = FileRecord(url="active", filename="active.bin", status="downloading",
                                      file_bytes=100 * MB, done_bytes=50 * MB)
    e._tracked["ended"] = FileRecord(url="ended", filename="ended.bin", status=status,
                                     file_bytes=100 * MB, done_bytes=10 * MB)
    # One of two files outstanding, so the ETA branch runs; the active record accounts
    # for it, so no queued-file estimate is added on top.
    e._dl_total = 2
    e._dl_done = 1

    assert e.snapshot()["metrics"]["eta_s"] == 25.0


def test_snapshot_eta_counts_files_not_picked_up_yet():
    """The ETA covers every file still to come, not only the ones a worker holds.

    A record enters `_tracked` when a worker picks its link up, not when it is queued.
    100 files of 100 MB, ten picked up, none finished, at 2 MB/s: 10,000 MB left, so
    5000 s. Counting only the ten in flight gives 500 s, an estimate that would then
    climb all through the run.
    """
    e = _engine_at_2_mbs()
    for i in range(10):
        e._tracked[f"f{i}"] = FileRecord(url=f"f{i}", filename=f"f{i}.bin",
                                         status="downloading", file_bytes=100 * MB)
    e._dl_total = 100

    assert e.snapshot()["metrics"]["eta_s"] == 5000.0


def test_snapshot_eta_survives_clearing_finished_rows(monkeypatch, tmp_path):
    """Clearing finished rows mid-run must not take the ETA's average file size along.

    A download without Content-Length learns its size only when it finishes, so the
    finished rows can hold every size the average has. Four of ten files finished at
    100 MB and two are in flight with no size yet: those two and the four still queued,
    at the 100 MB average and 2 MB/s, are 300 s, before the GUI's clear button and
    after it. Read off `_tracked` alone, the average left with the cleared rows and
    the ETA fell to 0.
    """
    e = _engine_at_2_mbs()
    e._dl_total = 10
    _finish(e, monkeypatch, tmp_path, [100 * MB] * 4)
    for i in range(2):
        e._tracked[f"f{i}"] = FileRecord(url=f"f{i}", filename=f"f{i}.bin",
                                         status="downloading")

    assert e.snapshot()["metrics"]["eta_s"] == 300.0
    e.clear_files()
    assert e.snapshot()["metrics"]["eta_s"] == 300.0


def test_snapshot_eta_counts_a_size_already_passed_as_unknown():
    """A resumed download whose HTTP 206 had no Content-Length must not cancel out the
    bytes other files still have to fetch.

    `download_file()` sized a file as Content-Length plus the resume offset, so this
    one, resumed at 100 MB, recorded file_bytes = 100 MB while done_bytes grew past it.
    It reads Content-Range now, but headers that under-report a size still look like this.
    At 150 MB done, file_bytes - done_bytes is -50 MB: it cancelled the other file's
    50 MB and the ETA read 0. Counted as unknown it adds the average known size instead,
    the other file's 100 MB: 150 MB at 2 MB/s, 75 s.
    """
    e = _engine_at_2_mbs()
    e._tracked["sized"] = FileRecord(url="sized", filename="sized.bin", status="downloading",
                                     file_bytes=100 * MB, done_bytes=50 * MB)
    e._tracked["resumed"] = FileRecord(url="resumed", filename="resumed.bin",
                                       status="downloading",
                                       file_bytes=100 * MB, done_bytes=150 * MB)
    e._dl_total = 2

    assert e.snapshot()["metrics"]["eta_s"] == 75.0


def test_no_mib_divisor_is_left_in_the_engine():
    """Guard the convention, so a second unit cannot creep back in unnoticed.

    Scanned from the syntax tree rather than the text, so the comment above can
    name the old divisor while this still fails if one is divided by again.
    """
    tree = ast.parse(pathlib.Path(moon_engine.__file__).read_text(encoding="utf-8"))
    divisors = {
        node.right.value
        for node in ast.walk(tree)
        if isinstance(node, ast.BinOp)
        and isinstance(node.op, ast.Div)
        and isinstance(node.right, ast.Constant)
        and isinstance(node.right.value, (int, float))
        and not isinstance(node.right.value, bool)
        and node.right.value in (1_048_576, 1024 * 1024, 2 ** 20)
    }

    assert not divisors, (
        f"the engine divides by {sorted(divisors)} again; every rate it "
        "publishes is read as MB/s by both front-ends")
