"""Shared download engine for the GUI engine and CLI front-end."""

from __future__ import annotations

import asyncio
import collections
import contextlib
import datetime
import errno
import io
import json
import os
import random
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from typing import Callable

import aiohttp

from moon_extract import dn_file_code, dn_link_names_file, referer_for
import moon_extract as _moon_extract

VERSION = "v4.6"

DEFAULT_DL_FOLDER = os.path.join(os.path.expanduser("~"), "Downloads", "datanodes")

RECV_CHUNK = 4 * 1024 * 1024
WRITE_BUF = 16 * 1024 * 1024
READ_BUFSZ = 1 << 19

# Stall detection -- near-disabled. datanodes.to CDN assigns lanes per session:
# re-extracting returns the same slow lane. A slow file WILL finish. Only kill
# files genuinely stuck at < 0.5 MB/s, once, then let them complete regardless.
STALL_MIN_MBS = 0.5
STALL_GRACE_S = 90
STALL_CHECK_S = 20
STALL_WIN_S = 60
STALL_MAX_KILL = 1
STALL_SAFE_PCT = 0.80
STALL_MIN_BYTES_IN_WIN = 30 * 1024 * 1024
STALL_MIN_FILE_BYTES = 50 * 1024 * 1024

# Inner connection retries -- separate from the user-facing extraction retry count.
DL_INNER_RETRIES = 4

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:130.0) Gecko/20100101 Firefox/130.0",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36 Edg/129.0.0.0",
]

LAUNCH_ARGS = [
    "--no-sandbox", "--disable-setuid-sandbox", "--disable-dev-shm-usage",
    "--disable-gpu", "--disable-extensions", "--disable-background-networking",
    "--disable-default-apps", "--disable-sync", "--no-first-run", "--no-zygote",
    "--mute-audio", "--hide-scrollbars", "--disable-breakpad",
    "--disable-component-update", "--disable-renderer-backgrounding",
    "--disable-backgrounding-occluded-windows",
]

_WIN_INVALID = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def _sanitize_filename(name: str) -> str:
    """Strip characters that are invalid in Windows filenames."""
    name = _WIN_INVALID.sub("_", name).strip(". ")
    return name or "download"


_SESSION: aiohttp.ClientSession | None = None
_POOL = ThreadPoolExecutor(max_workers=12, thread_name_prefix="dl_write")


def _sess() -> aiohttp.ClientSession:
    global _SESSION
    if _SESSION is None or _SESSION.closed:
        conn = aiohttp.TCPConnector(
            limit=0, limit_per_host=0, force_close=False,
            enable_cleanup_closed=True, ttl_dns_cache=600, keepalive_timeout=30,
        )
        _SESSION = aiohttp.ClientSession(
            connector=conn, read_bufsize=READ_BUFSZ,
            timeout=aiohttp.ClientTimeout(total=7200, connect=20, sock_read=90),
        )
    return _SESSION


async def _close_sess():
    global _SESSION
    if _SESSION and not _SESSION.closed:
        await _SESSION.close()
        _SESSION = None


# The degraded no-curl_cffi fuckingfast path, and the lane pool's per-context user
# agent, both reuse this module's own HTTP/UA plumbing.
_moon_extract._sess = _sess
_moon_extract.USER_AGENTS = USER_AGENTS

def parse_proxy_line(line: str) -> dict | None:
    try:
        if line.startswith(("http://", "https://", "socks")):
            return {"url": line, "auth": None}
        parts = line.split(":")
        if len(parts) == 4:
            if re.match(r"^\d+\.\d+\.\d+\.\d+$", parts[0]):
                ip, port, user, passwd = parts
            else:
                user, passwd, ip, port = parts
            return {
                "url": f"http://{ip}:{port}",
                "auth": aiohttp.BasicAuth(user, passwd),
            }
        elif len(parts) == 2:
            ip, port = parts
            return {"url": f"http://{ip}:{port}", "auth": None}
    except Exception:
        pass
    return None

def count_usable_proxies(path: str) -> tuple[int, int]:
    if not os.path.exists(path):
        return 0, 0
    usable, skipped = 0, 0
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if parse_proxy_line(line) is not None:
                usable += 1
            else:
                skipped += 1
    return usable, skipped

class ProxyPool:
    def __init__(self):
        self.proxies: list[dict] = []
        self._idx = 0
        self._lock = threading.Lock()
        self._sessions: dict[str, aiohttp.ClientSession] = {}

    def load(self, path: str, is_default: bool = False) -> tuple[int, int]:
        if not os.path.exists(path):
            if not is_default:
                print(f"WARNING: proxy file not found at {path}")
            return 0, 0
        loaded = []
        skipped = 0
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                parsed = parse_proxy_line(line)
                if parsed is not None:
                    loaded.append(parsed)
                else:
                    skipped += 1

        self.proxies = loaded
        if not loaded:
            print(f"WARNING: proxy file {path} yielded 0 proxies")
        return len(loaded), skipped

    def next(self) -> dict | None:
        """Round-robin proxy selection."""
        if not self.proxies:
            return None
        with self._lock:
            p = self.proxies[self._idx % len(self.proxies)]
            self._idx += 1
        return p

    def get_session(self, proxy: dict) -> aiohttp.ClientSession:
        """Get or create a dedicated aiohttp session for this proxy."""
        key = proxy["url"]
        if key not in self._sessions or self._sessions[key].closed:
            conn = aiohttp.TCPConnector(
                limit=0, limit_per_host=0, force_close=True,
                enable_cleanup_closed=True, ttl_dns_cache=300,
            )
            self._sessions[key] = aiohttp.ClientSession(
                connector=conn, read_bufsize=READ_BUFSZ,
                timeout=aiohttp.ClientTimeout(total=7200, connect=30, sock_read=120),
            )
        return self._sessions[key]

    async def close_all(self):
        for s in self._sessions.values():
            if not s.closed:
                try:
                    await s.close()
                except Exception:
                    # Best-effort cleanup during shutdown; ignore session closure errors
                    pass
        self._sessions.clear()


_PROXY_POOL = ProxyPool()


@dataclass
class FileRecord:
    url: str
    filename: str
    worker_id: int = -1
    stall_kills: int = 0
    queued_at: float = 0.0
    extract_s: float = 0.0
    dl_start: float = 0.0
    dl_s: float = 0.0
    file_bytes: int = 0
    status: str = "pending"
    error: str = ""
    avg_mbs: float = 0.0
    queue_wait_s: float = 0.0
    done_bytes: int = 0
    live_mbs: float = 0.0
    notes: list = field(default_factory=list)


NAMES_FILE = ".moondownloader-names.json"


class FolderNames:
    """The name each code-only link got in one download folder, kept across runs.

    A bare datanodes.to/{code} link is named after its file once extraction finds
    the name, and two such links can share one: whichever finishes extracting
    first gets the plain name, the other the "(2)". download_file() resumes a .tmp
    and skips a finished file by its path alone, so a restart that handed the names
    out the other way round would resume each link from the other's partial bytes.
    NAMES_FILE in the folder keeps the name each link was given, and no other link
    takes it. An entry whose file and .tmp are both gone protects nothing and is
    dropped. With folder=None the names live in memory only.
    """

    def __init__(self, folder: str | None = None):
        self.folder = folder
        self._names: dict[str, str] = {}
        self._owners: dict[str, str] = {}
        if not folder:
            return
        try:
            with open(os.path.join(folder, NAMES_FILE), encoding="utf-8") as f:
                saved = json.load(f)
        except (OSError, ValueError):
            saved = {}
        if not isinstance(saved, dict):
            saved = {}
        saved = {code: name for code, name in saved.items() if isinstance(name, str) and name}
        live = {code: name for code, name in saved.items() if self.on_disk(name)}
        # Forget the dead entries on disk at once, or one could claim a file
        # another link later saves under its name. Unwritten, they stay held.
        if live != saved and not self._write(live):
            live = saved
        for code, name in live.items():
            self._names[code] = name
            self._owners[name.casefold()] = code

    def name(self, code: str) -> str | None:
        """The name the folder gave code's link, or None."""
        return self._names.get(code)

    def owner(self, filename: str) -> str | None:
        """The code of the link the folder gave filename to, or None."""
        return self._owners.get(filename.casefold())

    def on_disk(self, filename: str) -> bool:
        """True when the folder holds filename or its partial .tmp."""
        if not self.folder:
            return False
        path = os.path.join(self.folder, filename)
        return os.path.exists(path) or os.path.exists(path + ".tmp")

    def keep(self, code: str, filename: str) -> bool:
        """Give filename to code's link for good. False when the folder can't record it."""
        names = {**self._names, code: filename}
        if self.folder and not self._write(names):
            return False
        self._names = names
        self._owners[filename.casefold()] = code
        return True

    def _write(self, names: dict[str, str]) -> bool:
        path = os.path.join(self.folder, NAMES_FILE)
        try:
            with open(path + ".new", "w", encoding="utf-8") as f:
                json.dump(names, f, ensure_ascii=False, indent=2, sort_keys=True)
            os.replace(path + ".new", path)
        except OSError:
            return False
        return True


class Telemetry:
    def __init__(self, cfg: dict, flavor: str = "engine", folder: str | None = None):
        self.cfg = cfg
        self.flavor = flavor
        self.t0 = time.monotonic()
        self.t_end = 0.0
        self.files: dict[str, FileRecord] = {}
        self.snapshots: list[dict] = []
        self.stall_events: list[dict] = []
        self._reserved_filenames: set[str] = set()
        self.names = FolderNames(folder)
        self._lock = threading.Lock()

    def _reserve(self, filename: str, code: str | None = None, fresh: bool = False) -> str:
        """Reserve filename, or "stem (N).ext" at the first free N. Call under _lock.

        A name is taken when a file in this run holds it, or when the folder gave
        it to a link other than code's (see FolderNames). With fresh, so is a name
        the folder already holds a file or a .tmp under.
        """
        stem, ext = os.path.splitext(filename)
        named, index = filename, 2
        while (named.casefold() in self._reserved_filenames
               or self.names.owner(named) not in (None, code)
               or (fresh and self.names.on_disk(named))):
            named = f"{stem} ({index}){ext}"
            index += 1
        self._reserved_filenames.add(named.casefold())
        return named

    def reg(self, url: str, filename: str) -> FileRecord:
        with self._lock:
            original = filename
            filename = self._reserve(filename, dn_file_code(url))

            rec = FileRecord(url=url, filename=filename, queued_at=time.monotonic())
            if filename != original:
                rec.notes.append(
                    f'filename collision: "{original}" renamed to "{filename}"'
                )
            self.files[url] = rec
        return rec

    def adopt(self, rec: FileRecord, code: str, filename: str | None) -> str:
        """Name the file of code's code-only link, the same way on every run.

        The name the folder gave this link before stands. Otherwise filename does,
        made unique against this run and against every name the folder gave another
        link or holds a file or a .tmp under, and recorded in the folder before the
        download starts. The file keeps the code it was queued under when there is
        no filename, when the folder already holds the file or its .tmp under that
        code (4.3 saved code-only links so), or when the folder cannot record the
        name. Returns the name the file now has.
        """
        with self._lock:
            wanted = self.names.name(code)
            fresh = wanted is None
            if fresh:
                if not filename or self.names.on_disk(rec.filename):
                    return rec.filename
                wanted = filename
            self._reserved_filenames.discard(rec.filename.casefold())
            named = self._reserve(wanted, code, fresh)
            if fresh and not self.names.keep(code, named):
                self._reserved_filenames.discard(named.casefold())
                self._reserved_filenames.add(rec.filename.casefold())
                return rec.filename
            if named != wanted:
                rec.notes.append(f'filename collision: "{wanted}" renamed to "{named}"')
            rec.filename = named
            return named

    def snap(self, *args):
        if len(args) == 5:
            browsers, dls, qsize, ok, fail = args
            self.snapshots.append({
                "ts": round(time.monotonic() - self.t0, 1),
                "browsers": browsers, "downloads": dls,
                "queue": qsize, "ok": ok, "fail": fail,
            })
        else:
            dls, qsize, ok, fail = args
            self.snapshots.append({
                "ts": round(time.monotonic() - self.t0, 1),
                "downloads": dls, "queue": qsize, "ok": ok, "fail": fail,
            })

    def stall(self, filename, speed, done_bytes, action):
        self.stall_events.append({
            "ts": round(time.monotonic() - self.t0, 1),
            "file": filename,
            "speed_mbs": round(speed, 2),
            "done_mb": round(done_bytes / 1e6, 1),
            "action": action,
        })

    def finish(self):
        self.t_end = time.monotonic()

    def save(self, out_dir: str) -> tuple[str, str]:
        if self.flavor == "cli":
            return self._save_cli(out_dir)
        return self._save_engine(out_dir)

    def _save_cli(self, out_dir: str) -> tuple[str, str]:
        os.makedirs(out_dir, exist_ok=True)
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        lp = os.path.join(out_dir, f"moontech_cli_{ts}.log")
        jp = os.path.join(out_dir, f"moontech_cli_{ts}.json")
        el = self.t_end - self.t0
        recs = list(self.files.values())
        ok_r = [r for r in recs if r.status == "ok"]

        buf = io.StringIO()

        def W(*parts):
            buf.write(" ".join(str(p) for p in parts) + "\n")

        W("=" * 72)
        W(f"MOONTECH CLI {VERSION}  --  PERFORMANCE LOG")
        W("=" * 72)
        W(f"Duration : {int(el//60)}m {int(el%60)}s")
        if ok_r:
            tb = sum(r.file_bytes for r in ok_r)
            W(f"Total    : {tb/1e9:.2f} GB  @  {tb/el/1e6:.1f} MB/s")
        fail_r = [r for r in recs if r.status == "fail"]
        W(f"OK: {len(ok_r)}  /  Fail: {len(fail_r)}")
        W()
        W(f"{'#':<4} {'Filename':<48} {'DL':>7} {'Speed':>10} {'Status'}")
        W("-" * 80)
        for i, r in enumerate(recs, 1):
            spd = f"{r.avg_mbs:.1f} MB/s" if r.avg_mbs > 0 else "--"
            W(f"{i:<4} {r.filename[:48]:<48} {r.dl_s:>7.1f} {spd:>10} {r.status}")
        W("=" * 72)

        with open(lp, "w", encoding="utf-8") as f:
            f.write(buf.getvalue())
        cli_fields = (
            "url", "filename", "worker_id", "stall_kills", "queued_at", "extract_s",
            "dl_start", "dl_s", "file_bytes", "status", "error", "avg_mbs",
            "queue_wait_s", "notes",
        )
        with open(jp, "w", encoding="utf-8") as f:
            json.dump({
                "version": VERSION,
                "duration_s": round(el, 2),
                "ok": len(ok_r),
                "fail": len(fail_r),
                "files": [{k: getattr(r, k) for k in cli_fields} for r in recs],
            }, f, indent=2)
        return lp, jp

    def _save_engine(self, out_dir: str) -> tuple[str, str]:
        os.makedirs(out_dir, exist_ok=True)
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        lp = os.path.join(out_dir, f"moontech_{ts}.log")
        jp = os.path.join(out_dir, f"moontech_{ts}.json")
        el = self.t_end - self.t0
        recs = list(self.files.values())
        ok_r = [r for r in recs if r.status == "ok"]
        dt = sorted(r.dl_s for r in ok_r if r.dl_s > 0)
        med = dt[len(dt)//2] if dt else 0.0
        slow_ids = {id(r) for r in ok_r if r.dl_s > med * 2}

        buf = io.StringIO()

        def W(*parts):
            buf.write(" ".join(str(p) for p in parts) + "\n")

        W("=" * 72)
        W(f"MOONTECH {VERSION}  —  PERFORMANCE LOG")
        W("=" * 72)
        W(f"Session  : {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
        W(f"Duration : {int(el//60)}m {int(el%60)}s  ({el:.1f}s)")
        W()
        W("── CONFIG ──────────────────────────────────────────────────────────")
        for k, v in self.cfg.items():
            W(f"  {k:<28} {v}")
        W()
        W("── SUMMARY ─────────────────────────────────────────────────────────")
        W(f"  Total links    : {len(recs)}")
        W(f"  Completed OK   : {len(ok_r)}")
        fail_r = [r for r in recs if r.status == "fail"]
        W(f"  Failed         : {len(fail_r)}")
        W(f"  Stall kills    : {sum(r.stall_kills for r in recs)}")
        if ok_r:
            tb = sum(r.file_bytes for r in ok_r)
            W(f"  Total data     : {tb/1e9:.2f} GB")
            W(f"  Session speed  : {tb/el/1e6:.1f} MB/s")
        if dt:
            W(f"  Median DL time : {med:.1f}s")
            W(f"  Slowest file   : {max(dt):.1f}s")
            W(f"  Fastest file   : {min(dt):.1f}s")
        W(f"  Slow (>2x median): {len(slow_ids)}")
        W()
        W("── STALL EVENTS ────────────────────────────────────────────────────")
        if self.stall_events:
            for e in self.stall_events:
                W(f"  t={e['ts']:>6.1f}s  {e['file'][:44]:<44}  "
                  f"{e['speed_mbs']:.2f} MB/s  {e['done_mb']:.0f}MB  → {e['action']}")
        else:
            W("  None.")
        W()
        W("── PER-FILE TIMING ─────────────────────────────────────────────────")
        W(f"  {'#':<4} {'Filename':<48} {'Wkr':>3} {'Kll':>3} "
          f"{'QWait':>6} {'Extr':>6} {'DL':>7} {'Speed':>10} {'Status'}")
        W("  " + "-"*4 + " " + "-"*48 + " " + "-"*3 + " " + "-"*3 + " "
          + "-"*6 + " " + "-"*6 + " " + "-"*7 + " " + "-"*10 + " " + "-"*8)
        for i, r in enumerate(recs, 1):
            spd = f"{r.avg_mbs:.1f} MB/s" if r.avg_mbs > 0 else "—"
            flag = " ⚠SLOW" if id(r) in slow_ids else ""
            W(f"  {i:<4} {r.filename[:48]:<48} {r.worker_id:>3} {r.stall_kills:>3} "
              f"{r.queue_wait_s:>6.1f} {r.extract_s:>6.1f} {r.dl_s:>7.1f} {spd:>10} {r.status}{flag}")
            for n in r.notes:
                W(f"       → {n}")
        W()
        W("── LAST 10 FILES ───────────────────────────────────────────────────")
        for r in recs[-10:]:
            spd = f"{r.avg_mbs:.1f} MB/s" if r.avg_mbs > 0 else "—"
            W(f"  {r.filename[:52]:<52}  DL={r.dl_s:.1f}s  {spd}"
              f"{'  ← SLOW' if id(r) in slow_ids else ''}")
        W()
        W("── CONCURRENCY ─────────────────────────────────────────────────────")
        W(f"  {'Time':>7}  {'Browsers':>8}  {'Downloads':>9}  {'Queue':>5}  {'OK':>5}  {'Fail':>5}")
        step = max(1, len(self.snapshots)//45)
        for s in self.snapshots[::step]:
            W(f"  {s['ts']:>6.1f}s  {s['browsers']:>8}  {s['downloads']:>9}  "
              f"{s['queue']:>5}  {s['ok']:>5}  {s['fail']:>5}")
        W()
        W("── ERRORS ──────────────────────────────────────────────────────────")
        errs = [r for r in recs if r.error]
        if errs:
            for r in errs:
                W(f"  {r.filename[:52]:<52}  {r.error}")
        else:
            W("  None.")
        W("=" * 72)

        with open(lp, "w", encoding="utf-8") as f:
            f.write(buf.getvalue())
        with open(jp, "w", encoding="utf-8") as f:
            json.dump({
                "session": {
                    "version": VERSION,
                    "start": datetime.datetime.now().isoformat(),
                    "duration_s": round(el, 2),
                    "config": self.cfg,
                    "total": len(recs),
                    "ok": len(ok_r),
                    "fail": len(fail_r),
                    "stall_kills": sum(r.stall_kills for r in recs),
                    "median_dl_s": round(med, 2),
                },
                "files": [
                    {k: round(v, 3) if isinstance(v, float) else v
                     for k, v in asdict(r).items()}
                    for r in recs
                ],
                "stall_events": self.stall_events,
                "concurrency": self.snapshots,
            }, f, indent=2)
        return lp, jp


def adopt_extracted_name(telem: Telemetry, rec: FileRecord, url: str,
                         file_name: str | None) -> str:
    """Name a file whose link carries only its code the way extraction found it named.

    Both front-ends name a file from its link when they queue it, and a bare
    `datanodes.to/{code}` gives only the code. Once extraction has said what the
    file is called, the record takes that name through telem.adopt(), which gives
    a link the same name on every run, re-extraction after a stall kill included.
    A link with the name in it keeps its name. Returns the record's name.
    """
    code = dn_file_code(url)
    if not code or dn_link_names_file(url):
        return rec.filename
    return telem.adopt(rec, code, _sanitize_filename(file_name) if file_name else None)


class _StallKill(Exception):
    pass


async def _until_killed(aw, kill_evt: asyncio.Event):
    """Await aw, or cancel it and raise _StallKill as soon as kill_evt is set."""
    task = asyncio.ensure_future(aw)
    killed = asyncio.ensure_future(kill_evt.wait())
    try:
        await asyncio.wait((task, killed), return_when=asyncio.FIRST_COMPLETED)
    finally:
        killed.cancel()
        if not task.done():
            task.cancel()
            await asyncio.wait((task,))
    if task.cancelled():
        raise _StallKill()
    return task.result()


async def _close_on_kill(response, kill_evt: asyncio.Event) -> None:
    """Close response once kill_evt is set: a read waiting for data fails at once."""
    await kill_evt.wait()
    response.close()


async def _pause(seconds: float, kill_evt: asyncio.Event) -> None:
    """The wait before a retry, which kill_evt cuts short."""
    with contextlib.suppress(_StallKill):
        await _until_killed(asyncio.sleep(seconds), kill_evt)


_CONTENT_RANGE = re.compile(r"bytes\s+(?:\d+-\d+|\*)\s*/\s*(\d+)", re.IGNORECASE)


def _file_size(status: int, headers, resume: int) -> int:
    """The whole file's size from a 200 or 206 answer, or 0 when it does not say.

    A resumed 206 carries only the bytes after the offset, and Content-Range is
    the header that names the total. Content-Length plus the offset is the
    fallback. With neither, the size stays unknown: the offset alone would read
    as a finished file while the rest of it is still arriving.
    """
    if status == 206:
        total = _CONTENT_RANGE.fullmatch(headers.get("Content-Range", "").strip())
        if total:
            return int(total.group(1))
    length = headers.get("Content-Length", "").strip()
    return int(length) + resume if length.isdecimal() else 0


@dataclass(frozen=True)
class DiskFullError:
    """The first ENOSPC observed during one front-end run."""

    folder: str
    needed_bytes: int


class RunFatalControl:
    """Share one terminal disk-full outcome without reusing stall-kill state."""

    def __init__(self):
        self._lock = threading.Lock()
        self._disk_full: DiskFullError | None = None

    def report_disk_full(self, folder: str, needed_bytes: int) -> DiskFullError | None:
        """Keep the first failure so every peer agrees on the same run outcome."""
        with self._lock:
            if self._disk_full is not None:
                return None
            self._disk_full = DiskFullError(folder, max(1, needed_bytes))
            return self._disk_full

    @property
    def disk_full(self) -> DiskFullError | None:
        with self._lock:
            return self._disk_full

    def is_set(self) -> bool:
        return self.disk_full is not None


async def download_file(
    proxy_url: str,
    cookies: str,
    dest: str,
    rec: FileRecord,
    bytes_acc: collections.deque,
    kill_evt: asyncio.Event,
    kills_so_far: int,
    telem: Telemetry | None = None,
    on_event: Callable[[str, str], None] | None = None,
    *,
    fatal_control: RunFatalControl | None = None,
) -> tuple[bool, str, int]:
    """Download a single file with resume support, stall detection, and proxy rotation."""
    tmp = dest + ".tmp"
    loop = asyncio.get_running_loop()
    fatal_control = fatal_control or RunFatalControl()

    def note(msg: str, tag: str = "warn") -> None:
        """Record a mid-transfer event in the report and surface it live if a front-end is listening."""
        rec.notes.append(msg)
        if on_event:
            on_event(msg, tag)
    detect = kills_so_far < STALL_MAX_KILL

    def _write(f, data: bytes):
        view = memoryview(data)
        while view:
            written = f.write(view)
            if written is None or written <= 0:
                raise OSError(errno.EIO, "download write made no progress")
            view = view[written:]

    for att in range(DL_INNER_RETRIES):
        if fatal_control.is_set():
            return False, "aborted_disk_full", 0
        resume = os.path.getsize(tmp) if os.path.exists(tmp) else 0
        if kill_evt.is_set():
            # Killed while the last attempt was failing: no fresh request after it.
            return False, "stall_killed", resume
        file_size = 0
        downloaded = resume
        last_write_bytes = 0
        write_persisted_before = resume
        ref = referer_for(proxy_url)
        hdrs = {
            "User-Agent": random.choice(USER_AGENTS),
            "Referer": ref,
            "Connection": "keep-alive",
        }
        if cookies:
            hdrs["Cookie"] = cookies
        if resume > 0:
            hdrs["Range"] = f"bytes={resume}-"

        proxy_cfg = _PROXY_POOL.next()
        dl_session = _PROXY_POOL.get_session(proxy_cfg) if proxy_cfg else _sess()
        dl_proxy = proxy_cfg["url"] if proxy_cfg else None
        dl_proxy_auth = proxy_cfg["auth"] if proxy_cfg else None

        try:
            dl_t0 = time.monotonic()
            downloaded = resume
            req_kwargs = dict(headers=hdrs)
            if dl_proxy:
                req_kwargs["proxy"] = dl_proxy
                req_kwargs["proxy_auth"] = dl_proxy_auth

            async with contextlib.AsyncExitStack() as stack:
                # The kill check below runs as each chunk arrives. These two reach
                # what it cannot: a request still waiting for its headers, and a
                # read on a socket gone quiet. Both sat out the sock_read timeout
                # (90 s, 120 s through a proxy) before Stop could end them.
                request = dl_session.get(proxy_url, **req_kwargs)
                r = await _until_killed(request.__aenter__(), kill_evt)
                stack.push_async_exit(request)
                stack.callback(asyncio.ensure_future(_close_on_kill(r, kill_evt)).cancel)
                if fatal_control.is_set():
                    return False, "aborted_disk_full", downloaded
                if r.status == 416:
                    if fatal_control.is_set():
                        return False, "aborted_disk_full", downloaded
                    if os.path.exists(tmp):
                        os.replace(tmp, dest)
                    rec.file_bytes = os.path.getsize(dest) if os.path.exists(dest) else 0
                    return True, "ok", 0
                if r.status not in (200, 206):
                    return False, f"HTTP {r.status}", resume
                if r.status == 200 and resume > 0:
                    resume = 0
                    note(f"{rec.filename}: server ignored the resume request (HTTP 200) — restarting from zero")

                file_size = _file_size(r.status, r.headers, resume)
                if file_size > 0:
                    rec.file_bytes = file_size

                effective_detect = detect and (file_size == 0 or file_size >= STALL_MIN_FILE_BYTES)
                # Each executor write must reach the filesystem before a peer can
                # abort the run; buffered close could otherwise flush after ENOSPC.
                f = open(tmp, "ab" if resume > 0 else "wb", buffering=0)
                speed_win: collections.deque = collections.deque(maxlen=8000)
                pub_win: collections.deque = collections.deque(maxlen=600)
                last_pub = dl_t0
                downloaded = resume
                last_check = dl_t0

                try:
                    buf: list[bytes] = []
                    bufsz = 0
                    async for chunk in r.content.iter_chunked(RECV_CHUNK):
                        if fatal_control.is_set():
                            return False, "aborted_disk_full", downloaded
                        if not chunk:
                            break
                        now = time.monotonic()
                        downloaded += len(chunk)
                        speed_win.append((now, len(chunk)))
                        pub_win.append((now, len(chunk)))
                        bytes_acc.append((now, len(chunk)))
                        buf.append(chunk)
                        bufsz += len(chunk)
                        if kill_evt.is_set():
                            raise _StallKill()
                        if bufsz >= WRITE_BUF:
                            data = b"".join(buf)
                            buf = []
                            bufsz = 0
                            if fatal_control.is_set():
                                return False, "aborted_disk_full", downloaded
                            last_write_bytes = len(data)
                            write_persisted_before = os.path.getsize(tmp)
                            await loop.run_in_executor(_POOL, _write, f, data)

                        elapsed = now - dl_t0

                        if now - last_pub >= 0.25:
                            last_pub = now
                            pub_cut = now - 3.0
                            while pub_win and pub_win[0][0] < pub_cut:
                                pub_win.popleft()
                            pub_span = max(min(3.0,now - dl_t0), 0.25) if pub_win else 1.0
                            rec.done_bytes = downloaded
                            rec.live_mbs = sum(b for _, b in pub_win) / pub_span / 1e6

                        if effective_detect and (now - last_check) >= STALL_CHECK_S:
                            last_check = now
                            if elapsed >= STALL_GRACE_S:
                                pct = downloaded / file_size if file_size > 0 else 0.0
                                cutoff = now - STALL_WIN_S
                                while speed_win and speed_win[0][0] < cutoff:
                                    speed_win.popleft()
                                win_bytes = sum(b for _, b in speed_win)
                                if win_bytes >= STALL_MIN_BYTES_IN_WIN and pct < STALL_SAFE_PCT:
                                    win_s = max(now - speed_win[0][0], 1.0)
                                    spd = win_bytes / win_s / 1e6
                                    if spd < STALL_MIN_MBS:
                                        if telem is not None:
                                            telem.stall(
                                                rec.filename, spd, downloaded,
                                                f"slow ({spd:.2f} MB/s, {pct*100:.0f}%) → kill",
                                            )
                                        kill_evt.set()
                                        raise _StallKill()

                    if buf:
                        data = b"".join(buf)
                        if fatal_control.is_set():
                            return False, "aborted_disk_full", downloaded
                        last_write_bytes = len(data)
                        write_persisted_before = os.path.getsize(tmp)
                        await loop.run_in_executor(_POOL, _write, f, data)
                except (_StallKill, aiohttp.ClientError, asyncio.TimeoutError):
                    if not kill_evt.is_set():
                        raise
                    # Stopped, or killed as a stall: what arrived goes to the .tmp
                    # first, or the next attempt fetches up to WRITE_BUF of it again
                    # (a whole file below 16 MiB restarted from zero).
                    if buf and not fatal_control.is_set():
                        data = b"".join(buf)
                        last_write_bytes = len(data)
                        write_persisted_before = os.path.getsize(tmp)
                        await loop.run_in_executor(_POOL, _write, f, data)
                    raise _StallKill() from None
                finally:
                    f.close()

            if fatal_control.is_set():
                return False, "aborted_disk_full", downloaded
            os.replace(tmp, dest)
            dl_s = max(time.monotonic() - dl_t0, 0.001)
            net = downloaded - resume
            if net > 0:
                rec.avg_mbs = net / dl_s / 1e6
            rec.file_bytes = rec.file_bytes or downloaded
            rec.done_bytes = downloaded
            return True, "ok", 0

        except _StallKill:
            if fatal_control.is_set():
                return False, "aborted_disk_full", downloaded
            return False, "stall_killed", downloaded
        except asyncio.TimeoutError:
            if fatal_control.is_set():
                return False, "aborted_disk_full", downloaded
            note(f"timeout att {att+1}", "retry")
            if att < DL_INNER_RETRIES - 1:
                await _pause(1 + att, kill_evt)
                continue
            return False, "timeout", downloaded
        except OSError as e:
            if e.errno == errno.ENOSPC:
                try:
                    persisted = os.path.getsize(tmp)
                except OSError:
                    persisted = 0
                if file_size > 0:
                    needed = max(file_size - persisted, 1)
                else:
                    persisted_in_flush = max(persisted - write_persisted_before, 0)
                    needed = max(last_write_bytes - persisted_in_flush, 1)
                disk_full = fatal_control.report_disk_full(
                    os.path.dirname(os.path.abspath(dest)), needed)
                if disk_full is not None:
                    note(
                        f"Disk full in {disk_full.folder}: need {disk_full.needed_bytes:,} bytes to continue",
                        "fail",
                    )
                    return False, "disk_full", downloaded
                return False, "aborted_disk_full", downloaded
            if fatal_control.is_set():
                return False, "aborted_disk_full", downloaded
            err = str(e)
            note(f"error att {att+1}: {err}", "retry")
            return False, err, downloaded
        except (aiohttp.ClientPayloadError, aiohttp.ServerDisconnectedError):
            if fatal_control.is_set():
                return False, "aborted_disk_full", downloaded
            note(f"connection dropped att {att+1}", "retry")
            if att < DL_INNER_RETRIES - 1:
                await _pause(0.5 * (att + 1), kill_evt)
                continue
            return False, "connection dropped", downloaded
        except Exception as e:
            if fatal_control.is_set():
                return False, "aborted_disk_full", downloaded
            err = str(e)
            note(f"error att {att+1}: {err}", "retry")
            if att < DL_INNER_RETRIES - 1 and ("ContentLengthError" in err or "not enough data" in err.lower()):
                await _pause(0.5 * (att + 1), kill_evt)
                continue
            return False, err, downloaded

    return False, "max retries", 0
