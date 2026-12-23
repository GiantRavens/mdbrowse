"""Where mdb's browser lives: captive by default, overridable on purpose.

Playwright pins one exact browser build per release and, by default, keeps
every build in a cache shared by every Playwright on the machine. Any other
tool's `playwright install`, or a cache cleanup, can then leave mdb without
the build its pinned Playwright expects. So mdb keeps its own browsers in its
own data directory, which nothing else writes to or prunes.

Precedence (first match wins):

1. ``MDB_CHROMIUM``           an exact Chromium/Chrome executable; mdb will
                              not try to install or heal a browser you chose
2. ``MDB_BROWSERS_PATH``      a browsers directory just for mdb
3. ``PLAYWRIGHT_BROWSERS_PATH`` already set in the environment: honoured, so
                              a deliberate machine-wide setup keeps working
4. captive default            ``<mdb data dir>/browsers``

``configure()`` must run before ``sync_playwright().start()``: the Playwright
driver reads ``PLAYWRIGHT_BROWSERS_PATH`` once, when it starts.
"""

import os

from .paths import data_path

ENV_CHROMIUM = "MDB_CHROMIUM"
ENV_BROWSERS = "MDB_BROWSERS_PATH"
ENV_PLAYWRIGHT = "PLAYWRIGHT_BROWSERS_PATH"

_state = None


def resolve(env=None) -> dict:
    """Work out which browser mdb should use, without changing anything."""
    env = os.environ if env is None else env
    exe = env.get(ENV_CHROMIUM)
    if env.get(ENV_BROWSERS):
        path, source = os.path.expanduser(env[ENV_BROWSERS]), ENV_BROWSERS
    elif env.get(ENV_PLAYWRIGHT):
        path, source = env[ENV_PLAYWRIGHT], ENV_PLAYWRIGHT
    else:
        path, source = data_path("browsers", env=env), "captive"
    return {
        "path": path,
        "source": source,
        "executable": os.path.expanduser(exe) if exe else None,
    }


def configure() -> dict:
    """Point this process's Playwright at mdb's browsers. Idempotent.

    Sets PLAYWRIGHT_BROWSERS_PATH in os.environ, so the Playwright driver and
    any `python -m playwright install` mdb spawns both see the same directory.
    """
    global _state
    if _state is None:
        _state = resolve()
        os.environ[ENV_PLAYWRIGHT] = _state["path"]
    return _state


def executable():
    """The user-chosen browser executable, or None for Playwright's own build."""
    return configure()["executable"]


def install_command(python: str) -> str:
    """The exact shell command that installs mdb's browser by hand."""
    st = configure()
    return (f"{ENV_PLAYWRIGHT}={_shell_quote(st['path'])} "
            f"{_shell_quote(python)} -m playwright install --no-shell chromium")


def _shell_quote(s: str) -> str:
    import shlex
    return shlex.quote(s)


def _reset_for_tests():
    global _state
    _state = None
