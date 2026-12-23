"""Checkin gate — the suite every commit must pass.

Two phases. Phase 0 re-runs the offline fixture corpus (emit truths,
no network, always gates). Phase 1 sweeps a manifest of real sites,
each chosen because it stresses a different part of the pipeline, and
asserts *structural* expectations (shape, item counts, fences, tables)
rather than content — headlines change hourly; shapes don't.

    .venv/bin/python tests/checkin.py                 # full gate
    .venv/bin/python tests/checkin.py --offline-only  # fixtures only
    .venv/bin/python tests/checkin.py hn apple        # site filter
    .venv/bin/python tests/checkin.py --install-hook  # git pre-commit

Network policy: if the network itself is down, the live sweep is
SKIPPED with a loud warning and the gate passes on fixtures alone —
a checkin gate must not block commits on airplane wifi. When the
network is up, every site failure blocks, classified with the why
(dns / timeout / tls / shape / thin / assert), because "27/30 passed"
without the why is Level-1 telemetry.

Escape hatches: MDB_CHECKIN_SKIP_LIVE=1, or git commit --no-verify.
"""

import json
import os
import re
import socket
import sys
import time

sys.path.insert(0, "src")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

# ---------------------------------------------------------------- manifest

# Each site earns its slot by stressing something the others don't.
SITES = [
    dict(name="hn", url="https://news.ycombinator.com",
         why="layout tables + repeated-unit detector + param pager",
         shape="feed", min_feed_items=20, pagination_via="rel"),
    dict(name="cnn", url="https://www.cnn.com",
         why="stretched-link cards + app-shell overlay kill",
         shape="feed", min_feed_items=15),
    dict(name="bbc", url="https://www.bbc.co.uk",
         why="index-card fragment merging, consent chrome",
         shape="feed", min_feed_items=10),
    dict(name="apple", url="https://www.apple.com",
         why="marketing page: lazy images, thin text, heavy nav",
         title_re=r"Apple", min_links=15, min_chars=400),
    dict(name="quantum", url="https://www.quantum.com",
         why="www-retry + the split-DNS afternoon (mdb doctor's origin)",
         title_re=r"(?i)quantum|intelligent data management", min_chars=400, env_dns_warn=True),
    dict(name="wiki", url="https://en.wikipedia.org/wiki/Hacker_News",
         why="article shape + mobile-Wikipedia section expand: under the "
             "iPhone UA sections lazy-collapse to a ~1150-char stub, so a "
             "high char floor guards the settle's expand from regressing",
         shape="article", min_headings=3, min_chars=6000),
    dict(name="pydocs", url="https://docs.python.org/3/library/functools.html",
         why="code-fence fidelity + semantic rel=next pager",
         shape="article", min_fences=4, pagination_via="rel"),
    dict(name="iana", url="https://www.iana.org/assignments/http-status-codes/http-status-codes.xhtml",
         why="pure data tables -> pipe tables",
         contains=["| --- |"], min_chars=2000),
    dict(name="github", url="https://github.com/anthropics/claude-code",
         why="SPA-ish repo page: README must outweigh the chrome",
         min_chars=1000, min_links=10),
    dict(name="xkcd", url="https://xkcd.com",
         why="RSS auto-discovery + comic image capture",
         has_feed=True, has_image=True),
    dict(name="search", url="https://www.mojeek.com/search?q=lto+tape+capacity",
         why="the search pipeline agents ride via search_web",
         min_links=5, min_chars=500),
    dict(name="wsj-apex", url="https://wallstreetjournal.com",
         why="dead-but-resolving apex (the live site is wsj.com): DNS "
             "answers, then either every SYN is dropped (through 2026-11) "
             "or the connection opens and TLS never answers (since "
             "2026-11-25) — must fail fast and classified, either way. "
             "Worst case ~16s: apex + www TLS probes (3s each) + the 10s "
             "browser commit cap",
         expect_error="dead-but-resolving host", max_error_s=20),
    dict(name="wsj", url="https://www.wsj.com",
         why="DataDome vantage check: EITHER a classified wall (with the "
             "why, never a silent one-line ghost) OR, when DataDome waves "
             "this vantage through, the real front as a feed. Captured "
             "private so the operator's own WSJ session can't decide it",
         shape=["wall", "feed"], wall_contains=["Nothing rendered"],
         private=True),
    dict(name="slow-host", url="https://www.starringthecomputer.com/computers.html",
         why="slow shared host the TCP preflight false-flagged dead — "
             "the both-ports probe must let it through, not refuse it",
         min_chars=500),
    dict(name="cloudflare", url="https://www.imfdb.org/wiki/Main_Page",
         why="Cloudflare 'Just a moment…' JS challenge — the settle must "
             "wait for it to clear, then render the real page (not the "
             "interstitial); if it ever stops clearing this flips to wall",
         contains=["Firearms"], min_chars=1500),
    dict(name="reddit", url="https://www.reddit.com/r/programming",
         why="reddit .json fast path (cookies) or old.reddit fallback — a "
             "subreddit must read as a feed of linked posts, browser-free "
             "when authenticated",
         shape="feed", min_feed_items=15),
]

DETERMINISM_URL = "https://example.com"   # captured twice; hashes must match


# ---------------------------------------------------------------- checks

def _classify_error(e: Exception) -> str:
    m = str(e).lower()
    if "resolve" in m or "dns" in m or "not known" in m:
        return "dns"
    if "timeout" in m or "timed out" in m:
        return "timeout"
    if "ssl" in m or "tls" in m or "cert" in m:
        return "tls"
    return "error"


def _check_site(site: dict, bundle: dict, manifest, body: str) -> list:
    """Structural expectations -> list of failure strings (empty = pass)."""
    fails = []
    lines = body.splitlines()
    if "shape" in site:
        # a str asserts one shape; a list accepts any of them (sites whose
        # behavior is vantage-dependent, e.g. a bot-wall that sometimes
        # waves the IP through to the real page)
        wanted = site["shape"]
        wanted = [wanted] if isinstance(wanted, str) else wanted
        if manifest.shape not in wanted:
            fails.append(f"shape: wanted {'|'.join(wanted)}, got "
                         f"{manifest.shape} (conf {manifest.confidence})")
        if manifest.shape == "wall":
            for needle in site.get("wall_contains", []):
                if needle not in body:
                    fails.append(f"wall missing: {needle!r}")
    if "min_chars" in site and len(body) < site["min_chars"]:
        fails.append(f"thin: {len(body)} chars < {site['min_chars']}")
    if "min_links" in site:
        n = body.count("](http")
        if n < site["min_links"]:
            fails.append(f"links: {n} < {site['min_links']}")
    if "min_feed_items" in site:
        n = sum(1 for l in lines if l.startswith("- ") and "](http" in l)
        if n < site["min_feed_items"]:
            fails.append(f"feed items: {n} < {site['min_feed_items']}")
    if "min_fences" in site and body.count("```") // 2 < site["min_fences"]:
        fails.append(f"code fences: {body.count('```') // 2} "
                     f"< {site['min_fences']}")
    if "min_headings" in site:
        n = sum(1 for l in lines if l.startswith("#"))
        if n < site["min_headings"]:
            fails.append(f"headings: {n} < {site['min_headings']}")
    for needle in site.get("contains", []):
        if needle not in body:
            fails.append(f"missing: {needle!r}")
    if "title_re" in site:
        title = bundle["doc"].get("title", "")
        if not re.search(site["title_re"], title):
            fails.append(f"title {title!r} !~ /{site['title_re']}/")
    if site.get("has_feed") and not bundle["doc"].get("feeds"):
        fails.append("no RSS feed discovered")
    if site.get("has_image"):
        if not any(b.get("images") or b.get("kind") == "img"
                   for b in bundle["doc"]["blocks"]):
            fails.append("no images captured")
    if site.get("pagination_via"):
        nxt = (bundle["doc"].get("pagination") or {}).get("next") or {}
        if nxt.get("via") != site["pagination_via"]:
            fails.append("pagination: wanted next via "
                         f"{site['pagination_via']}, got {nxt or 'none'}")
    return fails


# ---------------------------------------------------------------- phases

def offline_gate() -> bool:
    from mdb.cli import selftest
    print("phase 0 — offline fixture corpus")
    ok = selftest() == 0
    ok = _policy_sanity() and ok
    ok = _pagination_sanity() and ok
    ok = _preview_focus_sanity() and ok
    ok = _image_stub_sanity() and ok
    ok = _daemon_generation_sanity() and ok
    ok = _x_engagement_sanity() and ok
    ok = _save_destination_sanity() and ok
    return ok


def _save_destination_sanity() -> bool:
    """Human saves follow Safari; machine archives remain app data."""
    from mdb.paths import downloads_dir
    from mdb.save import suggested_page_path

    folder = downloads_dir(
        env={"HOME": "/Users/researcher"}, platform="darwin",
        safari_path="~/Desktop/Research")
    path = suggested_page_path(
        "Evidence", "https://example.com/item", dest_dir=folder)
    good = (folder == "/Users/researcher/Desktop/Research"
            and path.startswith(folder + "/")
            and path.endswith("-example-com-evidence.md"))
    print("  research save: " + (
        "OK (Safari folder → prompted Markdown export)"
        if good else "FAIL save destination policy drifted"))
    return good


def _x_engagement_sanity() -> bool:
    """X's icon-led action counts must become one labeled visual row."""
    from mdb.x import compact_engagement_rows

    blocks = []
    for x, action, count in (
            (366, "reply", "47"),
            (483, "retweet", "34"),
            (601, "like", "481")):
        blocks.append({
            "landmark": "main", "bbox": [x, 734, 24, 20],
            "fontSize": 15, "bold": False, "kind": "p", "md": count,
            "links": [], "images": [], "uiAction": action,
        })
    blocks.append({
        "landmark": "main", "bbox": [718, 734, 41, 20],
        "fontSize": 15, "bold": False, "kind": "p",
        "md": "[248K](https://x.com/a/status/1/analytics)",
        "links": [{"text": "248K",
                   "href": "https://x.com/a/status/1/analytics"}],
        "images": [],
    })
    doc = {"blocks": blocks}
    count = compact_engagement_rows(doc, "https://x.com/home")
    wanted = ("_Replies 47 · Reposts 34 · Likes 481 · "
              "Views [248K](https://x.com/a/status/1/analytics)_")
    good = (count == 1 and len(doc["blocks"]) == 1
            and doc["blocks"][0]["md"] == wanted
            and doc.get("xEngagementRows") == 1)
    print("  x engagement: " + (
        "OK (four controls → one labeled row)"
        if good else "FAIL engagement controls stayed fragmented"))
    return good


def _daemon_generation_sanity() -> bool:
    """Spawn readiness must identify the new code generation, not any ping."""
    from unittest.mock import patch
    from mdb import daemon

    stale = {"pid": 10, "stamp": 100}
    fresh = {"pid": 11, "stamp": 200}
    with patch.object(daemon.subprocess, "Popen"), \
            patch.object(daemon, "ping", side_effect=[stale, fresh]) as probe, \
            patch.object(daemon.time, "sleep"):
        good = daemon._spawn(expected_stamp=200)
    good = good and probe.call_count == 2
    print("  daemon generation: " + (
        "OK (stale ping rejected, fresh stamp accepted)"
        if good else "FAIL spawn accepted the wrong daemon generation"))
    return good


def _image_stub_sanity() -> bool:
    """Blocked images must succeed cheaply, never enter a site's onerror path."""
    from mdb.capture import Engine, _IMAGE_STUB_GIF, _fallback_image_urls

    class Request:
        resource_type = "image"
        url = "https://fixture.invalid/original.jpg"

    class Route:
        fulfilled = None
        aborted = continued = False

        def fulfill(self, **kwargs):
            self.fulfilled = kwargs

        def abort(self):
            self.aborted = True

        def continue_(self):
            self.continued = True

    engine, route = Engine(), Route()
    engine._route_request(route, Request())
    fallback_doc = {
        "blocks": [{"images": [
            "https://fixture.invalid/cnn-fallback-image.jpg",
            "https://fixture.invalid/cnn-fallback-image.jpg",
        ]}]
    }
    good = (route.fulfilled is not None
            and route.fulfilled.get("content_type") == "image/gif"
            and route.fulfilled.get("body") == _IMAGE_STUB_GIF
            and not route.aborted and not route.continued
            and engine._image_requests_stubbed == 1
            and _fallback_image_urls(fallback_doc) == 1)
    print("  image stub: " + (
        "OK (valid response + counters)"
        if good else "FAIL image blocking can still trigger onerror"))
    return good


def _image_stub_browser_sanity(engine) -> list:
    """Browser-level proof that a failed-image fallback is not activated."""
    from urllib.parse import quote

    original = "https://fixture.invalid/original.jpg"
    fallback = "https://fixture.invalid/fallback-image.jpg"
    html = (
        "<title>image stub</title><main>"
        f"<img src='{original}' alt='original asset' width='320' height='200' "
        f"onerror=\"this.src='{fallback}'\">"
        "<p>Image source must survive capture.</p></main>"
    )
    bundle = engine.capture("data:text/html," + quote(html))
    urls = {
        url
        for block in bundle["doc"].get("blocks") or []
        for url in block.get("images") or []
    }
    meta = bundle["meta"]
    failures = []
    if original not in urls or fallback in urls:
        failures.append("onerror fallback rewrote authored image URL")
    if meta.get("image_requests_stubbed") != 1:
        failures.append(
            f"stub telemetry={meta.get('image_requests_stubbed')!r}, wanted 1")
    if meta.get("fallback_image_urls") != 0:
        failures.append(
            f"fallback telemetry={meta.get('fallback_image_urls')!r}, wanted 0")
    return failures


def _pagination_sanity() -> bool:
    """Frozen HN guard: pager metadata must prevent More joining item 30."""
    from mdb.bundle import load
    from mdb.classify import classify
    from mdb.emit import emit, emit_body
    from mdb.reader import _pagination_href
    bundle = load("tests/fixtures/hn-front.bundle.json")
    pager = bundle["doc"].get("pagination") or {}
    body = emit_body(bundle, classify(bundle))
    full = emit(bundle, classify(bundle))
    good = (pager.get("next", {}).get("via") == "param"
            and pager.get("next", {}).get("confidence") == 0.8
            and "\n\nNext page: [More](" in body
            and "— [More]" not in body and "- [More]" not in body
            and "pagination_next:" in full
            and _pagination_href(bundle["doc"]["url"], bundle, "next")
                == "https://news.ycombinator.com/?p=2"
            and _pagination_href("https://news.ycombinator.com/?p=2",
                                 bundle, "prev")
                == "https://news.ycombinator.com/?p=1")
    print("  pagination: " + ("OK (classified + separated + exported)"
                              if good else "FAIL pager regression"))
    return good


def _preview_focus_sanity() -> bool:
    """A peek window must leave input with mdb so second Space can close it."""
    from mdb.reader import _JXA_IMAGE_WINDOW
    good = ("orderFrontRegardless" in _JXA_IMAGE_WINDOW
            and "makeKeyAndOrderFront" not in _JXA_IMAGE_WINDOW
            and "activateIgnoringOtherApps" not in _JXA_IMAGE_WINDOW)
    print("  preview: " + ("OK (non-activating; Space remains with reader)"
                           if good else "FAIL preview steals keyboard focus"))
    return good


def _policy_sanity() -> bool:
    """The per-host desktop-UA list is invisible until a site renders
    thin — guard it here so an accidental empty/typo doesn't silently
    drop back to mobile for Wikipedia et al."""
    from mdb.policy import wants_desktop
    want = {"en.wikipedia.org": True, "www.apple.com": False,
            "news.ycombinator.com": False,
            "stackoverflow.com": True}
    bad = [h for h, exp in want.items() if wants_desktop(h) != exp]
    if bad:
        print(f"  policy: FAIL desktop-host verdicts wrong for {bad}")
        return False
    print("  policy: OK (desktop-UA host list intact)")
    return True


def _network_up() -> bool:
    try:
        socket.getaddrinfo("news.ycombinator.com", 443)
        return True
    except OSError:
        return False


def live_sweep(pick: list) -> bool:
    from mdb.bundle import content_hash
    from mdb.capture import Engine
    from mdb.classify import classify
    from mdb.emit import emit_body

    sites = [s for s in SITES if not pick or s["name"] in pick]
    print(f"\nphase 1 — live sweep ({len(sites)} sites"
          f"{' + determinism' if not pick else ''})")
    failures = 0
    baseline = _load_baseline()
    with Engine() as eng:
        stub_fails = _image_stub_browser_sanity(eng)
        if stub_fails:
            failures += 1
            print(f"  image-stub FAIL {'; '.join(stub_fails)}")
        else:
            print("  image-stub ok   original URL survived blocked payload")
        for site in sites:
            t0 = time.time()
            try:
                if site.get("private"):
                    # privacy is an Engine-construction property; a site
                    # that must see the anonymous web (wall assertions)
                    # gets its own short-lived cookie-free engine — in a
                    # fresh thread, because sync Playwright refuses to
                    # start twice in one thread (it raises the misleading
                    # "inside the asyncio loop" error)
                    import threading
                    from mdb.capture import Engine as _PrivEngine
                    _res = {}

                    def _priv_capture():
                        try:
                            _peng = _PrivEngine(private=True)
                            try:
                                _res["bundle"] = _peng.capture(site["url"])
                            finally:
                                _peng.close()
                        except Exception as exc:  # surfaced in main thread
                            _res["err"] = exc

                    _t = threading.Thread(target=_priv_capture, daemon=True)
                    _t.start()
                    _t.join(120)
                    if "err" in _res:
                        raise _res["err"]
                    if "bundle" not in _res:
                        raise TimeoutError("private capture thread timed out")
                    bundle = _res["bundle"]
                else:
                    bundle = eng.capture(site["url"])
                manifest = classify(bundle)
                body = emit_body(bundle, manifest)
                if site.get("expect_error"):
                    failures += 1
                    print(f"  {site['name']:9} FAIL expected a classified "
                          f"failure but the page rendered — did the host "
                          f"come alive? update the manifest")
                    continue
                fails = _check_site(site, bundle, manifest, body)
            except Exception as e:
                dt = time.time() - t0
                want = site.get("expect_error")
                if want:
                    if want in str(e) and dt < site.get("max_error_s", 10):
                        print(f"  {site['name']:9} ok   classified failure "
                              f"in {dt:.1f}s (not a 30s hang)")
                    else:
                        failures += 1
                        print(f"  {site['name']:9} FAIL wanted {want!r} "
                              f"fast, got: {str(e)[:70]} ({dt:.1f}s)")
                    continue
                # A DNS black-hole on an env_dns_warn site is machine state
                # (GlobalProtect split-DNS holds quantum.com until reboot),
                # not a tool regression — warn, don't block the commit.
                if site.get("env_dns_warn") and _classify_error(e) == "dns":
                    print(f"  {site['name']:9} WARN [dns/env] "
                          f"{str(e)[:80]} ({dt:.1f}s) — mdb doctor "
                          f"{site['url'].split('/')[2]}")
                    continue
                failures += 1
                print(f"  {site['name']:9} FAIL [{_classify_error(e)}] "
                      f"{str(e)[:90]} ({dt:.1f}s)")
                continue
            dt = time.time() - t0
            slow = "  SLOW" if dt > 12 else ""
            if fails:
                failures += 1
                print(f"  {site['name']:9} FAIL shape={manifest.shape} "
                      f"({dt:.1f}s) — {'; '.join(fails)}")
            else:
                # Drift sensor: a big drop against the recorded baseline
                # means the site changed under us (layout shift, new
                # wall) even though every static assertion still holds.
                drift = ""
                prev = baseline.get(site["name"])
                if prev and len(body) < prev * 0.5:
                    drift = f"  DRIFT: {prev // 1000}k -> {len(body) // 1000}k chars vs baseline"
                baseline[site["name"]] = len(body)
                cov = manifest.signals.get("coverage")
                print(f"  {site['name']:9} ok   shape={manifest.shape} "
                      f"conf={manifest.confidence} "
                      f"{len(body) // 1000}k chars cov={cov} "
                      f"({dt:.1f}s){slow}{drift}")

        if not pick:   # determinism rides the same warm engine
            hashes = [content_hash(emit_body(b, classify(b)))
                      for b in (eng.capture(DETERMINISM_URL),
                                eng.capture(DETERMINISM_URL))]
            if hashes[0] == hashes[1]:
                print(f"  determin. ok   {hashes[0]}")
            else:
                failures += 1
                print(f"  determin. FAIL hash drift: {hashes}")

    if not pick:
        # The daemon path — the CLI's ACTUAL first path, which every
        # other row here bypasses by using its own Engine. The captain
        # found the blind spot the hard way: a wedged/stale daemon made
        # `mdb apple.com` hang while all our engine-direct tests were
        # green. Asserts: it answers inside one page budget, and it
        # speaks the client's extractor version (the handshake restarts
        # stale daemons automatically; this row proves that works).
        from mdb import EXTRACTOR_VERSION
        from mdb import daemon as dmn
        t0 = time.time()
        try:
            b = dmn.capture_via_daemon(DETERMINISM_URL)
            dt = time.time() - t0
            served = (b or {}).get("meta", {}).get("extractor")
            if b is None:
                failures += 1
                print(f"  daemon    FAIL unavailable ({dt:.1f}s) — the "
                      f"silent local-engine fallback would hide this")
            elif served != EXTRACTOR_VERSION:
                failures += 1
                print(f"  daemon    FAIL stale after handshake: "
                      f"{served} != {EXTRACTOR_VERSION}")
            else:
                # Mixed postures through ONE daemon worker: the per-
                # identity engine cache once started sync Playwright a
                # second time in the same thread (found in the wild
                # minutes after 2.0.0 shipped — cookied fetch after a
                # --private fetch). The shared-pw lend fixes it; this
                # row keeps it fixed.
                b2 = dmn.capture_via_daemon(DETERMINISM_URL, private=True)
                if b2 is None:
                    failures += 1
                    print(f"  daemon    FAIL mixed-posture: private "
                          f"capture after cookied returned None")
                else:
                    print(f"  daemon    ok   extractor={served} + "
                          f"mixed postures ({time.time() - t0:.1f}s)")
        except Exception as e:
            failures += 1
            print(f"  daemon    FAIL {str(e)[:80]} "
                  f"({time.time() - t0:.1f}s)")

    _save_baseline(baseline)
    total = len(sites) + (0 if pick else 2)
    print(f"live sweep: {total - failures}/{total} passing")
    return failures == 0


_BASELINE = os.path.expanduser("~/.mdb/checkin-baseline.json")


def _load_baseline() -> dict:
    """Per-site body sizes from the previous run — host-local memory the
    drift sensor compares against (a site can pass every static
    assertion and still have quietly lost half its content)."""
    try:
        with open(_BASELINE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save_baseline(b: dict) -> None:
    import json as _json
    try:
        os.makedirs(os.path.dirname(_BASELINE), exist_ok=True)
        with open(_BASELINE, "w", encoding="utf-8") as f:
            _json.dump(b, f, indent=1, sort_keys=True)
    except OSError:
        pass


HOOK = """#!/bin/sh
# mdb checkin gate — installed by: tests/checkin.py --install-hook
# Escapes: MDB_CHECKIN_SKIP_LIVE=1 git commit ... | git commit --no-verify
cd "$(git rev-parse --show-toplevel)" || exit 1
exec .venv/bin/python tests/checkin.py
"""


def install_hook() -> int:
    root = os.popen("git rev-parse --show-toplevel").read().strip()
    path = os.path.join(root, ".git", "hooks", "pre-commit")
    with open(path, "w") as f:
        f.write(HOOK)
    os.chmod(path, 0o755)
    print(f"installed {path}")
    return 0


LIVE_SWEEP_CAP = int(os.environ.get("MDB_CHECKIN_LIVE_CAP", "240"))


def _live_sweep_guarded(pick: list) -> bool:
    """Watchdog: the sweep runs as its own PROCESS GROUP under a hard
    wall-clock cap. Concurrent chromium fleets can wedge page.evaluate
    (no timeout exists at that layer), and a gate that can hang inside
    a pre-commit hook is worse than any bug it catches — it wedged
    twice on 2026-07-05 before this guard. On breach: SIGKILL the whole
    group (the chromium children too), say so loudly, and gate on
    fixtures alone — the same posture as a dead network, because a
    wedged fleet is an environment failure, not a code verdict.
    MDB_CHECKIN_STRICT=1 fails the gate instead."""
    import signal
    import subprocess
    sys.stdout.flush()   # parent is block-buffered under pipes; the child
    # inherits the fd and would otherwise print phase 1 before phase 0
    # --sweep-child: phase 1 ONLY. The child used to run as --live-only,
    # which also ran phase 2 and printed its own gate verdict, so every
    # commit paid for the form sweep twice and printed two FAIL/PASS lines.
    cmd = [sys.executable, os.path.abspath(__file__), "--sweep-child", *pick]
    proc = subprocess.Popen(cmd, start_new_session=True,
                            cwd=os.path.dirname(os.path.dirname(
                                os.path.abspath(__file__))))
    try:
        return proc.wait(timeout=LIVE_SWEEP_CAP) == 0
    except subprocess.TimeoutExpired:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except OSError:
            pass
        proc.wait()
        # Chromium utility/gpu processes escape the group when their
        # broker dies mid-kill and reparent to launchd; reap the
        # orphans (ppid 1, headless shell only) so wedges don't
        # accrete stray processes across gate runs.
        try:
            out = subprocess.run(["ps", "-eo", "pid=,ppid=,comm="],
                                 capture_output=True, text=True).stdout
            for line in out.splitlines():
                parts = line.split(None, 2)
                if (len(parts) == 3 and parts[1] == "1"
                        and "chrome-headless-shell" in parts[2]):
                    os.kill(int(parts[0]), signal.SIGKILL)
        except Exception:
            pass
        strict = bool(os.environ.get("MDB_CHECKIN_STRICT"))
        print(f"\nphase 1 — WEDGED past {LIVE_SWEEP_CAP}s; process group "
              f"killed (chromium children included). "
              + ("Failing: MDB_CHECKIN_STRICT is set." if strict else
                 "Gating on fixtures alone — rerun tests/checkin.py "
                 "--live-only once the fleet is quiet."))
        return not strict


def main() -> int:
    args = sys.argv[1:]
    if "--install-hook" in args:
        return install_hook()
    offline_only = "--offline-only" in args
    live_only = "--live-only" in args
    pick = [a for a in args if not a.startswith("--")]
    if "--sweep-child" in args:            # spawned by _live_sweep_guarded
        return 0 if live_sweep(pick) else 1

    t0 = time.time()
    ok = True
    if not live_only:
        ok = offline_gate() and ok
    if not offline_only:
        if os.environ.get("MDB_CHECKIN_SKIP_LIVE"):
            print("\nphase 1 — SKIPPED (MDB_CHECKIN_SKIP_LIVE)")
        elif not _network_up():
            print("\nphase 1 — SKIPPED: network unavailable; gating on "
                  "fixtures alone. Run the live sweep when back online.")
        else:
            ok = _live_sweep_guarded(pick) and ok
        # phase 2 — form sweep: known search forms must render a Tab-reachable FORM in the
        # reader AND return results on submit (guards the walker->emit->parse_body->submit chain).
        if not os.environ.get("MDB_CHECKIN_SKIP_LIVE") and _network_up():
            print("\nphase 2 — form sweep (search forms render + submit)")
            try:
                from form_sweep import run as _form_run
                ok = _form_run() and ok
            except Exception as e:
                print(f"  form sweep ERROR: {type(e).__name__}: {e}")
                ok = False
    print(f"\ncheckin gate: {'PASS' if ok else 'FAIL'} "
          f"({time.time() - t0:.0f}s)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
