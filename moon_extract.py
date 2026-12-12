"""
moon_extract.py — MoonDownloader extraction layer, rebuilt 2026-07-29.

The extraction layer, imported by moon_engine.py and moon_cli.py.
Both providers changed; the pre-14.4 code fails on every link for different reasons.

fuckingfast.co
    The landing page is Alpine + htmx now and the /dl/ URL is NOT in the HTML at
    all. It is only returned in the `hx-redirect` RESPONSE HEADER of
    POST /f/{id}/go. On top of that, Cloudflare fingerprints TLS: aiohttp's
    ClientHello scores as a bot and gets `cf-mitigated: challenge` -> 403 no matter
    which headers you send, while a Chrome-impersonating ClientHello sails through.
    Extraction therefore goes through curl_cffi; the download engine keeps aiohttp
    because dl.fuckingfast.co serves the file with full Range support.

datanodes.to
    1. The share URL 302s to /download and drops a `file_code` cookie.
    2. Step 1's form is present from the first byte but sits inside a collapsed
       `#downloadReveal` with a `disabled` submit; the Vue scan arms it at ~6s
       (site's own failsafe at 8s). Submitting at t=0 gets you nowhere.
    3. The submit button carries `name="method_free" value="Free Download >>"`.
       The server re-serves step 1 when that pair is missing from the POST body,
       and a synthetic click does not reliably register as the form's submitter.
    4. Exactly ONE POST /download is allowed. A second one re-runs SecSave server
       side and invalidates the token step 2 is holding, after which download2
       fails SecCheck and the server answers with HTML. The old extractor tripped
       this by calling form.submit() and then click-hunting "free download" text.
    5. Step 2 is a <download-countdown> Vue component with Cloudflare Turnstile
       (`:has-captcha="true"`) and adblock detection (`:detect-adblock="true"`).
       The old BLOCKED_DOMS list contains "challenges.cloudflare", so Turnstile
       could never load, and BLOCKED_RES contains "stylesheet", which collapses
       every getBoundingClientRect() to 0x0 and makes the button finder blind.

    6. December 2026: step 1 is back (a "Continue" button over the same form)
       and step 2 is a two-lane panel, "Free download" beside a Premium lane
       whose link reads "Download now". After a 5s countdown the page POSTs
       op=download2 with fetch() (`X-Dn-Dl: 1`), gets `{"url": ...}` back and
       sets document.location to it. The file URL is taken from that answer
       (or from the navigation, when dn_is_file_url() recognises it), and the
       navigation itself is blocked -- see dn_pick_trigger(),
       dn_read_download2() and dn_should_block_external_navigation().

    Turnstile is the load-bearing change: it does not issue a token to a headless
    Chromium. Measured on chromium 131 (headless shell, --headless=new, and a
    persistent profile) the challenge platform answers 401 on
    /cdn-cgi/challenge-platform/h/b/pat/... every time and cf-turnstile-response
    stays empty indefinitely. datanodes therefore needs a non-headless browser —
    see dn_launch_kwargs() / prepare_datanodes_context() below.
"""

import asyncio
import os
import random
import re
import time
from contextlib import asynccontextmanager
from urllib.parse import urlparse, unquote

# `1` switches tracing on; see docs/CONFIGURATION.md. Reading it as
# bool(get(...)) meant every non-empty value counted, MOON_DEBUG=0 included.
DEBUG = os.environ.get("MOON_DEBUG", "0").strip().lower() not in (
    "", "0", "no", "off", "false")

DATANODES_HOST = "datanodes.to"
FUCKINGFAST_HOST = "fuckingfast.co"
SUPPORTED_HOSTS = (DATANODES_HOST, FUCKINGFAST_HOST)


def _d(*a):
    if DEBUG:
        print("   [extract]", *a, flush=True)


def _num(raw, default: str, *, cast=int, lo=None, hi=None):
    """Coerce a configured number, falling back to `default` on junk.

    *A setting that is present but empty is not the same as an absent one. ""
    is what an empty CI variable, an empty line in a sourced .env and
    PowerShell's `$env:X = ""` all hand over, and int("") raises -- so
    MOON_CDP_PORT= used to kill the whole process with a ValueError at import,
    before --help could run at all. Anything that will not cast becomes the
    documented default rather than a traceback, and a number outside the
    documented range is clamped into it: 99999 is not a port Chrome can be
    asked to listen on.*

    Used by both the environment variables and configure(), so a setting means
    the same thing however it arrives.
    """
    try:
        value = cast(raw)
    except (TypeError, ValueError):
        try:
            value = cast(default)
        except (TypeError, ValueError):
            value = 0
    if lo is not None and value < lo:
        value = cast(lo)
    if hi is not None and value > hi:
        value = cast(hi)
    return value


# ══ fuckingfast.co ════════════════════════════════════════════════════════════

FF_HOST        = f"https://{FUCKINGFAST_HOST}"
FF_ID_RE       = re.compile(r"^[A-Za-z0-9]{6,32}$")
FF_DL_RE       = re.compile(r"https://(?:dl\.)?fuckingfast\.co/dl/[A-Za-z0-9_\-]{16,}")
FF_RETRIES     = 3
FF_IMPERSONATE = "chrome"
FALLBACK_UA    = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

try:
    from curl_cffi import AsyncSession as _CurlSession
    HAVE_CURL_CFFI = True
except ImportError:                                  # pragma: no cover
    _CurlSession = None
    HAVE_CURL_CFFI = False

_FF_SESSION = None
_FF_LOCK    = asyncio.Lock()


async def ff_session():
    """Shared TLS-impersonating session; one instance keeps Cloudflare clearance warm.

    *curl_cffi binds its libcurl multi handle to the loop it is constructed on, so
    this must be built inside the running loop — never at import time.*
    """
    global _FF_SESSION
    if not HAVE_CURL_CFFI:
        return None
    async with _FF_LOCK:
        if _FF_SESSION is None:
            _FF_SESSION = _CurlSession(impersonate=FF_IMPERSONATE, timeout=30,
                                       max_clients=64)
        return _FF_SESSION


async def close_ff_session():
    """Call from the same shutdown path that runs _close_sess()."""
    global _FF_SESSION
    if _FF_SESSION is not None:
        try:
            await _FF_SESSION.close()
        except Exception:
            pass  # best-effort cleanup during shutdown
        _FF_SESSION = None


def ff_file_id(url: str) -> str | None:
    """Pull the file id out of any fuckingfast link shape.

    FitGirl links carry the filename as a URL FRAGMENT
    (`https://fuckingfast.co/smeekt12mped#Game.part01.rar`). urlparse drops the
    fragment; a naive rsplit on the raw string does not and yields a bogus id.
    """
    path = urlparse(url).path.strip("/")
    if not path:
        return None
    for part in reversed(path.split("/")):
        if FF_ID_RE.match(part):
            return part
    return None


def _ff_headers(file_id: str) -> dict[str, str]:
    page = f"{FF_HOST}/{file_id}"
    return {
        "Accept":          "*/*",
        "Accept-Language": "en-US,en;q=0.9",
        "HX-Request":      "true",
        "HX-Current-URL":  page,
        "Origin":          FF_HOST,
        "Referer":         page,
        "Sec-Fetch-Dest":  "empty",
        "Sec-Fetch-Mode":  "cors",
        "Sec-Fetch-Site":  "same-origin",
    }


FF_CAPTCHA_MARK = "captcha verification failed"
FF_BROWSER_TIMEOUT = 75.0
FF_CLICK_TRIES = 4
FF_READY_WAIT = 6.0

# The button is gated on `click[!!window.turnstileToken || !!window.dlCleared]`.
# Note the OR: most of the time Turnstile clears itself here and never hands out
# a visible token, so insisting on cf-turnstile-response waits for something that
# is not coming. Either flag being set means the trigger is armed.
FF_READY_JS = """() => !!(window.turnstileToken || window.dlCleared)"""

# No <form> on the page any more -- htmx owns the submit, so the hx-post element
# is what has to be clicked.
FF_CLICK_JS = """() => {
    const el = document.querySelector('[hx-post*="/go"]');
    if (!el) return false;
    el.click();
    return true;
}"""


async def _ff_browser_extract(get_browser, url: str, file_id: str) -> str | None:
    """Resolve one fuckingfast link in the shared browser, after /go returned 403.

    fuckingfast put Cloudflare Turnstile in front of POST /f/<id>/go in August
    2026 and the server answers `captcha verification failed` without a token,
    which plain HTTPS cannot mint at any TLS fingerprint.

    Two things this has to copy from a human rather than from the datanodes flow:
    the challenge usually clears itself, so the wait is on the trigger being
    armed and not on a token appearing; and the first click opens an ad tab
    instead of submitting, so the tab is closed and the button pressed again.
    """
    # Revalidated like a datanodes extraction, so a Chrome that crashed is
    # respawned here too instead of failing every browser step after it.
    browser = await ensure_live_browser(await get_browser())
    found: list[str] = []

    async def _on_response(resp):
        if "/go" in resp.url:
            target = resp.headers.get("hx-redirect") or ""
            if "/dl/" in target:
                found.append(target.strip())

    async def _block_dl(route):
        # The URL is what we want, not the bytes: the engine downloads it with
        # range support. Following the redirect here would start a second,
        # untracked copy of the whole file inside Chrome.
        await route.abort()

    # Through the SAME pooled context datanodes uses. Giving each link its own
    # browser.new_context() is the v14.6 mistake recorded above acquire_lane:
    # several identities from one IP in quick succession read as a bot farm.
    async with acquire_lane(browser) as context:
        page = await context.new_page()
        page.on("response", _on_response)

        async def _close_ad(popup):
            # The interstitial the first click opens. Closing it is what lets the
            # second click reach the trigger, exactly as a person does it.
            try:
                await popup.close()
                _d(f"ff {file_id}: closed an ad tab")
            except Exception:
                pass    # popup already gone

        # Both of these are bound to the PAGE, not to the context. The context is
        # shared and lives for the whole session, so a handler or a route added
        # per link would pile up on it: after a few links every popup fires N
        # stale closures and every request walks N route handlers. Page-scoped,
        # they die with the page.
        page.on("popup", lambda pg: asyncio.ensure_future(_close_ad(pg)))
        await page.route("**/dl/*", _block_dl)
        try:
            await page.goto(f"{FF_HOST}/{file_id}", wait_until="domcontentloaded",
                            timeout=45000)

            # Give the challenge a chance to clear on its own; only reach for the
            # widget if it is actually sitting there interactive.
            t_ready = time.monotonic()
            while time.monotonic() - t_ready < FF_READY_WAIT:
                if await _dn_eval(page, FF_READY_JS, default=False):
                    break
                if await _dn_eval(page, DN_WIDGET_BOX_JS):
                    await dn_solve_turnstile(page, DN_HEADLESS)
                    break
                await asyncio.sleep(0.4)
            # Measured on the live page: this flag never arms, and the click
            # submits regardless -- htmx evaluates the trigger against its own
            # state, not against what we can read. Logged, never gated on.
            armed = await _dn_eval(page, FF_READY_JS, default=False)
            _d(f"ff {file_id}: trigger {'armed' if armed else 'not armed'} "
               f"after {time.monotonic() - t_ready:.1f}s")

            deadline = time.monotonic() + FF_BROWSER_TIMEOUT
            for attempt in range(FF_CLICK_TRIES):
                if found or time.monotonic() > deadline:
                    break
                if not await _dn_eval(page, FF_CLICK_JS, default=False):
                    _d(f"ff {file_id}: no hx-post trigger on the page")
                    return None
                _d(f"ff {file_id}: download click {attempt + 1}")
                t_click = time.monotonic()
                while (not found and not page.is_closed()
                       and time.monotonic() - t_click < 8.0 and time.monotonic() < deadline):
                    await asyncio.sleep(0.2)

            if found:
                _d(f"ff {file_id}: resolved in the browser")
                return found[0]
            _d(f"ff {file_id}: no hx-redirect after {FF_CLICK_TRIES} clicks")
            return None
        finally:
            try:
                await page.close()
            except Exception:   # page already gone with a crashed browser
                pass


async def extract_fuckingfast(url: str, get_browser=None) -> str | None:
    """Resolve a fuckingfast.co share link to its direct dl.fuckingfast.co URL.

    No browser. Returns the direct URL, or None for an unparseable id, a dead
    file, or a challenge that survives FF_RETRIES. Measured 0.23-0.33s per link
    against live FitGirl parts; the returned URL answers 206 with a correct
    Content-Range and `Content-Disposition: attachment` under plain aiohttp.

    Depends on the host module for `_sess` and `USER_AGENTS` only in the degraded
    no-curl_cffi path.
    """
    file_id = ff_file_id(url)
    if not file_id:
        return None

    go_url = f"{FF_HOST}/f/{file_id}/go"
    hdrs   = _ff_headers(file_id)
    sess   = await ff_session()

    needs_captcha = False
    for attempt in range(FF_RETRIES):
        try:
            if sess is not None:
                r      = await sess.post(go_url, headers=hdrs, data=b"",
                                         allow_redirects=False)
                status = r.status_code
                target = r.headers.get("hx-redirect")
                body   = "" if target else r.text
            else:
                # Degraded: only reachable if the host ever drops the TLS challenge.
                # _sess / USER_AGENTS are provided by the host module.
                host_sess = globals().get("_sess")
                host_uas  = globals().get("USER_AGENTS") or [FALLBACK_UA]
                if host_sess is None:
                    return None
                async with host_sess().post(
                        go_url,
                        headers={**hdrs, "User-Agent": random.choice(host_uas)},
                        data=b"", allow_redirects=False) as r:
                    status = r.status
                    target = r.headers.get("hx-redirect")
                    body   = "" if target else await r.text()

            if target and "/dl/" in target:
                return target.strip()
            if status == 404 or "not found" in body[:400].lower():
                _d("ff dead file", file_id)
                return None
            m = FF_DL_RE.search(body)          # legacy shape, if they ever revert
            if m:
                return m.group()
            if status == 403 and FF_CAPTCHA_MARK in body[:200].lower():
                # Retrying this over HTTP cannot help: the token is the point.
                needs_captcha = True
                break
            _d(f"ff {file_id}: status={status} no hx-redirect")
        except Exception as e:
            # network or parsing error triggers a retry
            _d(f"ff {file_id}: {type(e).__name__} {e}")

        if attempt + 1 < FF_RETRIES:
            await asyncio.sleep(0.6 * (attempt + 1))

    if needs_captcha and get_browser is not None:
        _d(f"ff {file_id}: captcha required - falling back to the browser")
        return await _ff_browser_extract(get_browser, url, file_id)
    if needs_captcha:
        _d(f"ff {file_id}: captcha required and no browser available")

    return None


# ══ datanodes.to ══════════════════════════════════════════════════════════════

# Only heavy media is dropped. Stylesheets MUST load: the button finder measures
# getBoundingClientRect(), and with CSS blocked every element collapses to 0x0.
# Ad hosts must load too — step 2 runs `:detect-adblock="true"`.
DN_BLOCKED_RES = {"image", "media", "font"}

DN_ALWAYS_ALLOW = (
    "challenges.cloudflare.com",   # Turnstile — step 2 cannot pass without it
    "cdn-cgi/challenge-platform",  # Cloudflare JS detections
    DATANODES_HOST,
)

# Pure telemetry only. Nothing ad-shaped, on purpose.
DN_BLOCKED_DOMS = {
    "google-analytics.com", "analytics.google.com", "stats.g.doubleclick.net",
    "hotjar", "clarity.ms", "facebook.com/tr",
}

DN_FILE_EXT = re.compile(
    r"\.(?:r(?:ar|\d{2})|zip|7z|tar|gz|bin|iso|exe|mkv|mp4|part\d+)(?:$|[?#])", re.I)

DN_STEP1_GATE_TIMEOUT = 22.0
DN_STEP2_TIMEOUT      = 420.0
# Step 2 is a chain of buttons, not one button: each click can reveal the next.
# The cap stops a page that cycles labels from being clicked until the deadline.
DN_STEP2_MAX_CLICKS   = 4
# Auto-click budget. After this the widget is left alone so a human sitting at the
# headful window can tick it; DN_MANUAL_CAPTCHA_TIMEOUT is that grace period.
DN_CAPTCHA_AUTO_TIMEOUT   = 45.0
DN_MANUAL_CAPTCHA_TIMEOUT = _num(os.environ.get("MOON_DN_CAPTCHA_WAIT"),
                                 "240", cast=float, lo=0)
DN_CAPTCHA_RECLICK        = 13.0

# ── datanodes official API (no captcha, no countdown, no browser) ─────────────
# One free click on https://datanodes.to/account mints a key. With MOON_DN_API_KEY
# set, extraction is a single JSON GET and the whole two-step Turnstile flow is
# skipped, which is the only sane way to pull a 40-part repack.
DN_API_KEY      = os.environ.get("MOON_DN_API_KEY", "").strip()
DN_API_ENDPOINT = "https://datanodes.to/api/file/direct_link"
DN_CODE_RE      = re.compile(r"^[A-Za-z0-9]{8,20}$")

DN_STEALTH_JS = """
Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
window.chrome = window.chrome || {runtime: {}, loadTimes: () => {}, csi: () => {},
                                  app: {isInstalled: false}};
Object.defineProperty(navigator, 'plugins',
    {get: () => ({length: 5, 0: {}, 1: {}, 2: {}, 3: {}, 4: {}})});
Object.defineProperty(navigator, 'languages', {get: () => ['en-US', 'en']});
Object.defineProperty(navigator, 'hardwareConcurrency', {get: () => 8});
Object.defineProperty(navigator, 'maxTouchPoints', {get: () => 0});
const _gp = WebGLRenderingContext.prototype.getParameter;
WebGLRenderingContext.prototype.getParameter = function (p) {
    if (p === 37445) return 'Intel Inc.';
    if (p === 37446) return 'Intel Iris OpenGL Engine';
    return _gp.apply(this, arguments);
};
"""

DN_DEAD_JS = """() => {
    const t = (document.body?.innerText || '').toLowerCase();
    return t.includes('file not found') || t.includes('could not be found')
        || t.includes('file was deleted') || t.includes('has been removed')
        || t.includes('file expired') || t.includes('no such file');
}"""

DN_SHAPE_JS = """() => {
    // Which of the two shapes the server sent. datanodes dropped step 1 in
    // August 2026 and now serves step 2 on the first response, but only
    // fills it in once Cloudflare has been cleared -- before that the page
    // is a stub with no controls at all, which is why this cannot key off
    // 'no step 1 found' and has to wait for positive evidence of either.
    if (document.getElementById('downloadReveal') &&
        document.getElementById('method_free')) return 'step1';
    const txt = document.body ? (document.body.innerText || '') : '';
    if (/step\\s*2\\s*of\\s*2/i.test(txt)) return 'step2';
    // The method chooser itself: 'Free Download / Standard speed'. Matching
    // the label rather than a tag, because Vue consumes <download-countdown>
    // when it mounts and the attributes go with it.
    for (const e of document.querySelectorAll('button, a, [role=button]')) {
        if (/free\\s*download/i.test(e.innerText || '')) return 'step2';
    }
    return 'unknown';
}"""

DN_GATE_JS = """(force) => {
    const w = document.getElementById('downloadReveal');
    const b = document.getElementById('method_free');
    if (!w || !b) return {present: false, ready: false};
    const cs = getComputedStyle(w);
    let ready = !b.disabled && cs.pointerEvents !== 'none' && cs.opacity !== '0';
    if (!ready && force) {
        w.style.maxHeight = 'none'; w.style.opacity = '1';
        w.style.transform = 'none'; w.style.pointerEvents = 'auto';
        b.disabled = false;
        ready = true;
    }
    return {present: true, ready: ready};
}"""

# One POST /download, ever — a second invalidates the token step 2 holds.
DN_LATCH_JS = """() => {
    if (window.__moonLatched) return false;
    window.__moonLatched = true;
    const f = document.getElementById('downloadForm');
    if (f) {
        const native = f.submit.bind(f);
        let used = false;
        f.submit = function () { if (used) return; used = true; return native(); };
    }
    return true;
}"""

# `method_free` must be in the body or the server just re-serves step 1, and a
# synthetic click is not a reliable submitter here, so materialise the pair.
DN_SUBMIT_JS = """() => {
    const f = document.getElementById('downloadForm');
    if (!f) return false;
    if (!f.querySelector('input[type=hidden][name=method_free]')) {
        const i = document.createElement('input');
        i.type = 'hidden'; i.name = 'method_free'; i.value = 'Free Download >>';
        f.appendChild(i);
    }
    f.submit();
    return true;
}"""

# Every visible, enabled control on the page, read the same way by the probe
# and by the click. Only the first line of a label counts: the step-2 buttons
# carry a subtitle under the action ("Free download" / "5 second wait, ...").
_DN_CONTROLS_JS = """
    const dnControls = () => {
        const out = [];
        for (const el of document.querySelectorAll('button, a, input[type=submit]')) {
            if (el.disabled) continue;
            const r = el.getBoundingClientRect();
            if (r.width * r.height <= 0) continue;
            const label = (el.innerText || el.value || '').trim().split('\\n')[0].trim().toLowerCase();
            if (!label) continue;
            const href = (el.closest('a[href]')?.getAttribute('href') || '').trim().toLowerCase();
            out.push({el: el, label: label,
                      navigates: !!href && !href.startsWith('#') && !href.startsWith('javascript:')});
        }
        return out;
    };
"""

DN_STEP2_JS = "() => {" + _DN_CONTROLS_JS + """
    const t = (document.body?.innerText || '').toLowerCase();
    const tok = document.querySelector('[name="cf-turnstile-response"]');
    const captcha = document.querySelectorAll('.cf-turnstile').length > 0
                 || document.querySelectorAll('iframe[src*="challenges.cloudflare"]').length > 0;
    return {
        captcha:  captcha,
        solved:   !!(tok && tok.value),
        // Turnstile's OWN error state -- distinct from "not solved yet". Waiting
        // out the normal captcha budget here just burns minutes on a widget that
        // will never recover on its own; the caller bails immediately instead.
        hardFail: t.includes('verification failed') || t.includes('challenge failed'),
        adblock:  t.includes('adblock') || t.includes('ad blocker'),
        // dn_pick_trigger() decides; the page only reports what is on it.
        controls: dnControls().map(c => ({label: c.label, navigates: c.navigates})),
    };
}"""

DN_CLICK_JS = "(label) => {" + _DN_CONTROLS_JS + """
    for (const c of dnControls()) {
        if (c.label === label && !c.navigates) { c.el.click(); return true; }
    }
    return false;
}"""

# Ad overlays hijack z-index on bare <div>s directly under body; the real UI is
# inside #app, so dropping unnamed body-level layers is safe.
DN_OVERLAY_JS = """() => {
    for (const el of document.querySelectorAll('body > div')) {
        if (el.id || el.className) continue;
        const s = el.getAttribute('style') || '';
        if (s.includes('z-index') || s.includes('position: fixed')) el.remove();
    }
    for (const el of document.querySelectorAll('body > iframe, body > ins')) el.remove();
}"""


DN_HEADLESS = False       # updated by dn_launch_kwargs(); read by the captcha step

# Hidden by default. A hidden Chrome cannot be a headless one -- Turnstile hands
# a headless build no token, see the module docstring -- so it is an ordinary
# window parked outside every monitor. Measured with Chrome 159 on two monitors,
# one of them at negative coordinates: the window stays off both, its page
# reports `visible` for as long as it is open, with requestAnimationFrame at
# 60/s and unthrottled timers, and new tabs and plain window.open() tabs open
# inside it. The second flag drops the "Restore pages?" bubble Chrome shows after
# a terminated run (shutdown_chrome() ends every run that way), which Chrome
# would otherwise place on a monitor.
# MOON_SHOW_CHROME=1, or "Show Chrome" in the GUI, launches the window the way it
# always was, to watch a host's pages when a site change breaks the flow.
SHOW_CHROME = os.environ.get("MOON_SHOW_CHROME", "0").strip().lower() not in (
    "", "0", "no", "off", "false")
HIDDEN_WINDOW_ARGS = (
    "--window-position=-32000,-32000",
    "--hide-crash-restore-bubble",
)


def dn_launch_kwargs(launch_args: list[str], headless: bool | None = None) -> dict:
    """Launch kwargs for a datanodes-capable browser.

    Turnstile hands out no token to a headless Chromium — the challenge platform
    answers 401 on its /pat/ endpoint and cf-turnstile-response stays empty — so
    headless defaults to False here. Override with MOON_DN_HEADLESS=1 only if you
    have wired in a captcha solver.

    *`--disable-blink-features=AutomationControlled` alone is not enough; the flag
    hides one signal, and the init script in prepare_datanodes_context() covers
    navigator.webdriver / plugins / WebGL vendor.*
    """
    global DN_HEADLESS
    if headless is None:
        headless = os.environ.get("MOON_DN_HEADLESS") == "1"
    DN_HEADLESS = headless
    args = [a for a in launch_args if a not in ("--disable-gpu", "--no-zygote")]
    if "--disable-blink-features=AutomationControlled" not in args:
        args.append("--disable-blink-features=AutomationControlled")
    if not headless and not SHOW_CHROME:
        args += [a for a in HIDDEN_WINDOW_ARGS if a not in args]
    return {"headless": headless, "args": args}


async def prepare_datanodes_context(context) -> None:
    """Install the stealth init script on a context before any datanodes page loads."""
    from playwright.async_api import Error as PlaywrightError
    try:
        await context.add_init_script(DN_STEALTH_JS)
    except PlaywrightError:
        pass


class PageGone(Exception):
    """The page under an extraction is gone: Chrome crashed or was closed, or the tab crashed."""


async def _dn_eval(page, js, arg=None, default=None, tries: int = 4):
    """page.evaluate() that survives a navigation landing mid-call.

    *Step 1 is a form-POST navigation, so Playwright will raise "Execution context
    was destroyed" on any probe that overlaps it. Retry instead of trusting.*

    A page that is gone raises PageGone instead. Every polling loop of the flow
    reads the page through here, and a dead page read as "not ready yet" kept
    them polling it until their budgets ran out, up to 7 minutes. Playwright 1.63
    says "has been closed" within 0.06 s of chrome.exe going away, and "Target
    crashed" on every call to a tab whose renderer died, which stays open.
    """
    from playwright.async_api import Error as PlaywrightError
    for i in range(tries):
        try:
            return await (page.evaluate(js, arg) if arg is not None else page.evaluate(js))
        except PlaywrightError as e:
            msg = str(e)
            if page.is_closed() or "has been closed" in msg or "Target crashed" in msg:
                raise PageGone("Chrome closed or crashed under the extraction") from None
            if ("Execution context was destroyed" not in msg
                    and "Target closed" not in msg and "navigation" not in msg):
                return default
            await asyncio.sleep(0.35 * (i + 1))
    return default


def dn_is_file_url(candidate: str, landing_host: str, want_name: str | None,
                   self_urls: frozenset) -> bool:
    """True when a request looks like the final file handoff rather than page chrome.

    Deliberately not keyed on the literal string "dlproxy" — that token is what the
    old extractor waited on and it is the churn-prone part of the flow. The share
    URL ends in the filename too, so anything on the landing host needs an explicit
    handoff marker; without that guard the very first navigation matches its own
    filename, gets aborted by the route handler, and goto() dies with ERR_FAILED.
    """
    if len(candidate) < 40 or candidate in self_urls:
        return False
    low  = candidate.lower()
    p    = urlparse(candidate)
    host = p.netloc.lower()
    path = unquote(p.path)

    if path in ("", "/") or path.rstrip("/") in ("/download", "/premium", "/login"):
        return False

    base = landing_host[4:] if landing_host.startswith("www.") else landing_host
    if host in (landing_host, base, f"www.{base}"):
        return "dlproxy" in low or "/dl/" in path or path.startswith("/d/")

    if re.match(r"^(?:s\d+|dl\d*|cdn\d*|node\d*|fs\d+|files?)\.", host) and \
       (DN_FILE_EXT.search(path) or "/d/" in path or "/dl/" in path):
        return True
    if "dlproxy" in low or DN_FILE_EXT.search(path):
        return True
    if want_name and want_name.lower() in low:
        return True
    return False


def dn_should_block_external_navigation(candidate: str, landing_host: str, *,
                                        is_navigation: bool, is_main_frame: bool) -> bool:
    """True when a top-level navigation would take the tab off datanodes.

    During extraction the tab has two places to be: datanodes' own pages and a
    Cloudflare challenge. A top-level navigation anywhere else is one of two
    things, and neither may load. An ad taking over the tab throws away the
    step-2 page and the token it holds. The handoff to the file host is the
    other: the page sets `document.location` to the file once download2 has
    answered, and letting that through makes Chrome fetch the whole file next
    to the copy the engine downloads. Blocking it costs nothing: download2's
    answer names the file, and the route handler has already taken the URL if
    dn_is_file_url recognises it. Being blocked never makes a navigation the
    file, though: an ad's redirect looks just like the handoff.

    Subresources and child frames are left alone -- the ad iframes and
    Turnstile live there, and the step-2 page needs both.
    """
    if not is_navigation or not is_main_frame:
        return False
    host = (urlparse(candidate).hostname or "").lower()
    if not host:
        return False        # about:blank, data:, blob: -- nothing to leave for
    base = landing_host[4:] if landing_host.startswith("www.") else landing_host
    if host in (landing_host, base, f"www.{base}"):
        return False
    return not (host == "challenges.cloudflare.com"
                or host.endswith(".challenges.cloudflare.com"))


def dn_read_download2(payload) -> tuple[str | None, str | None]:
    """Read the JSON answer to the step-2 POST: (file_url, problem).

    Step 2 no longer hands the file over by navigating on its own. The
    countdown component POSTs op=download2 with fetch(), marked `X-Dn-Dl: 1`,
    and the file URL comes back as JSON. The page handles three answers, in
    this order, and so does this:

    - `{"reload": true}`: the robot check did not go through. The page reloads
      itself once, then gives up with an error.
    - `{"url": "..."}`: percent-encoded; the page runs decodeURIComponent on it
      and navigates there.
    - `{"error": "..."}`: shown to the user as is.

    Anything else -- no JSON at all included -- is a problem, never a URL.
    """
    if not isinstance(payload, dict):
        return None, "no JSON in the answer"
    if payload.get("reload"):
        return None, "reload"
    raw = payload.get("url")
    if isinstance(raw, str) and raw.strip():
        url = unquote(raw.strip())
        p = urlparse(url)
        if p.scheme in ("http", "https") and p.hostname:
            return url, None
        return None, f"unusable url {raw[:60]!r}"
    if payload.get("error"):
        return None, str(payload["error"])[:200]
    return None, "no url in the answer"


# A step-2 control worth pressing, matched on the first line of its label.
DN_TRIGGER_RE = re.compile(
    r"start download|download now|get link|proceed to download|download file|free download")
# The free chain never runs through these, however the control is worded.
DN_TRIGGER_SKIP_RE = re.compile(r"premium|torrent")


def dn_pick_trigger(controls) -> str | None:
    """Pick the step-2 control to press, from what DN_STEP2_JS reported.

    datanodes put a Premium pitch into the countdown panel, and its link reads
    "Download now". The extractor pressed it right after "Free download", and
    the tab left for /premium with the free flow in it. A control that
    navigates -- an <a> with a real href -- is never part of the free chain,
    whatever it says: the chain is buttons that run script on the page. Returns
    the label of the first control that qualifies, or None.
    """
    for c in controls or ():
        label = (c.get("label") or "").strip().lower()
        if not label or len(label) > 60 or c.get("navigates"):
            continue
        if DN_TRIGGER_SKIP_RE.search(label):
            continue
        if DN_TRIGGER_RE.search(label):
            return label
    return None


def dn_file_code(url: str) -> str | None:
    """Extract the datanodes file_code from a share URL (`/{code}/{filename}`)."""
    for part in urlparse(url).path.strip("/").split("/"):
        if DN_CODE_RE.match(part):
            return part
    return None


def dn_link_names_file(url: str) -> bool:
    """True when a share link carries the file's name, as `/{code}/{filename}` or a #fragment.

    Both front-ends name a file from its link before extraction. A bare
    `datanodes.to/{code}` gives them only the code, with no extension, so such a
    file takes the name extraction finds (see adopt_extracted_name()).
    """
    p = urlparse(url)
    if p.fragment:
        return True
    last = p.path.split("/")[-1]
    return bool(last) and last != dn_file_code(url)


# What the page calls the file. The step-1 form posts it as `fname`, beside
# `op=download1`. Step 2 has no such form, but its heading carries the name in
# its title. The page also holds a bare fname input outside every form that
# reads "Download", so only fields inside a form are collected.
DN_NAME_JS = """() => ({
    forms: [...document.forms].map(f => [
        (f.querySelector('input[name="op"]') || {}).value || '',
        (f.querySelector('input[name="fname"]') || {}).value || '']),
    heading: (document.querySelector('.dl-fname[title]') || {title: ''}).title || '',
})"""


def dn_pick_name(facts) -> str | None:
    """The file's name from what DN_NAME_JS reported, or None.

    The download form's fname first, then the step-2 heading. The file URL no
    longer helps: it is a token URL now, with no name in it.
    """
    if not isinstance(facts, dict):
        return None
    for entry in facts.get("forms") or ():
        if not isinstance(entry, (list, tuple)) or len(entry) != 2:
            continue
        op, fname = (str(v or "").strip() for v in entry)
        if op.lower().startswith("download") and fname:
            return fname
    return str(facts.get("heading") or "").strip() or None


def dn_name_from_url(file_url: str | None) -> str | None:
    """The file's name when its URL ends in one, as the API's `/d/{token}/{filename}` does."""
    if not file_url:
        return None
    last = unquote(urlparse(file_url).path.rsplit("/", 1)[-1]).strip()
    return last if DN_FILE_EXT.search(last) else None


async def extract_datanodes_api(url: str, api_key: str | None = None) -> str | None:
    """Resolve a datanodes link through the official API — no browser, no captcha.

    GET /api/file/direct_link?file_code=..&key=.. -> {"status":200,
        "result":{"url":"https://sN.datanodes.to/d/.../file.rar","size":N}}

    Returns None when no key is configured or the API refuses, so the caller can
    fall back to the browser flow.

    *The endpoint answers HTTP 200 even for failures — the real outcome is the JSON
    `status` field, so never branch on the HTTP code here.*
    """
    key = (api_key or DN_API_KEY).strip()
    code = dn_file_code(url)
    if not key or not code:
        return None

    target = f"{DN_API_ENDPOINT}?file_code={code}&key={key}"
    try:
        sess = await ff_session()
        if sess is not None:
            r = await sess.get(target)
            payload = r.json()
        else:
            host_sess = globals().get("_sess")
            if host_sess is None:
                return None
            async with host_sess().get(target) as r:
                payload = await r.json(content_type=None)
    except Exception as e:
        # swallow network/JSON errors and fall back to scraping
        _d("dn api error:", type(e).__name__, str(e)[:90])
        return None

    if not isinstance(payload, dict):
        return None
    if payload.get("status") != 200:
        msg = payload.get("msg") or "unknown error"
        if "not allowed" in str(msg).lower():
            _d("dn api: direct_link is premium-only on this account "
               "(account/info shows premium_expire: null) — falling back to the browser")
        else:
            _d(f"dn api rejected {code}: {msg}")
        return None
    direct = (payload.get("result") or {}).get("url")
    if direct:
        _d(f"dn api ok {code} -> {direct[:70]}")
        return direct
    return None


DN_WIDGET_BOX_JS = """() => {
    // datanodes renders the widget with class="cf-turnstile"; fuckingfast uses
    // id="cf-turnstile", and its challenge iframe carries no src at all, so
    // neither of the two original lookups matched there and the auto-click was
    // left without a target -- the box simply sat there, never ticked.
    const d = document.querySelector('.cf-turnstile, #cf-turnstile, [data-sitekey]')
          || document.querySelector('iframe[src*="challenges.cloudflare"]')?.parentElement;
    if (!d) return null;
    d.scrollIntoView({block: 'center', behavior: 'instant'});
    const r = d.getBoundingClientRect();
    if (r.width < 40 || r.height < 20) return null;
    return {x: r.x, y: r.y, w: r.width, h: r.height};
}"""

DN_TOKEN_JS = """() => {
    const i = document.querySelector('[name="cf-turnstile-response"]');
    return i && i.value ? i.value.length : 0;
}"""

DN_HARD_FAIL_JS = """() => {
    const t = (document.body?.innerText || '').toLowerCase();
    return t.includes('verification failed') || t.includes('challenge failed');
}"""


async def _dn_click_turnstile(page) -> str:
    """Tick the Turnstile checkbox with a trusted input event.

    Turnstile is served in interactive mode here — it renders a 'Verify you are
    human' checkbox that must be clicked, and it will not solve on its own.

    *A JS `element.click()` produces an untrusted event that Turnstile ignores.
    Playwright's locator click and page.mouse.* both go through CDP
    Input.dispatchMouseEvent, which the widget accepts.*
    """
    from playwright.async_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeoutError
    # Preferred: let Playwright reach into the cross-origin challenge frame. Guard
    # on the iframe existing first — frame_locator waits out its full timeout per
    # selector otherwise, which burns 12s an attempt for nothing.
    has_frame = await _dn_eval(
        page,
        """() => document.querySelectorAll('iframe[src*="challenges.cloudflare"]').length""",
        default=0)
    if has_frame:
        for sel in ('input[type="checkbox"]', 'label', 'body'):
            try:
                frame  = page.frame_locator('iframe[src*="challenges.cloudflare"]')
                target = frame.locator(sel).first
                await target.click(timeout=4000)
                return f"frame:{sel}"
            except (PlaywrightError, PlaywrightTimeoutError):
                continue

    # Fallback: real mouse at the widget's checkbox, with some pointer entropy
    # first — Turnstile scores mouse movement, a teleporting cursor looks synthetic.
    box = await _dn_eval(page, DN_WIDGET_BOX_JS)
    if not box:
        return ""
    cx = box["x"] + 30
    cy = box["y"] + box["h"] / 2
    try:
        await page.mouse.move(cx - 140, cy - 70, steps=14)
        await asyncio.sleep(0.2)
        await page.mouse.move(cx - 40, cy - 12, steps=10)
        await asyncio.sleep(0.15)
        await page.mouse.move(cx, cy, steps=8)
        await asyncio.sleep(0.2)
        await page.mouse.click(cx, cy, delay=95)
        return f"mouse:({cx:.0f},{cy:.0f})"
    except (PlaywrightError, PlaywrightTimeoutError) as e:
        _d("turnstile click failed:", str(e)[:70])
        return ""


# Where moon_extract speaks to the person running the batch, as opposed to the
# MOON_DEBUG trace: the console always, and a callable taking the message when one
# is set. The GUI engine sets it to its LOG panel for the length of a run.
on_notice = None


def _notice(msg: str) -> None:
    print(f"\n  >>> {msg} <<<\n", flush=True)
    if on_notice is not None:
        on_notice(msg)


async def dn_solve_turnstile(page, headless: bool) -> bool:
    """Get a Turnstile token: auto-click first, then leave it to the human.

    Returns True once cf-turnstile-response is populated. On a window the user
    can see they can always tick the box themselves, so a failed auto-click
    degrades to a prompt instead of a dead link. A window parked off-screen (see
    SHOW_CHROME) has nobody to ask, like a headless one: it stops after the
    auto-click budget and says how to show Chrome. Bails immediately (does not
    burn the rest of its budget) the moment the widget shows its own
    "Verification failed" state — that is not a click problem, clicking it more
    will not help.
    """
    t0          = time.monotonic()
    attempts    = 0
    last_click  = 0.0
    prompted    = False
    nobody      = headless or not SHOW_CHROME
    budget      = DN_CAPTCHA_AUTO_TIMEOUT + (0.0 if nobody else DN_MANUAL_CAPTCHA_TIMEOUT)

    while time.monotonic() - t0 < budget:
        if await _dn_eval(page, DN_TOKEN_JS, default=0):
            _d(f"turnstile solved after {time.monotonic() - t0:.1f}s "
               f"({attempts} auto-click attempt(s))")
            return True
        if await _dn_eval(page, DN_HARD_FAIL_JS, default=False):
            _d(f"turnstile hard-failed after {time.monotonic() - t0:.1f}s "
               f"({attempts} auto-click attempt(s)) — stopping, not retrying clicks")
            return False

        elapsed = time.monotonic() - t0
        if elapsed < DN_CAPTCHA_AUTO_TIMEOUT:
            if time.monotonic() - last_click > DN_CAPTCHA_RECLICK:
                last_click = time.monotonic()
                attempts  += 1
                how = await _dn_click_turnstile(page)
                _d(f"turnstile click attempt {attempts}: {how or 'no target'}")
        elif not prompted:
            prompted = True
            if headless:
                _d("turnstile unsolved and browser is headless — no human to ask")
                return False
            if not SHOW_CHROME:
                break
            _notice("Tick the 'Verify you are human' checkbox in the browser "
                    f"window (waiting {int(DN_MANUAL_CAPTCHA_TIMEOUT)}s)")

        await asyncio.sleep(0.6)

    if not headless and not SHOW_CHROME:
        _notice("Turnstile wants a manual tick, but Chrome is hidden: switch on "
                "'Show Chrome' (MOON_SHOW_CHROME=1) and run the link again")
    _d("turnstile never solved")
    return False


async def _extract_datanodes_on_context(context, url: str, headless: bool,
                                        named: dict | None = None) -> tuple[str | None, str | None]:
    """Drive the two-step browser flow on an already-open context.

    302 -> /download, ~6s scan reveal, one POST carrying method_free, then
    Turnstile, "Free download", a 5s countdown and the download2 POST whose
    JSON answer names the file. Returns (None, None) for dead files, an
    unopened gate, an unsolved Turnstile, or a download2 answer without a URL.
    Called by extract_datanodes(), which owns lane acquisition — this half
    owns only the page-level flow. What the page calls the file goes into
    named["name"] when a dict is passed (see dn_pick_name).
    """
    from playwright.async_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeoutError

    page      = await context.new_page()
    captured  = asyncio.Event()
    holder: list[str] = []

    landing_host = urlparse(url).netloc.lower()
    want_name    = unquote(urlparse(url).path).rsplit("/", 1)[-1] or None
    if want_name and not DN_FILE_EXT.search(want_name):
        want_name = None
    self_urls = frozenset({url, url.split("#")[0],
                           f"https://{landing_host}/download",
                           f"https://{landing_host}/download/"})

    def _capture(candidate: str, how: str) -> None:
        holder.append(candidate)
        captured.set()
        _d(f"captured ({how})", candidate[:110])

    def _take(candidate: str) -> bool:
        if captured.is_set() or not candidate:
            return False
        if dn_is_file_url(candidate, landing_host, want_name, self_urls):
            _capture(candidate, "file URL")
            return True
        return False

    # download2 is the step-2 POST the page marks with X-Dn-Dl. Its JSON answer
    # names the file, and the page navigates there as soon as it has read it.
    # dl2_problems holds the answers that named no file, or could not be read,
    # which the step-2 loop gives up on.
    dl2_problems: list[str] = []
    dl2_reads: list = []     # the readers' tasks, kept so none is collected mid-read

    async def _read_download2(resp):
        try:
            payload = await resp.json()
        except (PlaywrightError, ValueError) as e:
            found, problem = None, f"unreadable answer: {type(e).__name__}"
        else:
            found, problem = dn_read_download2(payload)
        if captured.is_set():
            return
        if found:
            _capture(found, "download2 answer")
        else:
            dl2_problems.append(problem)
            _d(f"download2 answered without a file URL: {problem}")

    def _on_response(resp):
        req = resp.request
        if req.method == "POST" and req.headers.get("x-dn-dl"):
            dl2_reads.append(asyncio.ensure_future(_read_download2(resp)))

    async def on_route(route):
        req   = route.request
        u, rt = req.url, req.resource_type
        try:
            if _take(u):
                await route.abort()          # URL is all we need; aiohttp transfers
                return
            if dn_should_block_external_navigation(
                    u, landing_host,
                    is_navigation=req.is_navigation_request(),
                    is_main_frame=req.frame == page.main_frame):
                if not captured.is_set():
                    _d(f"blocked a same-tab navigation off the site: {u[:110]}")
                # "aborted" leaves the step-2 page where it is. Any other error
                # commits Chrome's error page over it, and download2's answer
                # can no longer be read.
                await route.abort("aborted")
                return
            if any(a in u for a in DN_ALWAYS_ALLOW):
                await route.continue_()
                return
            if rt in DN_BLOCKED_RES or any(d in u for d in DN_BLOCKED_DOMS):
                await route.abort()
                return
            await route.continue_()
        except PlaywrightError:
            pass # Ignore route abort/continue race conditions during request interception

    await page.route("**/*", on_route)
    # A same-tab navigation, a popup, or a real download event also carries the
    # URL, and none of those reliably reach the route handler.
    my_popups: list = []

    def _on_popup(pop):
        my_popups.append(pop)
        _take(pop.url)

    page.on("download", lambda d: _take(d.url))
    page.on("framenavigated", lambda f: _take(f.url))
    page.on("response", _on_response)
    # page-scoped, not context-scoped: the context may be shared with other
    # workers, and context.on("page") both leaks a listener per call and would
    # hand us their tabs to close.
    page.on("popup", _on_popup)

    file_url = cookies_str = None
    try:
        resp = await page.goto(url, wait_until="domcontentloaded", timeout=30000)
        if not resp or resp.status >= 400:
            _d("goto failed", resp.status if resp else "no response")
            return None, None
        if await _dn_eval(page, DN_DEAD_JS, default=False):
            _d("dead link")
            return None, None
        if named is not None:
            named["name"] = dn_pick_name(await _dn_eval(page, DN_NAME_JS))

        # ── which step did the server actually send? ───────────────────────────
        # It used to be step 1 every time. In August 2026 datanodes served
        # step 2 straight away, and posting step 1 on top of it re-runs SecSave
        # and invalidates the token step 2 is holding; since December 2026 it is
        # step 1 again. Both shapes are handled: the page decides, not a flag
        # in here.
        shape    = "unknown"
        gate     = {"present": False, "ready": False}
        t_gate   = time.monotonic()
        # The controls only appear once Cloudflare has been answered, and on the
        # new shape that answer is the operator's to give -- so this wait has to
        # cover their reaction time, not just the site's own ~6s scan. The step-1
        # budget stays the floor for the old shape.
        deadline = t_gate + max(DN_STEP1_GATE_TIMEOUT, DN_MANUAL_CAPTCHA_TIMEOUT)
        while time.monotonic() < deadline:
            shape = await _dn_eval(page, DN_SHAPE_JS, default="unknown")
            if shape == "step2":
                break
            if shape == "step1":
                gate = await _dn_eval(page, DN_GATE_JS, False,
                                      default={"present": False, "ready": False})
                if gate["ready"]:
                    break
            elif await _dn_eval(page, DN_DEAD_JS, default=False):
                return None, None
            await asyncio.sleep(0.3)

        if shape == "step2":
            _d(f"step 2 served directly in {time.monotonic() - t_gate:.1f}s "
               f"- no step-1 POST")
            await _dn_eval(page, DN_OVERLAY_JS)
        if shape != "step2":
            if not gate["ready"]:
                # Same escape hatch the site ships for its own broken-bundle case.
                gate = await _dn_eval(page, DN_GATE_JS, True,
                                      default={"present": False, "ready": False})
                if not gate["ready"]:
                    _d("neither step-1 nor step-2 controls appeared - if a "
                       "Cloudflare challenge is still on screen, answer it")
                    return None, None
            _d(f"gate armed in {time.monotonic() - t_gate:.1f}s")

            await _dn_eval(page, DN_OVERLAY_JS)
            if not await _dn_eval(page, DN_LATCH_JS, default=False):
                return None, None
            if not await _dn_eval(page, DN_SUBMIT_JS, default=False):
                _d("step-1 form missing")
                return None, None
            _d("step 1 submitted (single POST, method_free present)")

            try:
                await page.wait_for_load_state("domcontentloaded", timeout=25000)
            except (PlaywrightError, PlaywrightTimeoutError):
                pass # Ignore page navigation/load timeout; proceed with DOM evaluation.
            if await _dn_eval(page, DN_DEAD_JS, default=False):
                return None, None

        # ── step 2: Turnstile + countdown, then the trigger chain ─────────────
        for hard_fail_retry in range(2):        # one reload if Turnstile hard-fails
            # Not a boolean. datanodes serves the trigger as a *chain*: the first
            # button ("Free Download / Standard Speed") only reveals the second
            # ("Start Download / Your file is ready"), and only the second starts
            # the transfer. A one-shot latch clicked the first, then watched the
            # second sit there for the whole 420s budget -- the page was never
            # unreadable, we simply refused to press it. Remember which labels
            # were used instead, so each new one gets a click and a repeat does not.
            clicked_labels : set[str] = set()
            solved_captcha = False
            last_sweep     = 0.0
            hard_failed    = False
            AD_SWEEP_EVERY = 1.0   # was 3.0s — ad popups on a shared window cost
                                    # real CPU/network while alive; close them sooner.
            deadline = time.monotonic() + DN_STEP2_TIMEOUT
            while time.monotonic() < deadline and not captured.is_set():
                now = time.monotonic()
                if now - last_sweep > AD_SWEEP_EVERY:
                    await _dn_eval(page, DN_OVERLAY_JS)
                    while my_popups:
                        ad = my_popups.pop()
                        try:
                            await ad.close()
                        except PlaywrightError:
                            pass # Ignore error if ad popup page is already closed or destroyed.
                    last_sweep = now

                if dl2_problems:
                    # The page's own way out of these is a reload and then an
                    # error message; the caller's retry starts a clean page sooner.
                    _d(f"download2 named no file ({dl2_problems[0]}) - giving up on this page")
                    return None, None

                st = await _dn_eval(page, DN_STEP2_JS)
                if st is None:
                    await asyncio.sleep(0.4)
                    continue
                if st["adblock"]:
                    _d("site reports adblock — unblock the ad hosts")
                    return None, None
                if st["hardFail"]:
                    _d("Turnstile returned 'Verification failed' — not a click "
                       "problem, the widget itself gave up")
                    hard_failed = True
                    break

                if st["captcha"] and not st["solved"]:
                    if solved_captcha:
                        # Widget reset or the token expired before the countdown ended.
                        solved_captcha = False
                    if not await dn_solve_turnstile(page, headless):
                        _d("TURNSTILE UNSOLVED — use real Chrome (MOON_CHROME_PATH) so "
                           "Cloudflare stops scoring the browser itself, then tick the box")
                        return None, None
                    solved_captcha = True
                    continue

                trigger = dn_pick_trigger(st.get("controls"))
                if trigger and trigger not in clicked_labels:
                    if len(clicked_labels) >= DN_STEP2_MAX_CLICKS:
                        # A page cycling labels would otherwise be clicked until the
                        # deadline. Stop and let the caller retry from a clean page.
                        _d(f"step-2 trigger chain exceeded {DN_STEP2_MAX_CLICKS} "
                           f"distinct labels, last: {trigger!r} — giving up")
                        break
                    await _dn_eval(page, DN_OVERLAY_JS)
                    if await _dn_eval(page, DN_CLICK_JS, trigger, default=False):
                        _d("clicked step-2 trigger:", trigger)
                        clicked_labels.add(trigger)
                await asyncio.sleep(0.4)

            if not hard_failed:
                break
            if hard_fail_retry == 0:
                # One reload: a fresh Turnstile widget instance sometimes clears a
                # transient hard-fail without needing a whole new context/cookie
                # jar. Second failure gives up and lets the caller's own
                # retry-with-backoff take over instead.
                _d("reloading the page once after a Turnstile hard-fail")
                try:
                    await page.reload(wait_until="domcontentloaded", timeout=20000)
                    await asyncio.sleep(1.0)
                except (PlaywrightError, PlaywrightTimeoutError):
                    # Return None on failure to reload page after Turnstile hard-fail.
                    return None, None
            else:
                return None, None

        if not captured.is_set():
            try:
                await asyncio.wait_for(captured.wait(), 12.0)
            except asyncio.TimeoutError:
                pass

        if holder:
            file_url    = holder[0]
            if named is not None and not named.get("name"):
                # A challenge page in front of step 1 has no name on it; step 2 does.
                named["name"] = dn_pick_name(await _dn_eval(page, DN_NAME_JS))
            cookies_str = "; ".join(f"{c['name']}={c['value']}"
                                    for c in await context.cookies())
    except PageGone:
        raise                       # the caller's retry gets a fresh Chrome
    except Exception as e:
        # Catch and log unexpected extraction errors during datanodes flow.
        _d("datanodes:", type(e).__name__, str(e)[:120])
    finally:
        for ad in my_popups:
            try:
                await ad.close()
            except PlaywrightError:
                pass # Ignore error if ad popup page was already closed or detached.
        try:
            await page.close()
        except PlaywrightError:
            pass # Ignore error if datanodes page was already closed.

    return file_url, cookies_str


async def extract_datanodes(browser, url: str,
                            headless: bool | None = None) -> tuple[str | None, str | None, str | None]:
    """Resolve a datanodes.to link; return (file_url, cookie_header, file_name).

    file_name is what the page calls the file, else the last segment of a file
    URL that ends in a file name, else None. A share link can be the bare code,
    so both front-ends name such a file from it.

    Takes the API fast path when MOON_DN_API_KEY is set (no browser, no captcha).
    Otherwise re-validates the shared Chrome (respawning it if it died — see
    ensure_live_browser), checks out one window from the small persistent lane
    pool (see acquire_lane), and runs the browser flow on it.

    Call this with the `browser` handle from open_browser() directly — do not
    pre-build a context yourself; lane lifetime and the crash-respawn path both
    depend on owning that step.
    """
    api_link = await extract_datanodes_api(url)
    if api_link:
        return api_link, None, dn_name_from_url(api_link)

    if headless is None:
        headless = DN_HEADLESS
    browser = await ensure_live_browser(browser)

    named: dict = {}
    async with acquire_lane(browser) as context:
        file_url, cookies = await _extract_datanodes_on_context(context, url, headless, named)
    if not file_url:
        return None, None, None
    return file_url, cookies, named.get("name") or dn_name_from_url(file_url)


# ══ real-Chrome / CDP browser ═════════════════════════════════════════════════
# Playwright's bundled Chromium gets caught by Turnstile: the launcher adds
# automation switches, the binary is not a Google-branded build, and the profile
# is empty. The result is "Verification failed / Error 600010" in the widget.
#
# Attaching over CDP to a Chrome WE spawned ourselves avoids all three: no
# --enable-automation, a real branded build, and a persistent profile that keeps
# the cf_clearance cookie between links so later files are challenged less.

import json
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
import weakref

CDP_PORT      = _num(os.environ.get("MOON_CDP_PORT"), "9222", lo=1, hi=65535)
CHROME_PATH   = os.environ.get("MOON_CHROME_PATH", "").strip()
USE_REAL_CHROME = os.environ.get("MOON_REAL_CHROME", "1") != "0"

# Bounded CONCURRENCY on the one shared, persistent browser context/profile —
# not separate windows. Two things were tried and measured against each other:
#
# v14.6 gave every lane its OWN browser.new_context() (a fresh, CDP-created,
# incognito-style identity — separate cookies from the persistent profile).
# Real-world result: WORSE. Multiple distinct browsing identities hitting
# Cloudflare from the same IP in quick succession reads as bot-farm behaviour,
# and Turnstile started returning a hard "Verification failed" (the exact
# widget-level error the very first Playwright-Chromium attempt produced) on
# top of being slower overall.
#
# v14.4/14.5's single shared context (all pages = tabs on ONE persistent
# profile, ONE cookie jar, ONE fingerprint) is what actually passed Cloudflare
# reliably. Its only real problems were (a) no bound on how many heavy tabs
# (full Turnstile iframe + ads) could be open at once, which is what crashed
# the browser after ~80 sequential extractions, and (b) no recovery if it did.
#
# So: back to ONE context, but with DN_LANES now meaning "how many pages may be
# open on it at once" — a plain concurrency cap, not a pool of distinct
# identities. Combined with the crash-respawn in ensure_live_browser(), this
# keeps the Cloudflare-friendly single-identity behaviour while still bounding
# memory/CPU regardless of the "Browsers" GUI setting.
DN_LANES = _num(os.environ.get("MOON_DN_LANES"), "3", lo=1, hi=8)

_CHROME_PROC   : subprocess.Popen | None = None
_CDP_BROWSER   = None
# Every Chrome open_browser() attached to over CDP: the live one and any a respawn
# replaced. BrowserGate hands out the handle it got first for the whole run, so
# ensure_live_browser() has to know an old one for the shared Chrome too.
_ATTACHED      : weakref.WeakSet = weakref.WeakSet()
_BROWSER_LOCK  = asyncio.Lock()
_PW_INSTANCE            = None    # stashed so a mid-run respawn needs no caller change
_LAST_LAUNCH_ARGS: list = []
_lanes: list            = []      # BrowserContext per lane; lane 0 is the persistent profile
_lane_queue             = None    # asyncio.Queue[int] of free lane indices
_lanes_lock             = asyncio.Lock()


def default_profile_dir() -> str:
    """A dedicated profile — never the user's live Chrome profile.

    *Chrome refuses --remote-debugging-port on a --user-data-dir that another
    Chrome process already has open, so pointing this at the daily-driver profile
    silently produces a browser you cannot attach to.*
    """
    env = os.environ.get("MOON_CHROME_PROFILE", "").strip()
    if env:
        return env
    base = (os.environ.get("LOCALAPPDATA")
            or os.path.expanduser("~/.cache"))
    return os.path.join(base, "MoonDownloader", "chrome-profile")


def find_chrome() -> str | None:
    """Locate a real Chrome/Edge build. Returns None when only Chromium exists."""
    if CHROME_PATH and os.path.exists(CHROME_PATH):
        return CHROME_PATH

    candidates: list[str] = []
    if sys.platform == "win32":
        for var in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
            root = os.environ.get(var)
            if not root:
                continue
            candidates += [
                os.path.join(root, "Google", "Chrome", "Application", "chrome.exe"),
                os.path.join(root, "Microsoft", "Edge", "Application", "msedge.exe"),
            ]
    elif sys.platform == "darwin":
        candidates += [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        ]
    else:
        candidates += ["/usr/bin/google-chrome", "/usr/bin/google-chrome-stable",
                       "/usr/bin/microsoft-edge", "/opt/google/chrome/chrome"]

    for c in candidates:
        if os.path.exists(c):
            return c
    for name in ("google-chrome", "google-chrome-stable", "chrome", "msedge"):
        found = shutil.which(name)
        if found:
            return found
    return None


def _cdp_alive(port: int) -> str | None:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=1.5) as r:
            return json.load(r).get("webSocketDebuggerUrl")
    except (urllib.error.URLError, OSError, json.JSONDecodeError, KeyError):
        # Handle connection failures or invalid JSON when Chrome CDP port is inactive.
        return None


def _no_translate_offers(profile: str) -> None:
    """Switch translation offers off in the dedicated profile, for a hidden window.

    The "Translate this page?" bubble is a window of its own, and Chrome places it
    on the monitor nearest an off-screen window: an English page in an Italian
    Chrome put it there within ten seconds. Neither --disable-features=Translate
    nor --disable-translate stops it in Chrome 159; the profile preference does.
    It is a preference, so it stays off for later runs with the window shown.
    A Preferences file that will not parse is left for Chrome to deal with.
    """
    path = os.path.join(profile, "Default", "Preferences")
    try:
        with open(path, encoding="utf-8") as f:
            prefs = json.load(f)
    except FileNotFoundError:
        prefs = {}
    except (OSError, ValueError):
        return
    translate = prefs.get("translate", {}) if isinstance(prefs, dict) else None
    if not isinstance(translate, dict) or translate.get("enabled") is False:
        return
    prefs["translate"] = {**translate, "enabled": False}
    tmp = path + ".moon-tmp"
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(prefs, f)
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass  # nothing was written, or it is already gone


async def _spawn_chrome(exe: str, port: int, profile: str, headless: bool) -> bool:
    """Start Chrome with a debugging port and nothing that smells of automation."""
    global _CHROME_PROC
    os.makedirs(profile, exist_ok=True)
    args = [
        exe,
        f"--remote-debugging-port={port}",
        f"--user-data-dir={profile}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-features=Translate,OptimizationHints",
        "--disable-dev-shm-usage",   # small containers OOM on /dev/shm well before RAM
        "--window-size=1440,960",
        "about:blank",
    ]
    if headless:
        args.insert(1, "--headless=new")
    elif not SHOW_CHROME:
        args[1:1] = HIDDEN_WINDOW_ARGS
        _no_translate_offers(profile)
    if sys.platform not in ("win32", "darwin"):
        args.insert(1, "--no-sandbox")

    creationflags = 0x08000000 if sys.platform == "win32" else 0   # CREATE_NO_WINDOW
    _CHROME_PROC = subprocess.Popen(args, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL,
                                    creationflags=creationflags)
    for _ in range(60):
        await asyncio.sleep(0.5)
        if _cdp_alive(port):
            return True
        if _CHROME_PROC.poll() is not None:
            return False
    return False


async def open_browser(pw, launch_args: list[str], headless: bool | None = None):
    """Return a browser for the extraction workers, preferring real Chrome over CDP.

    Every worker shares the one Chrome instance — one profile means one
    cf_clearance cookie, and Cloudflare stops re-challenging after the first
    solve instead of treating each worker as a brand-new visitor.

    Stashes `pw`/`launch_args` so a mid-run crash can be repaired from inside
    ensure_live_browser() without the caller doing anything differently — a
    worker in moon_engine.py/moon_cli.py fetches its `browser` handle once at startup
    and holds it for the whole run, so recovery has to happen underneath that
    stale reference, not by asking the caller to fetch a new one.
    """
    global _CDP_BROWSER, _PW_INSTANCE, _LAST_LAUNCH_ARGS
    _PW_INSTANCE      = pw
    _LAST_LAUNCH_ARGS = list(launch_args)
    kw = dn_launch_kwargs(launch_args, headless)

    if not USE_REAL_CHROME:
        return await pw.chromium.launch(**kw), False

    async with _BROWSER_LOCK:
        if _CDP_BROWSER is not None:
            if _CDP_BROWSER.is_connected():
                return _CDP_BROWSER, True
            _d("shared Chrome disconnected — respawning "
               "(this is what used to fail every extraction for the rest of the run)")
            await _reset_shared_locked()

        exe = find_chrome()
        if not exe:
            print("MoonDownloader: no real Chrome found, falling back to Playwright's "
                  "Chromium (Turnstile will most likely fail). Set MOON_CHROME_PATH.",
                  file=sys.stderr)
            return await pw.chromium.launch(**kw), False

        port, profile = CDP_PORT, default_profile_dir()
        if not _cdp_alive(port):
            ok = await _spawn_chrome(exe, port, profile, kw["headless"])
            if not ok:
                # Started but never answering: nothing closes it once the fallback
                # is handed out, since teardown closes only what it was given.
                _end_spawned_chrome()
                print(f"MoonDownloader: could not start {exe} on port {port}; "
                      "falling back to Playwright's Chromium.", file=sys.stderr)
                return await pw.chromium.launch(**kw), False

        from playwright.async_api import Error as PlaywrightError
        try:
            _CDP_BROWSER = await pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
        except PlaywrightError as e:
            _end_spawned_chrome()
            print(f"MoonDownloader: CDP attach failed ({str(e)[:70]}); "
                  "falling back to Playwright's Chromium.", file=sys.stderr)
            return await pw.chromium.launch(**kw), False

        _ATTACHED.add(_CDP_BROWSER)
        _d(f"attached to real Chrome: {exe} (port {port}, profile {profile})")
        return _CDP_BROWSER, True


async def _reset_shared_locked() -> None:
    """Tear down the dead shared browser + its lanes. Caller already holds _BROWSER_LOCK."""
    global _CDP_BROWSER
    await _drop_lanes()
    _CDP_BROWSER = None
    await shutdown_chrome()


async def ensure_live_browser(browser):
    """Re-validate the shared Chrome before use, respawning it if it died.

    A worker captures its `browser` handle once at `_launch(wid)` time and reuses
    it for every URL it processes for the rest of the run. On an 85-file live run
    the shared Chrome process died after ~80 sequential extractions — every
    worker still holding that stale handle would otherwise fail
    `browser.new_context()` with "Target page, context or browser has been
    closed" for every remaining file, forever. Calling this at the top of every
    extract_datanodes() re-derives a live handle transparently; callers never see
    the respawn.

    That handle can be one a respawn already replaced: BrowserGate keeps the one
    it got first. An extractor holding it while another respawns Chrome waits for
    that respawn on _BROWSER_LOCK and gets the new Chrome, and a Chrome that dies
    again later is respawned again. Checking for the live handle only, as before,
    handed the dead one back and failed the retry, and respawned Chrome once a run.
    """
    if not USE_REAL_CHROME or not (is_shared_browser(browser) or browser in _ATTACHED):
        return browser
    if browser.is_connected():
        return browser
    if _PW_INSTANCE is None:
        return browser
    fresh, _ = await open_browser(_PW_INSTANCE, _LAST_LAUNCH_ARGS or ["--no-sandbox"])
    return fresh


def is_shared_browser(browser) -> bool:
    """True when this handle is the one CDP-attached Chrome shared by all workers."""
    return _CDP_BROWSER is not None and browser is _CDP_BROWSER


async def close_browser(browser, shared: bool | None = None) -> None:
    """Close a per-worker browser; leave the shared CDP Chrome alone."""
    if shared is None:
        shared = is_shared_browser(browser)
    if shared:
        return
    try:
        await browser.close()
    except Exception:
        pass  # best-effort close; browser may already be gone


async def shutdown_chrome() -> None:
    """Detach from and terminate the spawned Chrome. Call once, at the very end."""
    global _CDP_BROWSER
    await _drop_lanes()
    if _CDP_BROWSER is not None:
        try:
            await _CDP_BROWSER.close()
        except Exception:
            pass  # best-effort close during shutdown
        _CDP_BROWSER = None
    _end_spawned_chrome()


def _end_spawned_chrome() -> None:
    """Terminate the Chrome _spawn_chrome() started, if one is still on record."""
    global _CHROME_PROC
    if _CHROME_PROC is None:
        return
    try:
        _CHROME_PROC.terminate()
        _CHROME_PROC.wait(timeout=8)
    except (subprocess.TimeoutExpired, OSError):
        try:
            _CHROME_PROC.kill()
        except Exception:
            pass  # last-resort kill; nothing further we can do if this fails
    _CHROME_PROC = None


# ── deferred launch ───────────────────────────────────────────────────────────
async def _start_playwright():
    """Boot the Playwright driver.

    Its own function so a batch that never touches datanodes never imports
    playwright at all, and so the regression test can count driver boots.
    """
    from playwright.async_api import async_playwright
    return await async_playwright().start()


class BrowserGate:
    """The one browser every extraction worker shares, opened on first demand.

    fuckingfast.co is resolved over plain HTTPS with a Chrome TLS fingerprint
    (~0.25 s per link): no browser, no profile, not even the Playwright driver's
    node process. The front-ends used to call open_browser() once per worker at
    the top of _run(), before reading a single URL, so a batch of nothing but
    fuckingfast links still paid ~1.5 s of driver boot and put a Chrome window on
    screen - visible, because Turnstile hands no token to a headless build, so
    datanodes needs headless=False (it is parked off-screen now, see SHOW_CHROME).

    get() is the only thing that launches, and only the datanodes branch calls
    it: no datanodes link, no browser. Concurrent first calls collapse onto one
    instance behind the lock, which is what the shared cf_clearance profile needs
    anyway.

    *`Playwright.stop()` must run on the loop that called `start()` - keep a gate
    inside a single asyncio.run()/engine run, never hand one across two.*
    """

    __slots__ = ("_args", "_headless", "_on_open", "_lock", "_pw", "_browser", "_shared",
                 "_closed")

    def __init__(self, launch_args: list[str], *, headless: bool | None = None,
                 on_open=None) -> None:
        self._args     = list(launch_args)
        self._headless = headless
        self._on_open  = on_open      # fired once, immediately before the launch
        self._lock     = asyncio.Lock()
        self._pw       = None
        self._browser  = None
        self._shared   = False
        self._closed   = False

    @property
    def opened(self) -> bool:
        return self._browser is not None

    async def get(self):
        """The shared browser, launching Playwright + Chrome on the first call."""
        if self._closed:
            raise RuntimeError("browser gate is closed")
        if self._browser is not None:
            return self._browser
        async with self._lock:
            if self._closed:
                raise RuntimeError("browser gate is closed")
            if self._browser is None:
                if self._on_open is not None:
                    self._on_open()
                # On the gate before Chrome is up: a Stop that cancels the launch
                # still leaves aclose() the driver to stop and the Chrome to close.
                pw = self._pw   = await _start_playwright()
                browser, shared = await open_browser(pw, self._args, self._headless)
                self._browser   = browser
                self._shared    = shared
            return self._browser

    async def aclose(self) -> None:
        """Tear down browser then driver, in that order. No-op if nothing opened."""
        global _PW_INSTANCE
        async with self._lock:
            browser, pw, shared = self._browser, self._pw, self._shared
            self._closed  = True
            self._browser = None
            self._pw      = None
            if browser is not None and not shared:
                await close_browser(browser, False)
            elif pw is not None:
                # Also after a launch Stop cut short: open_browser() may have
                # spawned the Chrome it never got to hand back.
                await shutdown_chrome()      # lanes, CDP handle, the process
            if pw is not None:
                if _PW_INSTANCE is pw:
                    _PW_INSTANCE = None     # a stopped driver respawns no Chrome
                try:
                    await pw.stop()
                except Exception:
                    pass  # best-effort driver stop during teardown


# ── persistent shared context, bounded concurrency ─────────────────────────────
# ONE context for everything (see the note above DN_LANES for why). _lanes holds
# exactly that one context; _lane_queue is a pool of DN_LANES concurrency permits
# that all point at it, so up to DN_LANES pages can be open on it at once and the
# rest simply queue — no separate identities, no separate windows.

async def _shared_context(browser):
    if browser.contexts:
        return browser.contexts[0]          # the persistent, on-disk profile
    uas = globals().get("USER_AGENTS")       # set by the host module
    ctx = await browser.new_context(
        user_agent=uas[0] if uas else None,
        viewport={"width": 1360, "height": 900}, locale="en-US",
        extra_http_headers={"Accept-Language": "en-US,en;q=0.9"})
    await prepare_datanodes_context(ctx)
    return ctx


async def _ensure_lanes(browser) -> None:
    global _lane_queue
    async with _lanes_lock:
        if _lane_queue is not None:
            return
        _lanes.append(await _shared_context(browser))
        n = DN_LANES if is_shared_browser(browser) else 1
        _lane_queue = asyncio.Queue()
        for _ in range(n):
            _lane_queue.put_nowait(0)
        _d(f"datanodes: 1 shared window, up to {n} concurrent page(s)")


async def _drop_lanes() -> None:
    global _lanes, _lane_queue
    for ctx in _lanes:
        try:
            await ctx.close()
        except Exception:
            pass  # best-effort close; context may already be gone
    _lanes = []
    _lane_queue = None


@asynccontextmanager
async def acquire_lane(browser):
    """Check out one concurrency permit against the single shared context.

    Blocks (awaits, does not spin) once DN_LANES pages are already open — the
    caller is one of up to `Browsers` concurrent workers, and there are only
    DN_LANES permits, so excess workers queue here instead of piling more tabs
    onto the window than it can take. All permits share the SAME context/cookie
    jar on purpose: splitting into separate contexts is what caused Cloudflare
    to start hard-failing verification (see the note above DN_LANES).
    """
    await _ensure_lanes(browser)
    if not _lanes:
        # Total fallback (no context at all could be created): one-shot context,
        # not pooled — better than failing outright.
        ctx = await browser.new_context(
            viewport={"width": 1360, "height": 900}, locale="en-US",
            extra_http_headers={"Accept-Language": "en-US,en;q=0.9"})
        await prepare_datanodes_context(ctx)
        try:
            yield ctx
        finally:
            try:
                await ctx.close()
            except Exception:
                pass  # best-effort close of one-shot fallback context
        return

    # The permit goes back to the pool it came from. shutdown_chrome() swaps the
    # module's pool for None while pages are still open, and an extractor parked
    # on the old pool wakes only for a permit returned to that pool.
    pool = _lane_queue
    await pool.get()
    try:
        yield _lanes[0]
    finally:
        pool.put_nowait(0)


def configure(*, lanes: int | None = None, chrome_path: str | None = None,
              api_key: str | None = None, captcha_wait: int | None = None,
              headless: bool | None = None, show_chrome: bool | None = None) -> dict:
    """Apply UI-supplied settings at runtime, overriding the env-var defaults.

    Every knob here was previously read ONCE at import time, which meant the only
    way to change it was `setx` + restarting the process. The GUI calls this right
    before a run starts so what is on screen is what actually runs.

    Lane count takes effect on the next pool creation, and show_chrome on the
    next Chrome launch. That is not a caveat in practice: every run ends in
    shutdown_chrome(), which drops the pool and ends the process, so the value on
    screen is live for the run you just pressed START on.

    Returns the effective settings, for logging.
    """
    global DN_LANES, CHROME_PATH, DN_API_KEY, DN_MANUAL_CAPTCHA_TIMEOUT, DN_HEADLESS
    global SHOW_CHROME

    if lanes is not None:
        DN_LANES = _num(lanes, str(DN_LANES), lo=1, hi=8)
    if chrome_path is not None:
        CHROME_PATH = chrome_path.strip()
    if api_key is not None:
        DN_API_KEY = api_key.strip()
    if captcha_wait is not None:
        DN_MANUAL_CAPTCHA_TIMEOUT = _num(captcha_wait, str(DN_MANUAL_CAPTCHA_TIMEOUT),
                                         cast=float, lo=0)
    if headless is not None:
        DN_HEADLESS = bool(headless)
    if show_chrome is not None:
        SHOW_CHROME = bool(show_chrome)

    return {
        "lanes": DN_LANES,
        "chrome": CHROME_PATH or (find_chrome() or "not found"),
        "api_key": bool(DN_API_KEY),
        "captcha_wait": int(DN_MANUAL_CAPTCHA_TIMEOUT),
        "headless": DN_HEADLESS,
        "show_chrome": SHOW_CHROME,
        "curl_cffi": HAVE_CURL_CFFI,
    }


# ══ download-side referer ═════════════════════════════════════════════════════

def referer_for(proxy_url: str) -> str:
    """Referer the CDN expects for a given extracted URL.

    *dl.fuckingfast.co is a distinct host from the landing page, and it wants the
    landing origin — the old `"fuckingfast" in proxy_url` substring test happens to
    still work, but keying on the parsed host is what actually holds.*
    """
    host = urlparse(proxy_url).netloc.lower()
    if "fuckingfast" in host:
        return "https://fuckingfast.co/"
    return "https://datanodes.to/"
