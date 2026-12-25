"""Capture stage: drive Chromium, wait for content, run the in-page walker.

Output is a *capture bundle* (dict, JSON-serializable): document meta plus a
flat list of leaf blocks with landmark/kind/inline-markdown/links/geometry.
page.content() is never taken — the serialized-HTML re-parsing path is the
architecture this rebuild retires.

Ported intact from legacy mdbrowse.py (they were the good parts): the
content-stability settle heuristic, the stealth shim, tracker blocking,
warm-session reuse, and the www. retry.
"""

import datetime
import os
import re
import sys
import time
from importlib import resources
from urllib.parse import urlparse, urlunparse

from . import EXTRACTOR_VERSION
from . import cookies as safari_cookies

IPHONE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4 Mobile/15E148 Safari/604.1"
)
# Desktop Safari on Mac — matches the Safari cookie jar we seed, so the
# projected identity stays consistent (see Engine desktop mode).
DESKTOP_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4 Safari/605.1.15"
)
_PRIVACY_HEADERS = {"DNT": "1", "Sec-GPC": "1"}

# Self-heal: a `playwright` upgrade (uv sync, brew, pip) changes the browser
# revision it expects; the old Chromium stays on disk, the new one is absent,
# and every launch dies with "Executable doesn't exist at .../chromium-NNNN/...".
# Sensor: that exact launch failure. Bounded action: reinstall Chromium for THIS
# interpreter, once per process, under a cross-process lock, then retry the
# launch. Telemetry goes to stderr and to heal.jsonl in the mdbrowse data dir.
_MISSING_BROWSER_MARKER = "Executable doesn't exist"


def browser_missing(exc: BaseException) -> bool:
    """True when a Playwright launch failed because its browser build is absent."""
    return _MISSING_BROWSER_MARKER in str(exc)


# Self-heal #2: a warm engine outlives its browser. The capture watchdog
# kills EVERY chromium descended from this process (sibling engines for the
# other identities included), and browsers also die on their own (crash, OOM,
# sleep). The engine still holds the dead context, so every later fetch on
# that identity fails instantly with "Target page, context or browser has
# been closed" until the process restarts. Sensor: that error (or a browser
# that reports disconnected). Bounded action: relaunch once, retry new_page.
_CLOSED_MARKER = "has been closed"


def browser_closed(exc: BaseException) -> bool:
    """True when Playwright refused because the browser/context is gone."""
    return (type(exc).__name__ == "TargetClosedError"
            or _CLOSED_MARKER in str(exc))


def heal_browsers(reason: str = "", timeout: float = 900.0) -> bool:
    """Reinstall Playwright's Chromium for the running interpreter.

    Returns True when the install exited 0. Serialised across processes with
    a file lock so a CLI fetch and the MCP daemon can't run two installs.
    """
    import json
    import subprocess
    from .paths import data_path

    lock_path = data_path("heal.lock")
    log_path = data_path("heal.jsonl")
    os.makedirs(os.path.dirname(lock_path), exist_ok=True)
    from . import browsers
    where = browsers.configure()     # install into the dir mdb launches from
    # --no-shell: mdb runs full Chromium with --headless=new, never the
    # separate headless-shell build (~190 MB saved).
    cmd = [sys.executable, "-m", "playwright", "install", "--no-shell", "chromium"]
    print(f"mdb: installing Chromium into {where['path']} ({where['source']}); "
          f"why: {reason or 'launch failed'}", file=sys.stderr)
    t0 = time.time()
    with open(lock_path, "w") as lk:
        try:
            import fcntl
            fcntl.flock(lk, fcntl.LOCK_EX)
        except ImportError:          # Windows: best effort, no lock
            pass
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
            ok, rc, tail = r.returncode == 0, r.returncode, (r.stderr or r.stdout or "")[-2000:]
        except Exception as e:       # timeout, missing module, etc.
            ok, rc, tail = False, -1, f"{type(e).__name__}: {e}"
    dt = time.time() - t0
    rec = {"ts": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
           "event": "heal.browsers", "ok": ok, "rc": rc, "seconds": round(dt, 1),
           "python": sys.executable, "browsers_path": where["path"],
           "browsers_source": where["source"], "reason": reason[:300]}
    try:
        with open(log_path, "a") as f:
            f.write(json.dumps(rec) + "\n")
    except OSError:
        pass
    print(f"mdb: heal {'ok' if ok else 'FAILED'} in {dt:.0f}s", file=sys.stderr)
    if not ok and tail:
        print(tail, file=sys.stderr)
    return ok

# A valid 1x1 transparent GIF keeps image loads successful without fetching
# their payloads. Aborting them is observably different from a browser:
# site onerror handlers (CNN's imageLoadError, for example) rewrite authored
# URLs to generic fallbacks before the walker sees the DOM.
_IMAGE_STUB_GIF = (
    b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff"
    b"!\xf9\x04\x01\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01\x00"
    b"\x00\x02\x02D\x01\x00;"
)
_FALLBACK_IMAGE_TOKENS = (
    "fallback-image", "image-fallback", "/fallback.", "/placeholder.",
    "/placeholder-", "/default-image.",
)


def _fallback_image_urls(doc: dict) -> int:
    """Count distinct captured URLs that advertise placeholder semantics.

    This is telemetry, not a rejection rule: a non-zero result tells the
    operator where to inspect without claiming the fallback was accidental.
    """
    urls = set()
    for block in doc.get("blocks") or []:
        candidates = list(block.get("images") or [])
        if block.get("kind") == "img" and block.get("src"):
            candidates.append(block["src"])
        for url in candidates:
            low = str(url).lower()
            if any(token in low for token in _FALLBACK_IMAGE_TOKENS):
                urls.add(str(url))
    return len(urls)


# Keep the projected identity internally consistent: hide the automation flag,
# report Safari's vendor, iPhone-like touch points. Each guard defensive.
_STEALTH_INIT_JS = """
try { Object.defineProperty(navigator, 'webdriver', {get: () => false}); } catch (e) {}
try { Object.defineProperty(navigator, 'vendor', {get: () => 'Apple Computer, Inc.'}); } catch (e) {}
try { Object.defineProperty(navigator, 'maxTouchPoints', {get: () => 5}); } catch (e) {}
// Realistic hardware — headless leaves deviceMemory undefined and ships one language;
// real browsers report both. Cheap, high-signal consistency with the Mac-Safari costume.
try { Object.defineProperty(navigator, 'deviceMemory', {get: () => 8}); } catch (e) {}
try { Object.defineProperty(navigator, 'languages', {get: () => ['en-US', 'en']}); } catch (e) {}
// WebGL vendor/renderer: headless reports 'SwiftShader' (software rendering) — the single
// loudest bot tell. Report a Mac GPU consistent with the Safari UA instead.
(function () {
  const spoof = { 37445: 'Apple Inc.', 37446: 'Apple GPU' };   // UNMASKED_VENDOR / UNMASKED_RENDERER
  for (const P of [window.WebGLRenderingContext && WebGLRenderingContext.prototype,
                   window.WebGL2RenderingContext && WebGL2RenderingContext.prototype]) {
    if (!P) continue;
    const orig = P.getParameter;
    P.getParameter = function (p) { return (p in spoof) ? spoof[p] : orig.call(this, p); };
  }
})();
// Permissions API self-consistency: headless answers 'denied' for notifications while
// Notification.permission is 'default' — detectors flag exactly that mismatch.
(function () {
  try {
    const q = navigator.permissions && navigator.permissions.query;
    if (q) navigator.permissions.query = (p) => (p && p.name === 'notifications')
      ? Promise.resolve({ state: Notification.permission, onchange: null })
      : q.call(navigator.permissions, p);
  } catch (e) {}
})();
"""

# Coherent CHROME identity for the headless path. The engine IS Chromium, so claiming Chrome
# (not Safari) removes the whole class of Safari-UA-on-Blink contradictions detectors look for.
# Platform-matched so UA / navigator.platform / GPU all agree. Chrome freezes the minor version
# to 0.0.0. Paired with --headless=new (real plugins/window.chrome/pdfViewer — the full Chrome
# surface old headless lacks) and a real-GPU WebGL spoof (headless renders with SwiftShader here).
_CHROME_VER = "149.0.0.0"
if sys.platform == "darwin":
    _CHROME_PLATFORM_TOK = "Macintosh; Intel Mac OS X 10_15_7"
    _WEBGL_VENDOR = "Google Inc. (Apple)"
    _WEBGL_RENDERER = "ANGLE (Apple, ANGLE Metal Renderer: Apple M2, Unspecified Version)"
else:
    _CHROME_PLATFORM_TOK = "X11; Linux x86_64"
    _WEBGL_VENDOR = "Google Inc. (Intel)"
    _WEBGL_RENDERER = ("ANGLE (Intel, Mesa Intel(R) UHD Graphics (CML GT2), "
                       "OpenGL 4.6 (Core Profile) Mesa 23.2.1)")
_CHROME_UA = (f"Mozilla/5.0 ({_CHROME_PLATFORM_TOK}) AppleWebKit/537.36 "
              f"(KHTML, like Gecko) Chrome/{_CHROME_VER} Safari/537.36")

# Chrome-coherent stealth: no Apple vendor / touch points (those were the Safari costume);
# new-headless already supplies real plugins + window.chrome. We only mask the residual
# headless tells: webdriver, absent deviceMemory, single language, SwiftShader GPU, and the
# notifications permission mismatch.
_STEALTH_DESKTOP = ("""
try { Object.defineProperty(navigator, 'webdriver', {get: () => false}); } catch (e) {}
try { Object.defineProperty(navigator, 'deviceMemory', {get: () => 8}); } catch (e) {}
try { Object.defineProperty(navigator, 'languages', {get: () => ['en-US', 'en']}); } catch (e) {}
(function () {
  const spoof = { 37445: '__VENDOR__', 37446: '__RENDERER__' };
  for (const P of [window.WebGLRenderingContext && WebGLRenderingContext.prototype,
                   window.WebGL2RenderingContext && WebGL2RenderingContext.prototype]) {
    if (!P) continue;
    const o = P.getParameter;
    P.getParameter = function (p) { return (p in spoof) ? spoof[p] : o.call(this, p); };
  }
})();
(function () {
  try {
    const q = navigator.permissions && navigator.permissions.query;
    if (q) navigator.permissions.query = (p) => (p && p.name === 'notifications')
      ? Promise.resolve({ state: Notification.permission, onchange: null })
      : q.call(navigator.permissions, p);
  } catch (e) {}
})();
""".replace("__VENDOR__", _WEBGL_VENDOR).replace("__RENDERER__", _WEBGL_RENDERER))


# Page-level quiet mode. Chromium's autoplay policy and request blocking stop the
# expensive path, but this catches script-driven media elements and embedded data/blob
# media before they can surprise a headed browser window with sound.
_NO_AUTOPLAY_JS = r"""
(() => {
  const quiet = (el) => {
    if (!el || !("pause" in el)) return;
    try { el.muted = true; } catch (e) {}
    try { el.autoplay = false; } catch (e) {}
    try { el.removeAttribute("autoplay"); } catch (e) {}
    try { el.preload = "none"; } catch (e) {}
    try { el.pause(); } catch (e) {}
  };
  const scan = (root) => {
    try {
      if (!root) return;
      if (root.matches && root.matches("video,audio")) quiet(root);
      if (root.querySelectorAll) root.querySelectorAll("video,audio").forEach(quiet);
    } catch (e) {}
  };
  document.addEventListener("play", (ev) => quiet(ev.target), true);
  const startObserver = () => {
    try {
      new MutationObserver((muts) => {
        for (const m of muts) {
          if (m.type === "attributes") quiet(m.target);
          for (const n of m.addedNodes || []) scan(n);
        }
      }).observe(document.documentElement || document, {
        childList: true,
        subtree: true,
        attributes: true,
        attributeFilter: ["autoplay"],
      });
    } catch (e) {}
  };
  startObserver();
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => scan(document), {once: true});
  }
  scan(document);
})();
"""


# Extract the fillable forms on a page (list_forms / page_forms). Reports each <form>'s
# method/action/fields, plus loose search boxes not wrapped in a <form> (JS search).
_FORMS_JS = r"""
() => {
  const labelFor = (el) => {
    if (el.id) { try { const l = document.querySelector('label[for="' + CSS.escape(el.id) + '"]'); if (l) return l.innerText.trim(); } catch (e) {} }
    const lc = el.closest('label'); if (lc) return lc.innerText.trim();
    return el.getAttribute('aria-label') || '';
  };
  const fieldsOf = (root) => Array.from(root.querySelectorAll('input,select,textarea'))
    .filter(el => !['submit','button','image','reset','hidden'].includes((el.type||'').toLowerCase()))
    .map(el => ({
      name: el.name || el.id || '',
      type: (el.type || el.tagName).toLowerCase(),
      placeholder: el.placeholder || '',
      label: (labelFor(el) || '').slice(0, 80),
      required: !!el.required,
      options: el.tagName === 'SELECT' ? Array.from(el.options).map(o => o.value).filter(Boolean).slice(0, 30) : undefined,
    }))
    .filter(x => x.name || x.placeholder || x.label);
  const forms = Array.from(document.querySelectorAll('form')).map((f, i) => {
    const sb = f.querySelector('[type=submit], button:not([type=button]):not([type=reset])');
    return {
      index: i,
      action: f.action || location.href,
      method: (f.getAttribute('method') || 'get').toUpperCase(),
      name: f.getAttribute('name') || f.id || '',
      submit_label: sb ? (sb.innerText || sb.value || 'Submit').trim().slice(0, 40) : '',
      fields: fieldsOf(f),
    };
  }).filter(f => f.fields.length);
  const loose = Array.from(document.querySelectorAll(
      'input[type=search],input[name=q],input[name=query],input[name=s],input[role=searchbox]'))
    .filter(el => !el.closest('form'))
    .map(el => ({
      index: -1, action: location.href, method: 'JS', name: '(loose search box)', submit_label: 'Enter',
      fields: [{ name: el.name || el.id || '', type: 'search', placeholder: el.placeholder || '',
                 label: (el.getAttribute('aria-label') || '').slice(0, 80), required: false }],
    }));
  return forms.concat(loose);
}
"""

TRACKER_HOSTS = (
    "google-analytics.com", "googletagmanager.com", "doubleclick.net",
    "googlesyndication.com", "google-adservices", "adservice.google",
    "facebook.com/tr", "connect.facebook.net", "facebook.net",
    "analytics.tiktok", "ads-twitter", "static.ads-twitter",
    "scorecardresearch.com", "quantserve.com", "criteo",
    "amazon-adsystem.com", "adsystem", "adnxs.com", "rubiconproject",
    "pubmatic.com", "openx.net", "taboola.com", "outbrain.com",
    "hotjar.com", "mixpanel.com", "segment.com", "segment.io",
    "amplitude.com", "fullstory.com", "mouseflow.com", "clarity.ms",
    "newrelic.com", "nr-data.net", "sentry.io", "bugsnag",
    "branch.io", "appsflyer", "adjust.com", "bing.com/bat",
    "snowplow", "matomo", "piwik", "chartbeat", "parsely",
    "moatads", "adsrvr.org", "cookielaw.org", "onetrust",
)


def _walker_source() -> str:
    return resources.files("mdb").joinpath("walker.js").read_text(encoding="utf-8")


def _www_variant(url: str):
    p = urlparse(url)
    host = p.hostname or ""
    if not host or host.startswith("www.") or "." not in host:
        return None
    if re.fullmatch(r"[\d.]+", host) or ":" in host:
        return None                     # www.192.168.1.7 is not a thing
    return urlunparse(p._replace(netloc="www." + p.netloc))


def _dns_preflight(host: str, timeout: float = 3.0) -> str:
    """'ok' | 'hang' | 'fail' — a threaded getaddrinfo with a hard cap.

    Chromium sits on the same system resolver, so a black-holed name would
    otherwise burn the full navigation budget in silence. A 'hang' means
    the resolver swallowed the query — the classic cause is a split-DNS
    rule (corporate VPN, e.g. GlobalProtect) claiming the domain for
    nameservers that are only reachable on-tunnel. Direct DNS (dig) still
    answers in that state, which is what makes it look so mysterious.
    """
    import socket
    import threading
    result = {}

    def work():
        try:
            socket.getaddrinfo(host, 443)
            result["v"] = "ok"
        except socket.gaierror:
            result["v"] = "fail"
        except Exception:
            result["v"] = "fail"

    # A daemon thread, NOT a ThreadPoolExecutor: pool threads are non-daemon
    # and a hung getaddrinfo would block interpreter exit for its full ~30s
    # — exactly the silence this preflight exists to eliminate.
    t = threading.Thread(target=work, daemon=True)
    t.start()
    t.join(timeout)
    return result.get("v", "hang")


_ENGINE_FLAG = "--mdb-engine="


def _descendant_browsers(root_pid: int, token: str = "") -> list:
    """PIDs of browser processes descended from root_pid (chromium via
    playwright's node driver). The watchdog's kill list: sync Playwright
    objects can't be touched from another thread, but the PROCESS can —
    killing the browser makes a wedged page.evaluate raise immediately.
    token narrows the list to the one engine whose browser was launched
    with that flag, and its children; sibling engines keep theirs."""
    import subprocess
    try:
        out = subprocess.run(["ps", "-ww", "-eo", "pid=,ppid=,args="],
                             capture_output=True, text=True, timeout=5).stdout
    except Exception:
        return []
    children, comm = {}, {}
    for line in out.splitlines():
        parts = line.split(None, 2)
        if len(parts) == 3:
            pid, ppid, name = parts
            children.setdefault(ppid, []).append(pid)
            comm[pid] = name
    flag = _ENGINE_FLAG + token
    found, stack = [], [(str(root_pid), not token)]
    while stack:
        parent, ours = stack.pop()
        for c in children.get(parent, []):
            args = comm.get(c, "")
            mine = ours or flag in args.split()
            stack.append((c, mine))
            if mine and (token or "chrom" in args.split(" -")[0].lower()):
                found.append(int(c))
    return found


def _log_relaunch(reason: str) -> None:
    """One line per warm-browser relaunch in relaunch.jsonl, so how often
    it happens can be counted. Best effort: never fails a capture."""
    import json
    from .paths import data_path
    rec = {"ts": datetime.datetime.now(datetime.timezone.utc)
                 .isoformat(timespec="seconds"),
           "event": "relaunch", "pid": os.getpid(), "reason": reason[:300]}
    try:
        path = data_path("relaunch.jsonl")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a") as f:
            f.write(json.dumps(rec) + "\n")
    except OSError:
        pass


def _tcp_preflight(host: str, port: int, timeout: float = 2.0) -> bool:
    """Is this host reachable at all? A host is DEAD only when BOTH the
    requested port and its http/https sibling fail — the
    wallstreetjournal.com signature (every SYN dropped on 443 AND 80).
    An alive host connects in well under a second, so a single probe per
    port suffices; checking BOTH ports absorbs a transient lost SYN on
    one of them without a per-port retry that would drag a truly-dead
    host out to 16s. starringthecomputer.com (connects 0.2s, briefly
    flagged dead by a one-port 3s probe under load) now stays alive via
    its sibling port; wsj-apex still fails in ~6s, not a 30s hang."""
    import socket
    sibling = 80 if port == 443 else 443
    for p in (port, sibling):
        try:
            socket.create_connection((host, p), timeout=timeout).close()
            return True
        except OSError:
            continue
    return False


def _tls_preflight(host: str, port: int, timeout: float = 3.0) -> bool:
    """Does the host complete (or at least answer) a TLS handshake? The
    second half of "is anyone home": wallstreetjournal.com moved from
    dropping every SYN to ACCEPTING the connection and then saying nothing
    until a reset ~20 s later. Chrome retries that reset, so goto burns its
    whole budget and lands on Chrome's own error page. Any TLS answer, even
    a failing one (bad cert, protocol alert), counts as alive: the browser
    can then fail with the real reason.

    False means "silent to THIS TLS stack", never "dead": edges that
    fingerprint the ClientHello (JA3/JA4) or throttle a network (bbc's
    Fastly edge stalled Python and curl from a ProtonVPN exit on
    2026-11-26 while nytimes, also Fastly, answered in 0.3 s) look the
    same from here. So the result is only a hint: the browser still
    navigates, under _TLS_SILENT_COMMIT_S (see Engine._goto). Real TLS
    answers in well under a second, so 3 s costs nothing when healthy.
    Certificates are not verified here; that stays the browser's job."""
    import socket
    import ssl
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    try:
        with socket.create_connection((host, port), timeout=timeout) as raw:
            with ctx.wrap_socket(raw, server_hostname=host):
                return True
    except ssl.SSLError:        # an answer, just not a happy one: alive
        return True
    except OSError:             # timeout, reset, refused: nobody home
        return False


_CHROME_ERROR_CODE = re.compile(r"\bERR_[A-Z0-9_]+\b")

# How long the browser gets to COMMIT (response headers) on a host that was
# silent to our TLS probe. Chrome commits a healthy page in under a second;
# a throttled edge that eventually answers took ~9.5 s on 2026-11-26.
_TLS_SILENT_COMMIT_S = 10.0


class Unreachable(RuntimeError):
    """A classified, final reachability failure: no www/alt retry, no salvage."""


def chrome_error(doc: dict, requested_url: str):
    """The message to raise when the capture landed on Chrome's own error
    page (chrome-error://) instead of the site, else None. That page is
    the browser describing a failure, never content to render."""
    if not str(doc.get("url") or "").startswith("chrome-error://"):
        return None
    text = " ".join(b.get("md", "") for b in doc.get("blocks") or [])
    code = _CHROME_ERROR_CODE.search(text)
    lines = [b.get("md", "").strip() for b in doc.get("blocks") or []
             if b.get("md", "").strip()]
    why = " ".join(lines[:2])[:160] or "no detail"
    host = urlparse(requested_url).hostname or requested_url
    return (f"'{host}' could not be loaded: the browser showed its own "
            f"error page ({code.group(0) if code else 'no error code'}: {why}). "
            f"Diagnose: mdb doctor {host}")


# A bot-verification interstitial (Cloudflare "Just a moment…",
# challenge iframes) — detected by the signatures these services leave:
# their challenge script/host, the running-challenge container, or the
# telltale title over an otherwise-empty body. Used to WAIT for the swap
# in settle and to CLASSIFY a stuck one as a wall.
_IS_CHALLENGE_JS = """
(() => {
  const t = (document.title || '').toLowerCase();
  if (t.includes('just a moment') || t.includes('attention required')
      || t.includes('verifying you are human')) return true;
  if (document.querySelector('#challenge-running, #cf-chl-widget,'
      + ' script[src*="challenges.cloudflare.com"], #challenge-stage,'
      + ' iframe[src*="challenges.cloudflare.com"]')) return true;
  return false;
})()
"""


def _should_block(req_url: str, resource_type: str) -> bool:
    if resource_type in ("media", "font"):
        return True
    return any(h in req_url.lower() for h in TRACKER_HOSTS)


def _settle(page, budget_ms: int, wait_selector: str = None) -> None:
    """Wait for the page to *paint its content*, not merely finish the network.

    1. explicit --wait selector, if given;
    2. else, if the page looks like an unhydrated SPA shell, wait for an
       <article> to attach;
    3. scroll nudge for lazy/IntersectionObserver content;
    4. DOM-text-stability poll — done once innerText stops growing.
    """
    deadline = time.monotonic() + budget_ms / 1000.0
    # Floor at 1, never 0: Playwright reads timeout=0 as "no timeout", so a
    # spent budget turned the waits below into waits-forever. On a page the
    # watchdog had already killed, that pending wait never resolved and the
    # capture hung for good (wsj-apex after a slow goto, 2026-11-25).
    left_ms = lambda: max(1, int((deadline - time.monotonic()) * 1000))
    text_len = lambda: page.evaluate(
        "document.body ? document.body.innerText.length : 0")

    # Cloudflare / interstitial challenge: a "Just a moment…" page runs
    # JS, verifies, and swaps itself for the real content — often within
    # a few seconds even headless. Wait for that swap before doing
    # anything else, so we don't capture the interstitial. If it never
    # clears (hard bot-block), classify handles it as a wall downstream.
    try:
        if page.evaluate(_IS_CHALLENGE_JS):
            wait_end = time.monotonic() + min(left_ms() / 1000.0, 12.0)
            while time.monotonic() < wait_end:
                page.wait_for_timeout(500)
                if not page.evaluate(_IS_CHALLENGE_JS):
                    break
    except Exception:
        pass

    if wait_selector:
        try:
            page.wait_for_selector(wait_selector, state="attached",
                                   timeout=min(left_ms(), 6000))
        except Exception:
            pass
    else:
        try:
            initial = text_len()
        except Exception:
            initial = 0
        if initial < 800:
            # A scriptless page cannot hydrate — the SPA-shell wait would be
            # 2.5s of provably pointless patience (example.com class).
            try:
                has_scripts = page.evaluate("document.scripts.length > 0")
            except Exception:
                has_scripts = True
            if has_scripts:
                try:
                    page.wait_for_selector("article, [role=article]",
                                           state="attached",
                                           timeout=min(left_ms(), 2500))
                except Exception:
                    pass

    # Scroll nudge. Observe first: a page whose imagery is mostly
    # unmaterialized (many <img> with no rendered area — apple.com/iphone
    # holds 106 of 112 back for IntersectionObservers) needs a stepped
    # sweep so mid-page observers actually fire; a single bottom-jump
    # passes through too fast and lit only 6 of them. Everyone else
    # keeps the cheap jump — the sweep (~1.7s max) is paid only where
    # it buys pixels.
    try:
        lazy = page.evaluate(
            "(() => { const im = [...document.querySelectorAll('img')];"
            " if (im.length < 12) return false;"
            " const unsized = im.filter(i => {"
            "   const r = i.getBoundingClientRect();"
            "   return r.width * r.height <= 2500; }).length;"
            " return unsized / im.length > 0.5; })()")
    except Exception:
        lazy = False
    try:
        if lazy and left_ms() > 2500:
            steps = int(page.evaluate(
                "Math.min(12, Math.ceil(document.body.scrollHeight"
                " / Math.max(1, window.innerHeight)))"))
            for i in range(1, steps + 1):
                page.evaluate(f"window.scrollTo(0, {i} * window.innerHeight)")
                page.wait_for_timeout(140)
        else:
            page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            page.wait_for_timeout(120)
        page.evaluate("window.scrollTo(0, 0)")
    except Exception:
        pass

    # Reveal collapsed content BEFORE the stability poll. Two safe,
    # bounded patterns — no arbitrary clicking:
    #   1. <details> disclosure (standard HTML) — just set .open.
    #   2. mobile Wikipedia (Minerva skin) lazy-loads section BODIES via
    #      API and only on toggle; under our iPhone UA a reference
    #      article renders ~1150 chars instead of ~7000. Click its
    #      section headings, which is the documented expand affordance.
    # Guarded to Minerva so no other site gets its headings clicked.
    try:
        expanded = page.evaluate(
            "(() => {"
            " let n = 0;"
            " for (const d of document.querySelectorAll('details:not([open])'))"
            "   { d.open = true; n++; }"
            " if (document.body.classList.contains('skin-minerva')"
            "     || document.querySelector('.mw-mf, .collapsible-heading')) {"
            "   for (const h of document.querySelectorAll("
            "       '.mw-heading, .collapsible-heading, .section-heading'))"
            "     { try { h.click(); n++; } catch (e) {} }"
            " }"
            " return n; })()")
        if expanded:
            # Minerva section bodies arrive over several async API loads;
            # wait for innerText to stop growing (up to 6s) so the poll
            # below doesn't snapshot a half-expanded article. This is why
            # the wiki row flapped article/feed at the prose-count edge.
            grow_end = time.monotonic() + min(left_ms() / 1000.0, 6.0)
            gprev = -1
            while time.monotonic() < grow_end:
                cur = text_len()
                if cur == gprev:
                    break
                gprev = cur
                page.wait_for_timeout(300)
    except Exception:
        pass

    poll_end = time.monotonic() + min(left_ms() / 1000.0, 4.0)
    prev, stable = -1, 0
    while stable < 2 and time.monotonic() < poll_end:
        try:
            cur = text_len()
        except Exception:
            break
        if cur > 0 and cur == prev:
            stable += 1
        else:
            stable, prev = 0, cur
        page.wait_for_timeout(150)


_READY_JS = ("!!document.documentElement && !!document.body"
             " && document.readyState !== 'loading'")
_SWAP_MARKERS = ("Execution context was destroyed",
                 "Cannot read properties of null (reading")


def _ready(page) -> bool:
    try:
        return bool(page.evaluate(_READY_JS))
    except Exception:           # mid-navigation: there is no document to ask
        return False


def _walk(page, script: str, selectors, deadline: float,
          wait_selector: str = None) -> dict:
    """Run the walker on a document that exists. A redirect or reload can
    swap the document out after settle (bbc.co.uk -> bbc.com, which then
    loads again), and a read landing there finds no <html> or <body>. So:
    wait for the new document, settle it, read; three tries at most."""
    wait_end = min(deadline, time.monotonic() + 5.0)    # shared by all tries
    for attempt in range(3):
        if not _ready(page):
            while time.monotonic() < wait_end and not _ready(page):
                page.wait_for_timeout(100)
            if _ready(page):        # the new document needs its own settle
                left_ms = int((deadline - time.monotonic()) * 1000)
                _settle(page, max(0, min(4000, left_ms)), wait_selector)
        # Not ready after the wait still gets read: a slow load that was
        # salvaged is mid-parse but has content.
        try:
            return page.evaluate(script, selectors)
        except Exception as e:
            if not any(m in str(e) for m in _SWAP_MARKERS):
                raise
            if attempt < 2 and time.monotonic() < deadline:
                continue
            if _ready(page):        # a sound document: a real walker bug
                raise
            raise RuntimeError(
                "page has no readable document: it kept navigating or "
                "replacing itself, or it is not HTML. Retry, or try "
                "--headed") from e


class Engine:
    """A warm browser reused across captures (first page pays the launch)."""

    def __init__(self, private: bool = False, timeout: float = 30.0,
                 block_images: bool = True, headed: bool = False,
                 desktop: bool = False, pw=None):
        self._private = private
        self._timeout = timeout
        self._block_images = block_images
        self._headed = headed
        self._desktop = desktop
        # pw: a sync_playwright handle LENT by the caller. Sync Playwright
        # allows exactly one start() per thread, so anything that builds
        # several Engines in one thread (EngineWorker's per-identity cache)
        # must start playwright once and lend it to each engine. An engine
        # only stops what it started.
        self._shared_pw = pw
        self._token = os.urandom(8).hex()   # names this engine's browser
        self._owns_pw = False
        self._pw = self._browser = self._context = None
        self._healed = False        # one heal attempt per process, then fail loud
        self._dns_verdicts = {}     # host -> ok|hang|fail, per session
        self._tcp_verdicts = {}     # (host, port) -> bool, per session
        self._reach_fail = {}       # host -> "tcp" when nothing accepts
        self._tls_silent = set()    # hosts silent to OUR TLS probe: a hint,
                                    # never a verdict (see _tls_preflight)
        self._resolver_rules = {}   # host -> ip, for --host-resolver-rules
        self._no_http2 = False      # sticky after an ERR_HTTP2_PROTOCOL_ERROR
        self._image_requests_stubbed = 0

    def _route_request(self, route, request):
        """Apply resource policy while retaining a classified image count."""
        rt = request.resource_type
        if self._block_images and rt == "image":
            self._image_requests_stubbed += 1
            return route.fulfill(
                status=200, content_type="image/gif", body=_IMAGE_STUB_GIF)
        if _should_block(request.url, rt):
            return route.abort()
        return route.continue_()

    def _resolve_target(self, url: str) -> str:
        """Observe before navigating: a 3s resolver preflight instead of a
        silent 30s goto on a black-holed name. On a dead apex, jump straight
        to www. (no first-30s burn); on a resolver hang, fail immediately
        and say WHY. Also applies per-host URL rewrites (reddit →
        old.reddit) so the browser fetches the extractor-friendly host."""
        from .policy import rewrite_url
        url = rewrite_url(url)
        host = urlparse(url).hostname or ""
        if not host or "." not in host:
            return url
        verdict = self._dns_verdicts.get(host)
        if verdict is None:
            verdict = self._dns_verdicts[host] = _dns_preflight(host)
        if verdict == "ok":
            if self._tcp_ok(url, host):
                if host in self._tls_silent:
                    # Silent to our TLS probe. A www sibling that answers
                    # cleanly is the better bet (the dead-apex case);
                    # otherwise the browser decides, under a commit cap.
                    alt = _www_variant(url)
                    alt_host = urlparse(alt).hostname if alt else ""
                    if (alt_host and _dns_preflight(alt_host) == "ok"
                            and self._tcp_ok(alt, alt_host)
                            and alt_host not in self._tls_silent):
                        return alt
                return url
            # Resolves, but nothing listens (wallstreetjournal.com DROPs
            # every SYN). A www sibling may be the live host; otherwise
            # fail in seconds with the why, not a 30s silent goto.
            alt = _www_variant(url)
            if alt:
                alt_host = urlparse(alt).hostname or ""
                av = self._dns_verdicts.get(alt_host)
                if av is None:
                    av = self._dns_verdicts[alt_host] = _dns_preflight(alt_host)
                if av == "ok" and self._tcp_ok(alt, alt_host):
                    return alt
            raise RuntimeError(
                f"'{host}' resolves but accepts no connections — DNS "
                "answers while every SYN to the service port is dropped, "
                "the signature of a dead-but-resolving host. The live "
                "site may answer on a different domain entirely (try a "
                f"web search for the site name). Diagnose: mdb doctor {host}")
        alt = _www_variant(url)
        if alt:
            alt_host = urlparse(alt).hostname or ""
            alt_verdict = self._dns_verdicts.get(alt_host)
            if alt_verdict is None:
                alt_verdict = self._dns_verdicts[alt_host] = _dns_preflight(alt_host)
            if alt_verdict == "ok":
                return alt
        if verdict == "hang":
            if self._dns_bypass(host):
                return url
            raise RuntimeError(
                f"system resolver black-holes '{host}' (lookup hangs, so the "
                f"browser would wait {int(self._timeout)}s in silence), and "
                "direct DNS has no answer either. Likely a split-DNS rule "
                "claiming this domain — e.g. a corporate VPN (GlobalProtect) "
                f"that isn't connected. Diagnose: mdb doctor {host}")
        raise RuntimeError(f"'{host}' does not resolve (and no www. variant does)")

    def _tcp_ok(self, url: str, host: str) -> bool:
        """Cached connect preflight on the URL's service port. Hosts we
        bypass via resolver rules are exempt — the system resolver would
        hang the very getaddrinfo this check rides on, and Chromium
        connects them by mapped IP anyway."""
        if host in self._resolver_rules:
            return True
        p = urlparse(url)
        port = p.port or (80 if p.scheme == "http" else 443)
        key = (host, port)
        v = self._tcp_verdicts.get(key)
        if v is None:
            v = _tcp_preflight(host, port)
            self._reach_fail[host] = None if v else "tcp"
            if v and p.scheme == "https" and not _tls_preflight(host, port):
                self._tls_silent.add(host)
            self._tcp_verdicts[key] = v
        return v

    def _dns_bypass(self, host: str) -> bool:
        """The system resolver black-holed this host, but direct DNS may
        still answer — the split-DNS-with-tunnel-down state mdb doctor
        diagnoses. Chromium accepts explicit host->IP maps
        (--host-resolver-rules), so route around the damaged resolver
        instead of refusing: map the host (and its www/apex sibling,
        which a redirect would otherwise hang on), relaunch the engine
        with the rules, and say so. TLS is unaffected — the hostname
        still rides SNI and certificate checks; only resolution is ours."""
        from .doctor import _dig
        ips = _dig(host)
        if not ips:
            return False
        self._resolver_rules[host] = ips[0]
        self._dns_verdicts[host] = "ok"
        sib = host[4:] if host.startswith("www.") else "www." + host
        if sib not in self._resolver_rules:
            sips = _dig(sib)
            if sips:
                self._resolver_rules[sib] = sips[0]
                self._dns_verdicts[sib] = "ok"
        mapped = ", ".join(f"{h} → {ip}" for h, ip in
                           sorted(self._resolver_rules.items())
                           if h in (host, sib))
        print(f"mdb: system resolver black-holes '{host}'; routing around "
              f"it via direct DNS ({mapped}). The damage itself persists "
              f"machine-wide — see: mdb doctor {host}", file=sys.stderr)
        self._relaunch()
        return True

    def _relaunch(self) -> None:
        """Tear down browser+context (keeping Playwright itself) so the
        next _ensure() launches with the current resolver rules."""
        for attr in ("_context", "_browser"):
            obj = getattr(self, attr)
            if obj is not None:
                try:
                    obj.close()
                except Exception:
                    pass
                setattr(self, attr, None)
        self._ensure()

    def _launch(self, **kw):
        """chromium.launch that heals a missing browser build once, then retries."""
        from . import browsers
        exe = browsers.executable()
        if exe:
            kw["executable_path"] = exe
        try:
            return self._pw.chromium.launch(**kw)
        except Exception as e:
            if exe and browser_missing(e):
                # A browser the user chose is a config error, not ours to heal.
                raise RuntimeError(
                    f"{browsers.ENV_CHROMIUM} points at a browser that does not "
                    f"exist: {exe}\nFix or unset {browsers.ENV_CHROMIUM} to use "
                    f"mdb's own Chromium.") from e
            if self._healed or not browser_missing(e):
                raise
            self._healed = True
            first_line = str(e).strip().splitlines()[0] if str(e).strip() else ""
            if not heal_browsers(reason=first_line):
                # Playwright's own advice ("run `playwright install`") points at
                # whichever playwright is first on PATH — usually NOT the one in
                # mdb's venv, so following it downloads the wrong revision.
                raise RuntimeError(
                    f"{first_line}\n\nmdb tried to install its browser and failed "
                    f"(details: mdb data dir heal.jsonl). Install it for mdb's own "
                    f"Playwright with:\n\n    {browsers.install_command(sys.executable)}"
                    f"\n\n(a bare `playwright install` may be a different Playwright "
                    f"version, installing into a different directory)") from e
            return self._pw.chromium.launch(**kw)

    def _new_page(self):
        """context.new_page that survives a dead browser: relaunch once, retry."""
        self._ensure()
        try:
            dead = self._browser is not None and not self._browser.is_connected()
        except Exception:
            dead = True
        if dead:
            _log_relaunch("disconnected")
            print("mdb: warm browser is gone (disconnected); relaunching",
                  file=sys.stderr)
            self._relaunch()
        try:
            return self._context.new_page()
        except Exception as e:
            if not browser_closed(e):
                raise
            _log_relaunch(str(e).splitlines()[0])
            print(f"mdb: warm browser is gone ({str(e).splitlines()[0]}); "
                  f"relaunching", file=sys.stderr)
            self._relaunch()
            return self._context.new_page()

    def _goto(self, page, url: str, budget_ms: int) -> None:
        """page.goto(domcontentloaded), except on a host that was silent to
        our TLS probe: there the browser first gets _TLS_SILENT_COMMIT_S to
        commit. A throttled-but-alive edge commits and the load continues on
        the remaining budget; a dead-but-resolving host never commits, and
        fails classified in seconds instead of burning the whole budget."""
        host = urlparse(url).hostname or ""
        if host not in self._tls_silent:
            page.goto(url, wait_until="domcontentloaded", timeout=budget_ms)
            return
        cap_ms = int(min(budget_ms, _TLS_SILENT_COMMIT_S * 1000))
        t0 = time.monotonic()
        try:
            page.goto(url, wait_until="commit", timeout=cap_ms)
        except Exception as e:
            code = _CHROME_ERROR_CODE.search(str(e))
            seen = (f"the browser got {code.group(0)}" if code else
                    f"the browser got no response in {cap_ms // 1000}s")
            raise Unreachable(
                f"'{host}' accepts connections but never answers TLS: "
                f"mdb's probe heard nothing back and {seen}. Either a "
                "dead-but-resolving host (the live site may be on another "
                "domain; try a web search for the site name), or an edge "
                "throttling this network, e.g. a VPN exit (retry off the "
                f"VPN). Diagnose: mdb doctor {host}") from e
        left = budget_ms - int((time.monotonic() - t0) * 1000)
        page.wait_for_load_state("domcontentloaded", timeout=max(1, left))

    def _ensure(self) -> None:
        if self._context is not None:
            return
        from playwright.sync_api import sync_playwright
        from . import browsers
        browsers.configure()        # before the driver starts: it reads the path once
        if self._pw is None:
            if self._shared_pw is not None:
                self._pw = self._shared_pw
                self._owns_pw = False
            else:
                self._pw = sync_playwright().start()
                self._owns_pw = True
        # Anti-fingerprint baseline (every mode): AutomationControlled is what makes
        # navigator.webdriver report `true` — the single loudest tell Akamai/DataDome/
        # Cloudflare check. Disabling it makes webdriver natively `false` (a real value,
        # unlike the JS shim's `undefined`, itself a tell). Pairs with
        # ignore_default_args=['--enable-automation'] on each launch below.
        args = [
            "--disable-blink-features=AutomationControlled",
            "--autoplay-policy=user-gesture-required",
            "--mute-audio",
            _ENGINE_FLAG + self._token,
        ]
        if self._resolver_rules:
            rules = ", ".join(f"MAP {h} {ip}" for h, ip
                              in sorted(self._resolver_rules.items()))
            args.append(f"--host-resolver-rules={rules}")
        if self._no_http2:
            args.append("--disable-http2")
        # Headed = a real browser window on a real GPU, wearing NO
        # costume: real Chrome channel when installed, native UA, no
        # device emulation, no stealth shim. Verification walls
        # (DataDome et al.) exist to catch identity contradictions —
        # headed mode's whole premise is having none. Headless keeps
        # the iPhone-Safari presentation (small pages, Safari cookies
        # read naturally) plus the shim that keeps it self-consistent.
        if self._headed:
            try:
                self._browser = self._pw.chromium.launch(
                    headless=False, channel="chrome", args=args,
                    ignore_default_args=["--enable-automation"])
            except Exception:
                self._browser = self._launch(
                    headless=False, args=args,
                    ignore_default_args=["--enable-automation"])
            ctx_opts = {
                "java_script_enabled": True,
                "locale": "en-US",
                "extra_http_headers": _PRIVACY_HEADERS if self._private else {},
            }
            self._context = self._browser.new_context(**ctx_opts)
        else:
            # Coherent CHROME + NEW headless. Replaces the old iPhone/desktop-Safari costumes:
            # matching the engine (Chromium -> Chrome) removes the whole Safari-UA-on-Blink
            # contradiction class, and --headless=new supplies the full Chrome feature surface
            # (real plugins, window.chrome, pdfViewer) that old headless lacks. One coherent
            # desktop identity for every non-headed fetch; Safari cookies still ride (name/value
            # pairs don't check UA). _CHROME_UA / _STEALTH_DESKTOP carry the platform match.
            self._browser = self._launch(
                headless=False, args=args + ["--headless=new"],
                ignore_default_args=["--enable-automation"])
            hdrs = {"Accept-Language": "en-US,en;q=0.9"}
            if self._private:
                hdrs.update(_PRIVACY_HEADERS)
            ctx_opts = {
                "user_agent": _CHROME_UA,
                "viewport": {"width": 1280, "height": 900},
                "java_script_enabled": True,
                "locale": "en-US",
                "extra_http_headers": hdrs,
            }
            self._context = self._browser.new_context(**ctx_opts)
            self._context.add_init_script(_STEALTH_DESKTOP)
        self._context.add_init_script(_NO_AUTOPLAY_JS)
        if not self._private:
            try:
                self._context.add_cookies(safari_cookies.for_playwright())
            except Exception as e:
                print(f"mdb: could not seed cookies: {e}", file=sys.stderr)

        self._context.route("**/*", self._route_request)

    def capture(self, url: str, wait_selector: str = None,
                screenshot_path: str = None) -> dict:
        """Load one URL, settle, run the walker. Returns a capture bundle.
        screenshot_path additionally saves a full-page PNG — the fidelity
        oracle's evidence (pixels as judge, never as extractor).

        A watchdog rides every capture: page.evaluate has no timeout of
        its own, and a wedged evaluate (concurrent chromium fleets)
        would otherwise hang the CALLER forever — the reader sat on a
        blank page for exactly this. Sync Playwright objects are thread-
        bound, but processes aren't: past the deadline, the watchdog
        kills this process's descendant browsers, the blocked call
        raises, the engine resets, and the caller gets an error it can
        show instead of silence."""
        import threading

        # Reddit .json fast path: browser-free, structured, complete.
        # Runs before the engine even starts; falls through to the HTML
        # path (old.reddit via the rewrite in _resolve_target) when it
        # can't authenticate. Skipped for --headed and explicit waits.
        from .reddit import is_reddit, json_bundle
        if (not self._headed and not wait_selector and not screenshot_path
                and is_reddit(urlparse(url).hostname)):
            rb = json_bundle(url, private=self._private)
            if rb is not None:
                return rb

        self._ensure()
        url = self._resolve_target(url)
        self._image_requests_stubbed = 0
        page = self._new_page()
        budget_ms = int(self._timeout * 1000)
        wd_budget = self._timeout + 15          # page budget + settle slack
        wd_fired = threading.Event()

        def _wd_fire():
            wd_fired.set()
            for pid in _descendant_browsers(os.getpid(), self._token):
                try:
                    os.kill(pid, 9)
                except OSError:
                    pass

        wd = threading.Timer(wd_budget, _wd_fire)
        wd.daemon = True
        wd.start()
        t0 = time.monotonic()
        try:
            def _is_timeout(exc):
                return "Timeout" in type(exc).__name__ or "Timeout" in str(exc)
            salvaged = False
            try:
                self._goto(page, url, budget_ms)
            except Unreachable:
                raise
            except Exception as e:
                # Chromium's HTTP/2 parser is stricter than curl's; some
                # CDNs (adobe.com's) send frames it rejects with
                # ERR_HTTP2_PROTOCOL_ERROR even though the site is fine
                # over HTTP/1.1. Relaunch this engine with H2 disabled
                # (session-sticky) and retry — the DNS-bypass pattern
                # applied to the protocol layer.
                if "ERR_HTTP2_PROTOCOL_ERROR" in str(e) and not self._no_http2:
                    self._no_http2 = True
                    page.close()
                    self._relaunch()
                    page = self._new_page()
                    try:
                        page.goto(url, wait_until="domcontentloaded",
                                  timeout=budget_ms)
                    except Exception as e2:
                        if not _is_timeout(e2):
                            raise
                        salvaged = True
                elif _is_timeout(e):
                    # SALVAGE: a heavy SPA (adobe.com et al.) can render usable
                    # content before domcontentloaded fires; a wall renders
                    # nothing. Don't fail the goto — fall through and extract
                    # whatever loaded; classify judges empty-vs-content downstream.
                    salvaged = True
                else:
                    alt = _www_variant(url)   # backstop; preflight usually caught it
                    if not alt:
                        raise
                    try:
                        page.goto(alt, wait_until="domcontentloaded",
                                  timeout=budget_ms)
                    except Exception as e2:
                        if not _is_timeout(e2):
                            raise
                        salvaged = True
            # On SALVAGE the DOM is already as loaded as it will get — a beacon-heavy
            # page (adobe) never reaches text-stability, so a full settle would run
            # into the watchdog and lose the capture. Grab it with a short settle.
            # Normal path: settle up to the watchdog slack.
            if salvaged:
                settle_ms = 2500
            else:
                settle_ms = max(2000, int((wd_budget - (time.monotonic() - t0)) * 1000) - 3000)
            _settle(page, min(budget_ms, settle_ms), wait_selector)
            from .policy import kill_selectors
            doc = _walk(page, _walker_source(),
                        kill_selectors(urlparse(page.url).hostname),
                        t0 + wd_budget - 3, wait_selector)
            _err = chrome_error(doc, url)
            if _err:
                raise RuntimeError(_err)
            from .x import compact_engagement_rows
            x_engagement_rows = compact_engagement_rows(
                doc, doc.get("url") or page.url)
            if screenshot_path:
                try:
                    page.screenshot(path=screenshot_path, full_page=True)
                except Exception:
                    page.screenshot(path=screenshot_path)
            return {
                "meta": {
                    "requested_url": url,
                    "url": doc.get("url") or page.url,
                    "fetched_at": datetime.datetime.now()
                        .astimezone().isoformat(timespec="seconds"),
                    "mode": safari_cookies.capture_mode(self._private),
                    "extractor": EXTRACTOR_VERSION,
                    "elapsed_ms": int((time.monotonic() - t0) * 1000),
                    "policy_killed": doc.get("policyKilled", 0),
                    "image_requests_stubbed": self._image_requests_stubbed,
                    "fallback_image_urls": _fallback_image_urls(doc),
                    "x_engagement_rows": x_engagement_rows,
                },
                "doc": doc,
            }
        except Exception:
            if wd_fired.is_set():
                _log_relaunch(f"watchdog: {url}")
                # The browser is dead by our own hand; reset so the next
                # capture relaunches clean, and say what happened.
                for attr in ("_context", "_browser"):
                    try:
                        obj = getattr(self, attr)
                        if obj is not None:
                            obj.close()
                    except Exception:
                        pass
                    setattr(self, attr, None)
                raise RuntimeError(
                    f"capture watchdog: page wedged past {int(wd_budget)}s; "
                    f"browser killed and engine reset — retry (cause is "
                    f"usually concurrent chromium fleets)")
            raise
        finally:
            wd.cancel()
            try:
                page.close()
            except Exception:
                pass

    # ------------------------------------------------------------------ forms
    def list_forms(self, url: str) -> list:
        """The fillable forms on a page: [{index, action, method, name, submit_label,
        fields:[{name,type,placeholder,label,required,options}]}] — plus loose search
        boxes not wrapped in a <form>. The OBSERVE step before submit_form."""
        self._ensure()
        url = self._resolve_target(url)
        self._image_requests_stubbed = 0
        page = self._new_page()
        budget_ms = int(self._timeout * 1000)
        try:
            self._goto(page, url, budget_ms)
            _settle(page, min(budget_ms, 4000), None)
            return page.evaluate(_FORMS_JS)
        finally:
            try:
                page.close()
            except Exception:
                pass

    def _find_field(self, page, key: str):
        """Best-effort locator for a field named/labelled/placeheld `key`."""
        ek = key.replace("\\", "").replace('"', "")
        for sel in (f'input[name="{ek}" i]', f'textarea[name="{ek}" i]',
                    f'select[name="{ek}" i]', f'[id="{ek}" i]',
                    f'[placeholder*="{ek}" i]', f'[aria-label*="{ek}" i]'):
            try:
                loc = page.locator(sel).first
                if loc.count() > 0:
                    return loc
            except Exception:
                pass
        try:
            loc = page.get_by_label(key, exact=False).first
            if loc.count() > 0:
                return loc
        except Exception:
            pass
        if key.lower() in ("q", "query", "search", "s", "keyword", "keywords", "term"):
            for sel in ("input[type=search]", "input[name=q]", "input[name=query]",
                        "input[name=s]", "input[role=searchbox]", "input[aria-label*=search i]"):
                try:
                    loc = page.locator(sel).first
                    if loc.count() > 0:
                        return loc
                except Exception:
                    pass
        return None

    def _fill_fields(self, page, fields: dict) -> list:
        filled = []
        for key, val in fields.items():
            loc = self._find_field(page, key)
            if loc is None:
                continue
            try:
                tag = loc.evaluate("el => el.tagName.toLowerCase()")
                typ = (loc.evaluate("el => (el.type||'').toLowerCase()") or "")
                if tag == "select":
                    try:
                        loc.select_option(label=str(val))
                    except Exception:
                        loc.select_option(str(val))
                elif typ in ("checkbox", "radio"):
                    (loc.check if str(val).lower() in ("1", "true", "on", "yes", "checked")
                     else loc.uncheck)()
                else:
                    loc.fill(str(val), timeout=8000)
                filled.append(loc)
            except Exception:
                pass
        return filled

    def _submit_and_wait(self, page, submit, filled, budget_ms):
        clicked = False
        try:
            if submit:
                btn = page.get_by_role("button", name=submit).first
                if btn.count() == 0:
                    btn = page.locator(
                        f'button:has-text("{submit}"), input[type=submit][value*="{submit}" i]').first
                if btn.count() > 0:
                    btn.click(timeout=min(budget_ms, 8000))
                    clicked = True
            if not clicked:
                sb = page.locator('button[type=submit], input[type=submit], [type=submit]').first
                if sb.count() > 0:
                    sb.click(timeout=min(budget_ms, 8000))
                    clicked = True
        except Exception:
            clicked = False
        if not clicked and filled:                     # search-box convention
            try:
                filled[-1].press("Enter")
                clicked = True
            except Exception:
                pass
        if not clicked:                                # last resort: submit the enclosing form
            try:
                page.evaluate("() => { const f = document.querySelector('form'); "
                              "if (f && f.requestSubmit) f.requestSubmit(); else if (f) f.submit(); }")
            except Exception:
                pass
        try:                                           # navigation OR SPA content swap
            page.wait_for_load_state("domcontentloaded", timeout=min(budget_ms, 10000))
        except Exception:
            pass

    def submit_form(self, url: str, fields: dict, submit: str = None,
                    wait_selector: str = None) -> dict:
        """Fill a form and capture the RESULT page as a normal bundle. `fields` maps a
        field's name/label/placeholder to a value; `submit` is a button's text (else the
        last field gets Enter). Rides the session, so logged-in/site-search forms work."""
        self._ensure()
        url = self._resolve_target(url)
        self._image_requests_stubbed = 0
        page = self._new_page()
        budget_ms = int(self._timeout * 1000)
        t0 = time.monotonic()
        try:
            self._goto(page, url, budget_ms)
            _settle(page, min(budget_ms, 4000), None)
            filled = self._fill_fields(page, fields or {})
            if not filled:
                raise RuntimeError(
                    "no form field matched " + ", ".join(repr(k) for k in (fields or {}))
                    + " — call list_forms(url) to see the field names")
            self._submit_and_wait(page, submit, filled, budget_ms)
            _settle(page, min(budget_ms, 8000), wait_selector)
            from .policy import kill_selectors
            doc = _walk(page, _walker_source(),
                        kill_selectors(urlparse(page.url).hostname),
                        time.monotonic() + 10, wait_selector)
            _err = chrome_error(doc, url)
            if _err:
                raise RuntimeError(_err)
            return {
                "meta": {
                    "requested_url": url,
                    "url": doc.get("url") or page.url,
                    "fetched_at": datetime.datetime.now()
                        .astimezone().isoformat(timespec="seconds"),
                    "mode": safari_cookies.capture_mode(self._private),
                    "extractor": EXTRACTOR_VERSION,
                    "elapsed_ms": int((time.monotonic() - t0) * 1000),
                    "policy_killed": doc.get("policyKilled", 0),
                    "image_requests_stubbed": self._image_requests_stubbed,
                    "fallback_image_urls": _fallback_image_urls(doc),
                    "submitted": {"fields": list((fields or {}).keys()),
                                  "final_url": page.url},
                },
                "doc": doc,
            }
        finally:
            try:
                page.close()
            except Exception:
                pass

    def fetch_resource(self, url: str, timeout: float = 20.0):
        """Fetch a raw asset THROUGH the browser — its TLS fingerprint,
        HTTP/2 stack, and cookies. Hostile CDNs (luxury-brand WAFs) tarpit
        non-browser clients like httpx; a navigation to the asset URL is
        indistinguishable from the real thing. Returns (bytes, content_type).

        Navigations have resource_type 'document', so the context's
        image-blocking route does not apply here."""
        self._ensure()
        page = self._new_page()
        try:
            resp = page.goto(url, wait_until="commit",
                             timeout=int(timeout * 1000))
            if resp is None:
                raise RuntimeError("no response")
            return resp.body(), (resp.headers or {}).get("content-type", "")
        finally:
            page.close()

    def close(self) -> None:
        targets = [(self._context, "close"), (self._browser, "close")]
        if self._owns_pw:
            targets.append((self._pw, "stop"))   # never stop a LENT playwright
        for obj, meth in targets:
            if obj is not None:
                try:
                    getattr(obj, meth)()
                except Exception:
                    pass
        self._pw = self._browser = self._context = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class EngineWorker:
    """One thread owns all Playwright state; jobs arrive via a queue.

    Playwright's sync API is thread-bound, so callers that live in other
    threads (MCP tool pool, daemon accept loop) must not touch Engine
    objects directly. Holds one warm engine per privacy mode."""

    def __init__(self):
        self._spawn()

    def _spawn(self):
        """(Re)create the worker thread with a FRESH queue and engine
        set. The queue rides as a thread argument, never read back off
        self — an abandoned wedged loop must not steal jobs from its
        replacement."""
        import queue
        import threading
        self._q = queue.Queue()
        self._thread = threading.Thread(target=self._loop, args=(self._q,),
                                        daemon=True)
        self._thread.start()

    def _loop(self, q):
        # ONE sync_playwright per worker thread, lent to every engine —
        # sync Playwright refuses a second start() in the same thread, so
        # the per-identity cache below would otherwise blow up the moment
        # a client mixes postures (default cookied + --private), which is
        # exactly how the daemon is used in the wild.
        from playwright.sync_api import sync_playwright
        from . import browsers
        browsers.configure()        # before the driver starts: it reads the path once
        pw = sync_playwright().start()
        engines = {}

        def _eng(private, desktop=False):
            key = (private, desktop)     # one warm engine per identity
            e = engines.get(key)
            if e is None:
                e = engines[key] = Engine(private=private, desktop=desktop,
                                          pw=pw)
            return e

        while True:
            job = q.get()
            if job is None:
                for eng in engines.values():
                    eng.close()
                break
            kind, fut = job[0], job[-1]
            try:
                if kind == "capture":
                    _, url, private, wait, desktop, _ = job
                    fut.set_result(_eng(private, desktop).capture(url, wait_selector=wait))
                elif kind == "forms":
                    # forms need a DESKTOP viewport: mobile pages collapse search and
                    # hide inputs behind a tap, so they exist in the DOM but aren't fillable.
                    _, url, private, _ = job
                    fut.set_result(_eng(private, desktop=True).list_forms(url))
                elif kind == "submit":
                    _, url, fields, submit, wait, private, _ = job
                    fut.set_result(_eng(private, desktop=True).submit_form(url, fields, submit, wait))
                else:
                    fut.set_exception(RuntimeError(f"unknown job kind {kind!r}"))
            except Exception as e:
                fut.set_exception(e)

    def capture(self, url: str, private: bool = False,
                wait: str = None, timeout: float = 90.0,
                desktop: bool = False) -> dict:
        from concurrent.futures import Future
        from concurrent.futures import TimeoutError as _FutTimeout
        fut = Future()
        self._q.put(("capture", url, private, wait, desktop, fut))
        try:
            return fut.result(timeout=timeout)
        except _FutTimeout:
            # Watchdog: page.evaluate has no timeout of its own, and a
            # wedged evaluate (concurrent chromium fleets) would other-
            # wise stall this worker forever — every later call timing
            # out against a thread that will never read the queue
            # again. Abandon it, spawn fresh. The stuck chromium may
            # linger until process exit; a leaked process is
            # recoverable, a wedged service is not.
            self._spawn()
            raise RuntimeError(
                f"capture wedged past {int(timeout)}s and the engine "
                f"worker was replaced — retry the fetch (cause is "
                f"usually concurrent chromium fleets)")

    def list_forms(self, url: str, private: bool = False, timeout: float = 60.0) -> list:
        from concurrent.futures import Future
        from concurrent.futures import TimeoutError as _FutTimeout
        fut = Future()
        self._q.put(("forms", url, private, fut))
        try:
            return fut.result(timeout=timeout)
        except _FutTimeout:
            self._spawn()
            raise RuntimeError("list_forms wedged; the engine worker was replaced — retry")

    def submit_form(self, url: str, fields: dict, submit: str = None,
                    wait: str = None, private: bool = False, timeout: float = 90.0) -> dict:
        from concurrent.futures import Future
        from concurrent.futures import TimeoutError as _FutTimeout
        fut = Future()
        self._q.put(("submit", url, fields, submit, wait, private, fut))
        try:
            return fut.result(timeout=timeout)
        except _FutTimeout:
            self._spawn()
            raise RuntimeError("submit_form wedged; the engine worker was replaced — retry")

    def close(self):
        self._q.put(None)
        self._thread.join(timeout=10)


def wants_desktop(url: str) -> bool:
    from .policy import wants_desktop as _wd
    return _wd(urlparse(url).hostname or "")


def capture(url: str, private: bool = False, timeout: float = 30.0,
            wait_selector: str = None, headed: bool = False,
            desktop: bool = None) -> dict:
    """One-shot capture. Tries the engine daemon first (warm Chromium,
    sub-second; auto-spawned on first use) and falls back to a local
    engine when the daemon path is unavailable or disabled. Headed
    captures never ride the daemon — the window is the point.

    desktop=None auto-selects a desktop UA for hosts that serve thin
    mobile pages (policy.DESKTOP_HOSTS); pass True/False to force."""
    if desktop is None:
        desktop = wants_desktop(url)
    if not headed:
        from . import daemon
        bundle = daemon.capture_via_daemon(url, private, wait_selector, desktop)
        if bundle is not None:
            return bundle
    with Engine(private=private, timeout=timeout, headed=headed,
                desktop=desktop) as eng:
        return eng.capture(url, wait_selector=wait_selector)
