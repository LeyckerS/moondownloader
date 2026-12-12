"""Regression: Stop ends a download at once and keeps every byte it received.

Stop sets each download's kill event, and download_file() read it only when a
chunk arrived. A server that had gone quiet (connected, sending nothing) held
Stop until aiohttp's read timeout, 90 s (120 s through a proxy), and after that
timeout download_file() opened a fresh request without looking at the event. On
the way out the kill also dropped what it had buffered and not yet written, up
to WRITE_BUF (16 MiB): a 13 MB download stopped halfway left an empty .tmp, and
the next run started it from zero.

The first two tests run a real aiohttp session, with the production timeouts,
against a local server that goes quiet.
"""
from __future__ import annotations

import asyncio
import collections
import time

import aiohttp

import moon_download
from moon_download import FileRecord, download_file

QUIET = 0.3                     # how long the server's silence is watched after Stop


class QuietServer:
    """Answers each request with head + body, then keeps the connection open, silent."""

    def __init__(self, head: bytes = b"", body: bytes = b""):
        self.head, self.body = head, body
        self.requests = 0
        self.got_request = asyncio.Event()
        self._done = asyncio.Event()

    async def __aenter__(self):
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        port = self._server.sockets[0].getsockname()[1]
        self.url = f"http://127.0.0.1:{port}/file.bin"
        return self

    async def __aexit__(self, *exc):
        self._done.set()
        self._server.close()
        await asyncio.wait_for(self._server.wait_closed(), 5)

    async def _serve(self, reader, writer):
        try:
            await reader.readuntil(b"\r\n\r\n")
            self.requests += 1
            self.got_request.set()
            writer.write(self.head + self.body)
            await writer.drain()
            await self._done.wait()
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()


async def stop_quiet_download(monkeypatch, tmp_path, server, ready):
    """Start a download from server, press Stop once ready() holds, time the rest."""
    session = aiohttp.ClientSession(
        timeout=aiohttp.ClientTimeout(total=7200, connect=20, sock_read=90))
    monkeypatch.setattr(moon_download, "_sess", lambda: session)
    monkeypatch.setattr(moon_download._PROXY_POOL, "next", lambda: None)
    try:
        kill = asyncio.Event()
        samples: collections.deque = collections.deque()
        task = asyncio.ensure_future(download_file(
            server.url, "", str(tmp_path / "file.bin"), FileRecord(server.url, "file.bin"),
            samples, kill, 0))
        deadline = time.monotonic() + 5
        while not ready(samples):
            assert time.monotonic() < deadline, "the download never got going"
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.1)                # now waiting on a silent socket
        kill.set()                              # Stop
        started = time.monotonic()
        result = await asyncio.wait_for(task, 5)
        took = time.monotonic() - started
        await asyncio.sleep(QUIET)
        return result, took
    finally:
        await session.close()


def test_stop_ends_a_download_whose_server_went_quiet_mid_file(monkeypatch, tmp_path):
    body = b"m" * 65536
    head = (b"HTTP/1.1 200 OK\r\nContent-Type: application/octet-stream\r\n"
            b"Content-Length: 10000000\r\n\r\n")

    async def scenario():
        async with QuietServer(head, body) as server:
            got = await stop_quiet_download(
                monkeypatch, tmp_path, server,
                lambda samples: sum(n for _, n in samples) == len(body))
            return got, server.requests

    (result, took), requests = asyncio.run(scenario())
    assert result == (False, "stall_killed", len(body))
    assert took < 2, f"Stop took {took:.1f}s"
    assert requests == 1, "a fresh request went out after Stop"
    # Every byte that arrived is on disk for the next run to resume from.
    assert (tmp_path / "file.bin.tmp").read_bytes() == body


def test_stop_ends_a_download_whose_server_never_answers(monkeypatch, tmp_path):
    async def scenario():
        async with QuietServer() as server:
            got = await stop_quiet_download(
                monkeypatch, tmp_path, server, lambda samples: server.got_request.is_set())
            return got, server.requests

    (result, took), requests = asyncio.run(scenario())
    assert result == (False, "stall_killed", 0)
    assert took < 2, f"Stop took {took:.1f}s"
    assert requests == 1, "a fresh request went out after Stop"


def test_stop_in_the_pause_before_a_retry_sends_no_new_request(monkeypatch, tmp_path):
    requests = []

    class TimedOut:
        async def __aenter__(self):
            raise asyncio.TimeoutError()        # what a read timeout raises

        async def __aexit__(self, *exc):
            return False

    class Session:
        def get(self, url, **kwargs):
            requests.append(url)
            return TimedOut()

    monkeypatch.setattr(moon_download, "_sess", lambda: Session())
    monkeypatch.setattr(moon_download._PROXY_POOL, "next", lambda: None)
    kill = asyncio.Event()

    def on_event(message, tag):
        if message.startswith("timeout att"):
            kill.set()                          # Stop, as the retry pause begins

    started = time.monotonic()
    result = asyncio.run(download_file(
        "https://download.invalid/file.bin", "", str(tmp_path / "file.bin"),
        FileRecord("https://download.invalid/file.bin", "file.bin"),
        collections.deque(), kill, 0, on_event=on_event))

    assert result[:2] == (False, "stall_killed")
    assert len(requests) == 1
    assert time.monotonic() - started < 0.5


# ── what Stop interrupts resumes from where it was ───────────────────────────

PAYLOAD = bytes(range(256)) * 4096              # 1 MiB
CHUNK = 128 * 1024


class Response:
    def __init__(self, status, headers, data, on_chunk=None):
        self.status, self.headers = status, headers
        self.content = self
        self._data, self._on_chunk = data, on_chunk
        self.closed = False

    async def iter_chunked(self, size):
        for start in range(0, len(self._data), CHUNK):
            if self._on_chunk:
                self._on_chunk(start)
            yield self._data[start:start + CHUNK]

    def close(self):
        self.closed = True

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class Session:
    def __init__(self, response):
        self.response = response
        self.headers = []

    def get(self, url, headers=None, **kwargs):
        self.headers.append(dict(headers or {}))
        return self.response


def test_stop_writes_what_it_received_and_the_next_run_resumes_after_it(
    monkeypatch, tmp_path
):
    dest = tmp_path / "file.bin"
    monkeypatch.setattr(moon_download._PROXY_POOL, "next", lambda: None)
    kill = asyncio.Event()
    stop_at = 4 * CHUNK

    def stop_mid_file(start):
        if start == stop_at:
            kill.set()                          # Stop lands while bytes are flowing

    first = Session(Response(200, {"Content-Length": str(len(PAYLOAD))}, PAYLOAD, stop_mid_file))
    monkeypatch.setattr(moon_download, "_sess", lambda: first)
    rec = FileRecord("https://download.invalid/file.bin", "file.bin")
    result = asyncio.run(download_file(
        "https://download.invalid/file.bin", "", str(dest), rec,
        collections.deque(), kill, 0))

    kept = stop_at + CHUNK                      # the chunk that came with the kill too
    assert result == (False, "stall_killed", kept)
    assert (tmp_path / "file.bin.tmp").read_bytes() == PAYLOAD[:kept]

    rest = PAYLOAD[kept:]
    second = Session(Response(206, {
        "Content-Length": str(len(rest)),
        "Content-Range": f"bytes {kept}-{len(PAYLOAD) - 1}/{len(PAYLOAD)}",
    }, rest))
    monkeypatch.setattr(moon_download, "_sess", lambda: second)
    result = asyncio.run(download_file(
        "https://download.invalid/file.bin", "", str(dest), rec,
        collections.deque(), asyncio.Event(), 0))

    assert result == (True, "ok", 0)
    assert second.headers[0]["Range"] == f"bytes={kept}-"
    assert dest.read_bytes() == PAYLOAD
