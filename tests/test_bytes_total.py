"""Test: the GB counter counts every byte, however long the run.

`bytes_total` is the GB figure both front-ends show: the GUI's counter, the
CLI's progress line and its `Done in ... | X GB` summary. `snapshot()` summed
it off `_bytes_acc`, the (time, bytes) samples the live speed is read from. That
deque keeps the newest 200,000 samples and drops the oldest, so once a run had
received more chunks than that, the sum covered only the newest 200,000 of them:
the counter stopped growing and then followed the size of recent chunks.

Each test pushes past the cap the way download_file() fills it: one sample per
received chunk.
"""
from __future__ import annotations

import time

import moon_engine

CHUNK = 64 * 1024


def _engine():
    e = moon_engine.Engine()
    e.begin_external_progress(total=1)
    return e


def _receive(e, chunks: int, size: int = CHUNK) -> None:
    samples = e.progress_bytes()
    now = time.monotonic()
    for _ in range(chunks):
        samples.append((now, size))


def test_bytes_total_keeps_counting_past_the_sample_cap():
    e = _engine()
    cap = e.progress_bytes().maxlen
    assert cap, "the samples deque is expected to stay bounded"

    _receive(e, cap)
    assert e.snapshot()["metrics"]["bytes_total"] == cap * CHUNK
    _receive(e, 1_000)
    assert e.snapshot()["metrics"]["bytes_total"] == (cap + 1_000) * CHUNK


def test_bytes_total_does_not_follow_the_size_of_recent_chunks():
    """Past the cap, small chunks used to pull the counter back down."""
    e = _engine()
    cap = e.progress_bytes().maxlen

    _receive(e, cap, CHUNK)
    _receive(e, cap // 2, 1_024)
    assert e.snapshot()["metrics"]["bytes_total"] == cap * CHUNK + (cap // 2) * 1_024


def test_the_samples_stay_bounded():
    e = _engine()
    cap = e.progress_bytes().maxlen

    _receive(e, cap + 1_000)
    assert len(e.progress_bytes()) == cap


def test_a_new_run_starts_the_counter_at_zero():
    e = _engine()
    _receive(e, 10)
    assert e.snapshot()["metrics"]["bytes_total"] == 10 * CHUNK

    e.begin_external_progress(total=1)
    assert e.snapshot()["metrics"]["bytes_total"] == 0
    _receive(e, 3)
    assert e.snapshot()["metrics"]["bytes_total"] == 3 * CHUNK
