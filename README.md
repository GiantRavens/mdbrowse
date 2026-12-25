# mdbrowse

**Compile and browse the web in markdown.**

`mdb` is a web → markdown **compiler** with a terminal browser on top to make it possible to browse the full web from a terminal window.

Humans get a non-noisy way to browse the web in simple markdown, llms get a token-efficient way to browse the web.

**How it Works**

When you launch mdb in a terminal, mdb launches an actual Chromium/Chrome browser behind your terminal window. The page
loads with all the niceties of a full browser, from JavaScript loading, cookies and more - something W3M could never give you. 
From that browser window mdb extracts the structure and essence of that page (geometry, landmarks, computed styles — never re-parsed HTML
strings). The full DOM and page interaction stay inside the browser;
but humans get a zen-like no-fluff browsing experience, and agents get a highly token-efficient view of the web.
The compiler classifies each page's
*shape* and emits clean, hierarchically correct markdown that can be snapshotted to archive webpages as clean markdown.

mdb includes additional tools like an archive store,
change-watching sensors, an MCP server for agents, speech output ideal for sight-challenged users.

- **Full browser feature-set** mdb reads your Safari cookies by default so your logged-in
  and paywalled-to-you pages render as you'd see them. Or use the `--private` flag to go without.
- **No fluff** Light DOM re-ordering ensures articles come out as clean prose that drops most ads and pushes all that menubar and sidebard junk down - and works well with feeds (HN, news
  sites) presenting one linked line per story
- **Site-smart.** Write site-handling rules as you like - by default thin-mobile sites (Wikipedia, Stack Overflow, Reddit)
  are captured with a desktop UA; Reddit uses its `.json` endpoint for
  a browser-free structured read (old.reddit HTML when unauthenticated);
  Cloudflare "Just a moment…" challenges are waited out before capture.
  Per-host rules live in `policy.py` (+ `~/.mdb/policy.json`).
- **Deterministic and diffable.** Front-matter carries provenance
  (source, retrieved, mode, shape+confidence, extractor version) and a
  body content-hash. Same page state → identical body. Pages become
  versionable.
- **Choose your ad 'stance'** Tracker hosts are blocked at the
  network; first-party ad furniture (reddit promoted posts, AdSense
  slots) is dropped by per-host policy rules (`policy.py`) — each rule
  carries its why, removal is counted in front-matter
  (`policy_killed`), user rules merge from `~/.mdb/policy.json`, and
  `MDBROWSE_NO_POLICY=1` turns the layer off.

## Simple, Zen browsing from a terminal console

Terminal browsers have always been the calm way to read the web, but have been quietly broken for twenty years: lynx and w3m parse
HTML, meanwhile most sites are unreadable without a full JavaScript engine. 

mdbrowse is a spiritual
successor to those tools in a full browser processor, then delivers the text as md format in the terminal.
mdbrowse by default uses keyboard-first vim motions, tabs to hop to focusable
links, even forms work such as Wikipedia or DuckDuckGo. 

## Built for agents; with a toolbox for analysts

Since LLMs charge per token, reading full HTML is highly inefficient - raw HTML costs
about 9× mdb's tokens per fact, and most "clean" extractors pay for
their cleanliness by dropping the links or flattening the structure.

In the benchmark suite of tools mdb is the only extractor with 100%
fact recall AND navigable links AND surviving structure — the suite
table below has the details. The MCP server (`mdb-mcp`) hands that
surface to any agent: fetch with provenance, web search, link
filtering, pagination slices served from the capture cache.

The same properties make it an exellent open-source intel tool:

- **Capture the web as citable 'point in time' snapshots:** Same page state → identical
  bytes, with front-matter provenance (source URL, retrieval time,
  auth mode, shape + confidence, extractor version) and a body
  content-hash. Captures are diffable, versionable, quotable evidence.
- **Watch pages for change over time:** `mdb watch` keeps versioned snapshots and fires
  only on real change — classified readings (ok / changed+diff /
  error+why), never a bare "page fetched".
- **Build your searchable web content memory** Everything captured lands in a
  full-text-searchable archive (`mdb search`, `archive_search`) that
  works offline.
- **Read failure feedback:** Sites that throw up bot-walls and paywalls come back classified as
  walls with the reason - you can simply key 'O' no a page to open the URL in your rich browser - likely the cookies you save will let mdb through the next time.

## Install

```bash
brew install giantravens/tap/mdbrowse     # installs mdb and mdb-mcp
```

mdb installs its own Chromium the first time it needs one (about 350 MB,
under a minute), in its own data folder. See "Which browser mdb uses" below.

From source instead:

```bash
git clone https://github.com/GiantRavens/mdbrowse
cd mdbrowse
sh scripts/install.sh   # preflight, install, verify (add --install-uv if uv is missing)
```

The project `.venv` is host-local. Not mandatory either: any Python
3.11+ environment works if you install mdb into it and give that same
environment a Chromium.

### Optional authenticated backends

mdb always tries its native browser/compiler first. On a covered X or Reddit
URL that classifies as a login wall or application shell, the terminal reader
offers an `E` action to confirm a read-only retry through an installed
authenticated backend. Nothing is installed or invoked silently.

```bash
mdb setup backends                         # detect tools + show installation/security notes
mdb <x-status-url> --backend opencli       # explicitly use logged-in Chrome
mdb <x-status-url> --backend twitter-cli   # explicitly use X's structured API adapter
mdb <url> --allow-external-fallback        # native first; retry only after wall/app classification
```

OpenCLI and twitter-cli are separate, optional upstream projects. OpenCLI
requires its Chrome Browser Bridge extension and local daemon; twitter-cli
extracts X cookies and calls unofficial private APIs. See
[Authenticated and gated sites](docs/gated-sites.md) before enabling either.

## Getting Started

This section assumes you are comfortable copying commands into Terminal,
but not necessarily comfortable debugging Python, virtual environments,
or browser automation.

### What you are installing

`mdb` is a command-line app. You run it from Terminal, and it opens web
pages through a real browser engine in the background. It then shows the
page as clean, keyboard-friendly markdown in your terminal.

Three pieces are involved:

- The `mdbrowse` project folder: the source code you are in now.
- A local Python environment: `.venv/` inside this folder. It keeps
  mdb's Python packages separate from the rest of your computer.
- A Playwright Chromium browser: the browser engine mdb uses for page
  capture. This is separate from Safari, Chrome, and Firefox. mdb keeps
  it in its own data folder and installs it itself.

### One-time setup

Open Terminal and go to the project folder. If you keep this repository
somewhere else, use that folder instead:

```bash
cd ~/Documents/mdbrowse
```

Run the installer:

```bash
sh scripts/install.sh --plan   # what it found and what it will do; changes nothing
sh scripts/install.sh          # do it
```

It creates the local Python environment, installs mdb into it, installs
the browser engine, links `mdb` and `mdb-mcp` into `~/.local/bin`, and then
checks the result: version, built-in self-test, one live page, and the MCP
server import, each with how much a pass tells you.

- `--install-uv` fetches `uv` for your user if you do not have it.
- If it stops partway, run it again. A `.venv` that cannot be used is
  renamed to `.venv.partial-<time>`, never deleted.
- Each phase's start, finish and failure is recorded in `install.jsonl`
  in mdb's data folder.
- `--uninstall-plan` lists what to remove or update. It runs nothing.

Running `./mdb` in a fresh checkout does the same install, without the
links and checks.

If you prefer to do the same setup by hand:

```bash
uv venv
uv pip install -e .
.venv/bin/mdb --install-browser
```

Set `MDBROWSE_NO_BOOTSTRAP=1` if you want `./mdb` to fail instead of
building the `.venv` automatically.

### Using your own Python environment

You do not have to use the project `.venv`. If you already manage Python
environments with another tool, use Python 3.11 or newer, activate your
environment, then install mdb and its browser there:

```bash
cd ~/Desktop/notebook/code/mdbrowse
uv pip install -e .
mdb --install-browser
mdb --version
```

The important rule is that `mdb` and its Python packages must belong to
the same active environment. If you use
your own environment, run `mdb ...` instead of `./mdb ...`; the repo-root
`./mdb` launcher is designed around this checkout's `.venv`.

### Your first page

Start with a small, reliable page:

```bash
./mdb https://example.com --plain --no-pager
```

You should see a short markdown page. This proves the Python
environment, browser engine, network, and compiler are all working.

Now try the interactive reader:

```bash
./mdb https://news.ycombinator.com
```

Useful first (vim-like) keys:

- `j` and `k` move down and up.
- `Tab` moves to the next link or image.
- `Enter` opens the focused link.
- `H` goes back.
- `Space` previews the focused image, or scrolls when no image is
  focused. Press `Space` again to close that preview.
- `?` opens help.
- `q` quits.

Mouse wheel scrolling and clicking links also work in most terminals.

### Running mdb from anywhere

The safest command is always `./mdb` from inside the project folder but you can place it anywhere on your path.

Installing with brew is the simplest way to install it and keep it updated.

Some fun mdb tricks:

Print a page without opening the reader:

```bash
./mdb https://example.com --plain
```

Search the web from your terminal:

```bash
./mdb search "most useful open source intel tools"
```

Save a page as Markdown in Safari's download folder:

```bash
./mdb https://example.com --save
./mdb https://example.com --save-to research/example.md
```

Add a page to your searchable archive:

```bash
./mdb https://example.com --archive
```

Watch a page for future changes:

```bash
./mdb watch add https://example.com --name example
./mdb watch scan
```

Download a linked file:

```bash
./mdb get https://example.com/file.pdf
```

### Where files go

Explicitly saved pages and downloaded links go to Safari's configured
download folder on macOS (normally `~/Downloads`). In the reader, `s`
prompts for the page filename and `d` prompts for the download directory;
press Return to accept the displayed default.

The searchable agent archive and watch history remain application data:

- macOS: `~/Library/Application Support/mdbrowse/archive`
  and `~/Library/Application Support/mdbrowse/watch`
- Linux/BSD: `${XDG_DATA_HOME:-~/.local/share}/mdbrowse/archive`
  and `${XDG_DATA_HOME:-~/.local/share}/mdbrowse/watch`
- Windows: `%LOCALAPPDATA%\mdbrowse\archive`
  and `%LOCALAPPDATA%\mdbrowse\watch`

`MDBROWSE_DOWNLOADS` overrides the default folder for both saved pages and
downloaded links. `--save-to FILE` and `mdb get --out DIR` provide
per-command destinations.

Old folders named `~/mdbrowse-archive` or `~/mdbrowse-watch` are from
older defaults. They are safe to move into the new app-data folders, or
you can keep using them by setting `MDBROWSE_ARCHIVE` and
`MDBROWSE_WATCH_DIR`.

### Linux

Capture, the warm background browser, search, feeds, watch, archive, save,
download and the MCP server run on Linux. Checked on Debian 13, x86_64.

```bash
sh scripts/install.sh --install-uv
# if the browser lacks system libraries:
sudo .venv/bin/python -m playwright install-deps chromium
```

What differs from macOS:

- **Cookies.** There is no browser jar to read on Linux, so pages are fetched
  signed out and their front matter says `mode: "anonymous"`. To browse signed
  in, export a `cookies.txt` (Netscape format) from your browser and set
  `MDB_COOKIES_FILE` to its path. Treat that file like a password. On a Mac
  the variable replaces Safari's cookies. For X and Reddit the optional
  authenticated backends above also work.
- **Copy** (`y`, `Y`) needs `wl-clipboard`, `xclip` or `xsel`.
- **Open in browser** (`O`) uses `xdg-open`, or the command named in
  `MDBROWSE_BROWSER`. It needs a desktop session.
- **Not available:** the Safari start page, bookmarks and Reading List, and
  speech (`--speak`, `v`). Bare `mdb` opens a short page saying how to get
  started, and the other commands say why they cannot run.

### Privacy basics

By default, mdb reads Safari cookies on macOS so pages look like they do
when you are signed in. That is useful for sites you already have access
to, but it also means mdb is browsing as you.

Homebrew installs bash and zsh completions automatically. For a manual
installation, generate the completion script from the executable:

```bash
mdb completion bash
mdb completion zsh
```

Use private mode when you do not want Safari cookies sent:

```bash
./mdb https://example.com --private
```

Saved pages and archives are plain Markdown files on your computer. Do not
save private pages unless you are comfortable storing their text locally.

### If something goes wrong

If `uv` is missing, install it first. On macOS with Homebrew:

```bash
brew install uv
```

If first-run setup fails, the message names the phase and what to do. You
can also run the steps by hand from the project folder:

```bash
uv venv
uv pip install -e .
```

If mdb says the browser is missing, it normally installs it by itself.
If that failed (no network, for example), retry with:

```bash
mdb --install-browser
```

Do not use a bare `playwright install`: that runs whichever Playwright is
first on your PATH, which may be a different version installing into a
different folder.

### Which browser mdb uses

mdb pins its Playwright version, and each Playwright version works with
exactly one Chromium build. So by default mdb keeps that build in its own
folder (`~/Library/Application Support/mdbrowse/browsers` on macOS,
`~/.local/share/mdbrowse/browsers` on Linux), where other tools' Playwright
installs and cache cleanups cannot break it. If it goes missing, mdb
reinstalls it once and logs that to `heal.jsonl` in the same data folder.
Restarts of the warm browser are logged to `relaunch.jsonl` beside it.

To use a different browser, set one of these (first match wins):

| Variable | Effect |
|---|---|
| `MDB_CHROMIUM` | Path to a Chromium or Chrome executable. mdb uses it as is and never installs or repairs it. |
| `MDB_BROWSERS_PATH` | A Playwright browsers folder just for mdb. |
| `PLAYWRIGHT_BROWSERS_PATH` | If already set in your environment, mdb honours it like any Playwright tool. |

If a site blocks the background browser, try a visible browser window:

```bash
./mdb https://example.com --headed
```

If a page is acting strangely because of login state, compare normal and
private mode:

```bash
./mdb https://example.com
./mdb https://example.com --private
```

If you only want to check whether the installed copy still works:

```bash
./mdb --selftest
```

## Use

```bash
mdb                                  # Safari start page (bookmarks, reading list)
mdb news.ycombinator.com             # interactive reader (default in a terminal)
mdb <url> --plain                    # non-interactive render (centered; --no-center)
mdb <url> --raw                      # markdown document with front-matter
mdb <url> --save                     # Markdown in Safari's download folder
mdb <url> --save-to research/a.md    # Markdown at an explicit path
mdb <url> --archive                  # searchable mdb application-data archive
mdb <url> --headed                   # visible real-Chrome window; verification walls (wall shape) trust it
mdb <url> --fallback-headed          # retry headed only after an explicit access-denied wall
mdb <url> --backend opencli          # explicit authenticated Chrome backend (optional install)
mdb <url> --backend twitter-cli      # explicit structured X backend (optional install)
mdb <url> --allow-external-fallback  # native first; authenticated retry only after wall/app
mdb setup backends                   # backend status, installation, and security notes
mdb <url> --speak                    # the page talks (macOS say; --voice, MDBROWSE_VOICE)
mdb <url> --speak-out article.aiff   # page as an audio file
mdb search rust atomics              # web search (DuckDuckGo; MDBROWSE_SEARCH_ENGINE/URL overrides)
mdb feed https://xkcd.com/atom.xml   # RSS/Atom as a feed page
mdb get <file-url>                   # authenticated download (~/Downloads)
mdb oracle <url>                     # judge markdown fidelity against a screenshot
mdb <url> --dump bundle|manifest|body  # inspect any compiler stage
mdb --selftest                       # re-emit the fixture corpus, diff vs goldens
```

Search defaults to DuckDuckGo now that mdb runs a full Playwright browser.
Choose another built-in engine with `MDBROWSE_SEARCH_ENGINE=mojeek` or
`MDBROWSE_SEARCH_ENGINE=ddg-html`, or provide a custom template with
`MDBROWSE_SEARCH_URL='https://example.com/search?q={q}'`.

### Data locations

Human-directed page saves and downloads use Safari's configured Downloads
folder (or `MDBROWSE_DOWNLOADS`). The searchable MCP archive and watch stores
default to per-user application data:

- macOS: `~/Library/Application Support/mdbrowse/{archive,watch}`
- Linux/BSD: `${XDG_DATA_HOME:-~/.local/share}/mdbrowse/{archive,watch}`
- Windows: `%LOCALAPPDATA%\mdbrowse\{archive,watch}`

`MDBROWSE_HOME` relocates both stores. `MDBROWSE_ARCHIVE` and
`MDBROWSE_WATCH_DIR` override the archive or watch store individually.
Older `~/mdbrowse-archive` and `~/mdbrowse-watch` folders are not moved
automatically; move them into the new paths or set the env vars above if
you want to keep using them in place.

### Watch sensors — versioned pages that fire on real change

```bash
mdb watch add https://example.com/pricing --name pricing
mdb watch scan          # check all; commits changes to a git store
mdb watch diff pricing  # last change as a patch
mdb watch digest        # Claude narrates the week's changes (briefing material)
```

Store: the app-data `watch` directory (git; `git log -p <name>.md` is
the page's history). The trigger hashes **visible text only** —
rotating URL tokens never false-fire.

### The reader

Vim-style, with a single **focus ring** over links, images, and forms
(browser-like Tab). Two verbs: **Enter = go, Space = peek** (preview or
close the focused image; page-down otherwise). Every keystroke's effect is
predictable from what is visibly highlighted.

Search forms are visible affordances, but they do not auto-focus on page
load. Press `f` for the prompt-driven search flow, or `Tab` into the
field when you want typed characters to go there.

| keys | |
|---|---|
| `Tab` / `S-Tab` | next / previous focusable — full-extent highlight, even wrapped |
| `Enter` / `o` · `Space` | go · peek |
| `y` · `u` / `Y` · `d` | yank focused URL · copy current URL · download focused target |
| `(` `)` · `{` `}` | heading / block motions |
| `j k` `C-d C-u` `C-f C-b` `gg G` `zt zz zb` | scrolling and placement |
| `/` `n` `N` | search |
| `H` / `L` · `r` | history back / forward · reload |
| `f` | fill the page's search form (GET), submit as navigation |
| `F` | open the page's advertised RSS feed |
| `.` / `,` | next / previous detected page |
| `S` / `a` | summarize / ask this page (Claude); answers are pages, `H` returns |
| `v` | speak from the focused element (`v` again stops; `--announce` speaks on focus) |
| `s` · `B` · `O` | Save As Markdown · add to Safari Reading List · open in browser (`MDBROWSE_BROWSER`) |
| `:` | URL, `s terms`, `ddg terms`, `mojeek terms`, `safari:start`, `feed:URL` |
| `?` · `q` | help overlay · quit |

Mouse: wheel scrolls, click follows, click 🖼 previews. (tmux: `set -g mouse on`.)

### Agents and speed

- **MCP server** (`mdb-mcp`, registered as `mdbrowse`): `fetch_page`
  (markdown + provenance; long pages paginate via `start_char`, the
  continuation served from the capture cache), `search_web` (results as
  linked lines), `page_links` (with a `pattern` regex filter),
  `archive_page` (returns the body hash — compare to detect change),
  `archive_search` (full text over the archive: a personal web memory),
  and the watch fleet — `watch_add` / `watch_list` / `watch_scan`
  (structured readings: ok / changed+diff / error+why) / `watch_diff` /
  `watch_remove`.
- **Agent probe suite** (`tests/agent_probes.py`): live regression
  guards for the actions agents actually perform — docs code fidelity,
  pipe tables, search, feed digests, link filtering, pagination
  stitching, hash determinism, fast classified failure.
- **Engine daemon**: warm Chromium behind `~/.mdb/engine.sock`,
  auto-spawned on first CLI capture, idle-exit after 30 min. Warm
  fetches run ~0.7–1.0s. `mdb daemon start|stop|status|run`;
  `MDBROWSE_DAEMON=off` disables.
- **Browser execution, token-shaped output**: agents are not scraping a
  TUI transcript. They ride the same real browser capture as the reader,
  but only the classified markdown page, links, forms, provenance, and
  requested slices cross the MCP boundary.

## How it works

1. **Capture** — Chromium/Chrome via Playwright, Safari cookies unless
   `--private`, stealth shim, tracker/image/media blocking, autoplay
   suppression, content-stability settle, 3s DNS preflight (black-holed
   names fail fast *with the why*). `walker.js` runs inside the page and
   emits leaf blocks with landmark, kind, inline-markdown, links, and
   geometry, plus document-level feed and pagination affordances.
   `page.content()` is never taken.
2. **Classify** — a cheap shape manifest (`article | feed | page | app`
   with confidence) from bundle signals, before any emission.
3. **Emit** — per-shape assembly: repeated-unit detection collapses
   card fragments to one line per item (shared link target + signature
   periodicity); headings remap to a strict hierarchy; nav/aside/footer
   demote to link lists; forms stay out of documents (they're
   affordances — the reader's `f` uses them from the bundle).

Every stage is inspectable (`--dump`), every change is measured, across
five suite tiers:

| tier | guards | run |
|---|---|---|
| fixture corpus (10) | emit truths, offline, deterministic | `mdb --selftest` |
| live probes | network truths (hostile CDNs, DNS) | `tests/live_probes.py` |
| agent probes | task truths (the MCP verbs agents ride) | `tests/agent_probes.py` |
| checkin gate | fixtures + 11-site live sweep, every commit | `tests/checkin.py` (pre-commit hook: `--install-hook`) |
| fidelity oracle | pixel truths — screenshots as judge, never extractor | `mdb oracle URL` |
| benchmark | mdb vs other agent web tools: tokens, recall, links, structure, speed, determinism | `tests/benchmark.py` |

The benchmark compares seven approaches (mdb, raw
HTML, tag-strip, Chromium innerText, trafilatura, pandoc, Jina reader)
against ground-truth fact signals that no contender defines. Headline
numbers (2026-07-05): mdb is the only contender with 100% recall AND
navigable links AND surviving structure; raw HTML costs ~9× mdb's
tokens per fact; the pandoc pipeline emits 2 tokens for all of HN.

## Releasing (maintainer)

Commit the release first: the new version in `pyproject.toml` and
`src/mdb/__init__.py`, and a `CHANGELOG.md` heading that names it. Then
`scripts/release.sh --dry-run`, and `scripts/release.sh`. It runs the full
gate before anything is pushed, then pushes, tags, creates the GitHub release
and points the Homebrew formula at the new tarball. If it stops partway, fix
the cause and run it again.

## History

v1 (a single-file `mdbrowse.py`: fetch → strip → convert → repair) was
retired on 2026-07-04 after the v2 compiler exceeded it on every axis —
see `CHANGELOG.md` and git history. Its best parts (settle heuristic,
binarycookies parser, Safari integration, tracker lists) live on inside
v2.
