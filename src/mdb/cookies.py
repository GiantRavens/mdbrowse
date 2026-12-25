"""Safari cookie jar -> Playwright cookies. Browse as yourself by default.

MDB_COOKIES_FILE names a Netscape cookies.txt to use instead, on any
system; it is the only cookie source off macOS.

Port of the proven binarycookies parser from legacy mdbrowse.py: the page
table is big-endian, cookie records inside each page are little-endian.
"""

import os
import struct
import sys
import time

_COOKIE_PATHS = (
    "~/Library/Containers/com.apple.Safari/Data/Library/Cookies/Cookies.binarycookies",
    "~/Library/Cookies/Cookies.binarycookies",
)
_MAC_EPOCH_OFFSET = 978307200  # seconds between 1970-01-01 and 2001-01-01
_cache = None


def _path():
    for p in _COOKIE_PATHS:
        full = os.path.expanduser(p)
        if os.path.isfile(full):
            return full
    return None


def _parse(path: str):
    with open(path, "rb") as f:
        data = f.read()
    if data[:4] != b"cook":
        return []
    n_pages = struct.unpack(">I", data[4:8])[0]
    page_sizes = struct.unpack(">" + "I" * n_pages, data[8:8 + 4 * n_pages])
    pos = 8 + 4 * n_pages
    out = []
    for size in page_sizes:
        page = data[pos:pos + size]
        pos += size
        try:
            n_cookies = struct.unpack("<I", page[4:8])[0]
            offsets = struct.unpack("<" + "I" * n_cookies, page[8:8 + 4 * n_cookies])
        except struct.error:
            continue
        for off in offsets:
            try:
                c = page[off:]
                csize = struct.unpack("<I", c[0:4])[0]
                c = c[:csize]
                flags = struct.unpack("<I", c[8:12])[0]
                uo, no, po, vo = struct.unpack("<IIII", c[16:32])
                expiry = struct.unpack("<d", c[40:48])[0] + _MAC_EPOCH_OFFSET

                def _s(o):
                    end = c.find(b"\x00", o)
                    return c[o:(end if end != -1 else len(c))].decode("utf-8", "replace")

                dom = _s(uo)
                if not dom:
                    continue
                out.append({
                    "domain": dom, "name": _s(no), "path": _s(po) or "/",
                    "value": _s(vo), "secure": bool(flags & 1),
                    "httponly": bool(flags & 4), "expires": expiry,
                })
            except (struct.error, IndexError):
                continue
    return out


def _parse_netscape(path: str):
    """cookies.txt: seven tab-separated fields per line, with curl's
    "#HttpOnly_" prefix on the domain of httpOnly cookies."""
    out = []
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.rstrip("\r\n")
            httponly = line.startswith("#HttpOnly_")
            if httponly:
                line = line[len("#HttpOnly_"):]
            fields = line.split("\t")
            if line.startswith("#") or len(fields) != 7 or not fields[0]:
                continue
            domain, _, cpath, secure, expiry, name, value = fields
            try:
                expires = float(expiry or 0)
            except ValueError:
                continue
            out.append({"domain": domain, "name": name, "path": cpath or "/",
                        "value": value, "secure": secure.upper() == "TRUE",
                        "httponly": httponly, "expires": expires})
    return out


def load():
    """All non-expired cookies, parsed once per process. [] if unreadable."""
    global _cache
    if _cache is not None:
        return _cache
    chosen = os.environ.get("MDB_COOKIES_FILE")
    if chosen:
        # A named file is the whole answer: never fall back to Safari's jar.
        try:
            cookies = _parse_netscape(os.path.expanduser(chosen))
        except OSError as e:
            print(f"mdb: can't read MDB_COOKIES_FILE ({e}). Continuing "
                  "without cookies.", file=sys.stderr)
            cookies = []
    else:
        path = _path()
        if not path:
            _cache = []
            return _cache
        try:
            cookies = _parse(path)
        except (PermissionError, OSError):
            print("mdb: can't read Safari cookies (grant Full Disk Access, or "
                  "use --private). Continuing without cookies.", file=sys.stderr)
            cookies = []
    now = time.time()
    _cache = [c for c in cookies if not c["expires"] or c["expires"] > now]
    return _cache


def capture_mode(private: bool) -> str:
    """What a capture's provenance may claim. "authenticated" only when there
    were cookies to send: Linux has no cookie source, and macOS without Full
    Disk Access reads none."""
    if private:
        return "private"
    return "authenticated" if load() else "anonymous"


def for_httpx(cookies=None):
    """Build an httpx.Cookies jar with proper domain/path scoping, so the
    right cookies go to the right host even across redirects (used for
    authenticated image downloads in the reader)."""
    import httpx
    from http.cookiejar import Cookie
    jar = httpx.Cookies()
    for c in (cookies if cookies is not None else load()):
        dom = c["domain"]
        dot = dom.startswith(".")
        try:
            jar.jar.set_cookie(Cookie(
                version=0, name=c["name"], value=c["value"],
                port=None, port_specified=False,
                domain=dom, domain_specified=dot, domain_initial_dot=dot,
                path=c["path"], path_specified=True,
                secure=c["secure"],
                expires=int(c["expires"]) if c["expires"] else None,
                discard=False, comment=None, comment_url=None,
                rest={"HttpOnly": ""} if c["httponly"] else {},
            ))
        except Exception:
            pass
    return jar


def for_playwright(cookies=None):
    """Shape parsed cookies for Playwright's context.add_cookies()."""
    out = []
    for c in (cookies if cookies is not None else load()):
        out.append({
            "name": c["name"], "value": c["value"], "domain": c["domain"],
            "path": c["path"], "secure": c["secure"], "httpOnly": c["httponly"],
            "expires": int(c["expires"]) if c["expires"] else -1,
        })
    return out
