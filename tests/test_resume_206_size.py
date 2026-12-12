"""Test: a resumed download's size comes from Content-Range, or stays unknown.

`download_file()` sized every answer as Content-Length plus the resume offset. A
resumed HTTP 206 carries only what is left after the offset, and the server's
`Content-Range: bytes 400-999/1000` is what names the whole file. Without a
Content-Length the size came out as the offset alone, so `done_bytes` passed it
with the first chunk: the file's row read 100% while the rest of it was still
arriving, and the finished file was reported at the offset's size.

The size is now Content-Range's total, then Content-Length plus the offset, and
otherwise unknown (0) until the transfer ends. The file below is 1,000 bytes,
resumed at 400, and arrives in three 200-byte chunks.
"""
from __future__ import annotations

import asyncio
import collections
import time

import pytest

import moon_download
import moon_engine
from moon_download import FileRecord, download_file

RESUME = 400
TOTAL = 1_000
CHUNKS = (200, 200, 200)


class SteppingClock:
    """`time` for moon_download only: each reading is 0.3 s after the last.

    download_file publishes `done_bytes` every 0.25 s, so every chunk is
    published before the next one is handed over, as a slow transfer would be.
    """

    def __init__(self):
        self._now = 1_000.0

    def monotonic(self) -> float:
        self._now += 0.3
        return self._now

    def __getattr__(self, name):
        return getattr(time, name)


class Chunks:
    """Hands the chunks over and calls `observe` before each, and once at the end."""

    def __init__(self, observe):
        self._sizes = list(CHUNKS)
        self._observe = observe

    def __aiter__(self):
        return self

    async def __anext__(self) -> bytes:
        self._observe()
        if not self._sizes:
            raise StopAsyncIteration
        return b"\0" * self._sizes.pop(0)


class Response:
    def __init__(self, status, headers, observe):
        self.status = status
        self.headers = headers
        self._observe = observe

    @property
    def content(self):
        return self

    def iter_chunked(self, size):
        return Chunks(self._observe)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


def _resume(monkeypatch, tmp_path, headers, status=206):
    """Resume file.bin at RESUME bytes against one answer.

    Returns the record and, for every chunk handover after the first and at the
    end, the size the record held and the percentage the GUI row showed.
    """
    (tmp_path / "file.bin.tmp").write_bytes(b"\0" * RESUME)
    rec = FileRecord(url="http://example.com/file.bin", filename="file.bin",
                     status="downloading")
    engine = moon_engine.Engine()
    engine._track(rec)
    seen: list[tuple[int, float | None]] = []

    def observe():
        if rec.done_bytes > RESUME:
            seen.append((rec.file_bytes, engine._files_payload()[0]["pct"]))

    monkeypatch.setattr(moon_download._PROXY_POOL, "next", lambda: None)
    monkeypatch.setattr(moon_download, "_sess", lambda: type(
        "Session", (), {"get": lambda self, *a, **kw: Response(status, headers, observe)})())
    monkeypatch.setattr(moon_download, "time", SteppingClock())

    ok, result, _ = asyncio.run(download_file(
        proxy_url="http://example.com/file.bin",
        cookies="",
        dest=str(tmp_path / "file.bin"),
        rec=rec,
        bytes_acc=collections.deque(),
        kill_evt=asyncio.Event(),
        kills_so_far=0,
        telem=None,
    ))
    assert (ok, result) == (True, "ok")
    assert (tmp_path / "file.bin").stat().st_size == TOTAL
    assert len(seen) == len(CHUNKS), f"expected one reading per published chunk: {seen}"
    return rec, seen


@pytest.mark.parametrize("headers", [
    {"Content-Range": f"bytes {RESUME}-{TOTAL - 1}/{TOTAL}"},
    {"Content-Range": f"bytes {RESUME}-{TOTAL - 1}/{TOTAL}", "Content-Length": "600"},
    {"Content-Length": "600"},
], ids=["content-range only", "both headers", "content-length only"])
def test_a_resumed_206_is_sized_as_the_whole_file(monkeypatch, tmp_path, headers):
    rec, seen = _resume(monkeypatch, tmp_path, headers)

    assert [size for size, _ in seen] == [TOTAL] * len(CHUNKS)
    assert [pct for _, pct in seen] == [0.6, 0.8, 1.0]
    assert rec.file_bytes == TOTAL


@pytest.mark.parametrize("headers", [
    {"Content-Range": f"bytes {RESUME}-{TOTAL - 1}/*"},
    {},
], ids=["total not given", "no size headers"])
def test_a_resumed_206_without_a_total_stays_unsized(monkeypatch, tmp_path, headers):
    rec, seen = _resume(monkeypatch, tmp_path, headers)

    # Unknown, not the offset: no row may read 100% halfway through.
    assert [size for size, _ in seen] == [0] * len(CHUNKS)
    assert [pct for _, pct in seen] == [None] * len(CHUNKS)
    # Once the transfer ends, what reached the disk is the size.
    assert rec.file_bytes == TOTAL


@pytest.mark.parametrize("status, headers, size", [
    (206, {"Content-Range": "bytes 400-999/1000"}, 1000),
    (206, {"Content-Range": "Bytes  400-999 / 1000 "}, 1000),
    (206, {"Content-Range": "bytes 400-999/*", "Content-Length": "600"}, 1000),
    (206, {"Content-Range": "bytes 400-999/abc", "Content-Length": "600"}, 1000),
    (206, {"Content-Range": "items 400-999/1000"}, 0),
    (206, {"Content-Length": "not a number"}, 0),
    (200, {"Content-Length": "1000"}, 1000),
    (200, {"Content-Range": "bytes 0-999/5000", "Content-Length": "1000"}, 1000),
    (200, {}, 0),
])
def test_file_size_reads_the_headers_in_order(status, headers, size):
    resume = 400 if status == 206 else 0
    assert moon_download._file_size(status, headers, resume) == size
