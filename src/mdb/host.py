"""The two desktop actions that differ by operating system: copy and open."""

import os
import shutil
import subprocess
import sys


def clipboard_command(env=None, platform: str = None):
    """The argv that puts stdin on the clipboard, or None if there is none."""
    env = os.environ if env is None else env
    platform = sys.platform if platform is None else platform
    if platform == "darwin":
        return ["pbcopy"]
    tools = [["xclip", "-selection", "clipboard"], ["xsel", "-ib"]]
    if env.get("WAYLAND_DISPLAY"):
        tools.insert(0, ["wl-copy"])
    return next((t for t in tools if shutil.which(t[0])), None)


def copy(text: str) -> None:
    cmd = clipboard_command()
    if cmd is None:
        raise RuntimeError("no clipboard tool (install wl-clipboard or xclip)")
    subprocess.run(cmd, input=text.encode(), check=True, timeout=5)


def open_url(url: str) -> str:
    """Open a web URL in the user's browser; '' if that was not possible.

    MDBROWSE_BROWSER names an app on macOS (default Safari) and a command
    elsewhere (default: the desktop's own choice, through xdg-open)."""
    if not url.startswith(("http://", "https://")):
        return ""
    chosen = os.environ.get("MDBROWSE_BROWSER")
    try:
        if sys.platform == "darwin":
            app = chosen or "Safari"
            r = subprocess.run(["open", "-a", app, url], check=False,
                               timeout=5, capture_output=True)
            if r.returncode != 0:       # unknown app name -> system default
                subprocess.run(["open", url], check=False, timeout=5)
                return "default browser"
            return app
        if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            return ""                   # no desktop (server, plain SSH)
        command = chosen if chosen and shutil.which(chosen) else "xdg-open"
        if not shutil.which(command):
            return ""
        subprocess.Popen([command, url], stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
        return chosen if command == chosen else "default browser"
    except Exception:
        return ""
