"""One door for every `claude -p` call mdbrowse makes.

By default this is a plain `claude -p`. An optional helper module can stand
in for it, for example to record what each call cost: point MDB_LLM_HELPER
at a Python file, or put `llm_receipt.py` in mdb's data folder. The helper
provides `run_claude(prompt, caller=, purpose=, model=, timeout=,
input_text=, args=, cwd=)`, returning an object with stdout, stderr and
returncode, and a NEUTRAL path: an empty working directory for calls that
need no tools or project context.
"""

import importlib.util
import os
import shutil
import subprocess
from pathlib import Path

from .paths import data_path

# Flags for a text-only call through a helper: no settings, MCP servers or tools.
LEAN = ["--setting-sources", "", "--strict-mcp-config", "--tools", ""]


def helper():
    """The optional helper module, or None when none is configured."""
    path = Path(data_path("llm_receipt.py", env_var="MDB_LLM_HELPER"))
    if not path.is_file():
        return None
    path = path.resolve()      # a symlinked helper finds its own neighbours
    spec = importlib.util.spec_from_file_location("mdb_llm_helper", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def available() -> bool:
    return shutil.which("claude") is not None


def why_unavailable() -> str:
    return "the claude CLI is not on PATH"


def run(prompt: str, *, purpose: str, timeout: float, input_text: str = "", args=None):
    """One `claude -p` call. MDB_CLAUDE_MODEL picks the model; unset, the CLI's
    own default applies (a helper is given "opus"). `args` are extra CLI flags
    for a caller that needs a tool."""
    model = os.environ.get("MDB_CLAUDE_MODEL", "")
    h = helper()
    if h is None:
        cmd = ["claude", "-p", prompt, *(args or [])]
        if model:
            cmd += ["--model", model]
        return subprocess.run(cmd, input=input_text, capture_output=True,
                              text=True, timeout=timeout)
    lean = args is None
    if lean:
        h.NEUTRAL.mkdir(parents=True, exist_ok=True)
    return h.run_claude(prompt, caller=f"mdbrowse.{purpose}", purpose=purpose,
                        model=model or "opus", timeout=timeout, input_text=input_text,
                        args=LEAN if lean else list(args),
                        cwd=h.NEUTRAL if lean else None)
