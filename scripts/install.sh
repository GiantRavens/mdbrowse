#!/bin/sh
# Set up mdb from this checkout, in phases that can be re-run.
#
#   sh scripts/install.sh                   preflight, install, verify
#   sh scripts/install.sh --plan            preflight manifest only; changes nothing
#   sh scripts/install.sh --uninstall-plan  what to remove or update, and how
#
#   --install-uv      fetch uv for this user if it is missing
#   --bin-dir DIR     where to link mdb and mdb-mcp (default ~/.local/bin)
#   --no-links        do not link anything
#   --no-verify       stop after installing
#
# Plain sh on purpose: it has to run before there is any Python to rely on.
# Nothing here uses `uv run`, which builds a .venv as a side effect.
set -u

root=$(cd "$(dirname "$0")/.." && pwd -P)
venv="$root/.venv"
py="$venv/bin/python"

plan_only=0; uninstall=0; install_uv=0; links=1; verify=1
bin_dir="$HOME/.local/bin"
while [ $# -gt 0 ]; do
    case "$1" in
        --plan) plan_only=1 ;;
        --uninstall-plan) uninstall=1 ;;
        --install-uv) install_uv=1 ;;
        --no-links) links=0 ;;
        --no-verify) verify=0 ;;
        --bin-dir) [ $# -ge 2 ] || { echo "install: --bin-dir needs a folder" >&2; exit 2; }
                   bin_dir=$2; shift ;;
        -h|--help) sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "install: unknown option $1" >&2; exit 2 ;;
    esac
    shift
done

os=$(uname -s); arch=$(uname -m)
case "$os" in
    Darwin) data="$HOME/Library/Application Support/mdbrowse"
            os_version=$(sw_vers -productVersion 2>/dev/null) ;;
    *)      data="${XDG_DATA_HOME:-$HOME/.local/share}/mdbrowse"
            os_version=$(uname -r) ;;
esac
[ -n "${MDBROWSE_HOME:-}" ] && data=$MDBROWSE_HOME
browsers=${MDB_BROWSERS_PATH:-${PLAYWRIGHT_BROWSERS_PATH:-$data/browsers}}
log="$data/install.jsonl"
intel_mac=0; [ "$os" = Darwin ] && [ "$arch" = x86_64 ] && intel_mac=1

find_uv() {
    command -v uv 2>/dev/null && return 0
    [ -x "$HOME/.local/bin/uv" ] && { echo "$HOME/.local/bin/uv"; return 0; }
    return 1
}
uv=$(find_uv) || uv=""

venv_python() {   # version of the venv's interpreter; empty if it cannot run
    [ -x "$py" ] && "$py" -c 'import sys; print("%d.%d.%d" % sys.version_info[:3])' 2>/dev/null
}
venv_usable() {
    [ -x "$py" ] && "$py" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null
}

manifest() {
    echo "preflight"
    echo "  system        $os $os_version, $arch"
    [ "$intel_mac" = 1 ] &&
        echo "  constraint    Intel macOS: cryptography<49, binary wheels only"
    if [ -n "$uv" ]; then echo "  uv            $uv ($("$uv" --version 2>/dev/null))"
    elif [ "$install_uv" = 1 ]; then echo "  uv            missing; will install for this user"
    else echo "  uv            MISSING"; fi
    if [ -d "$venv" ]; then
        if venv_usable; then echo "  python        $(venv_python) in $venv (reuse)"
        else echo "  python        $venv is partial or too old (will be set aside)"; fi
    else
        found=""
        [ -n "$uv" ] && found=$("$uv" python find --system --no-python-downloads '>=3.11' 2>/dev/null)
        echo "  python        ${found:-none 3.11+ found; uv will download 3.13}"
    fi
    if [ -n "${MDB_CHROMIUM:-}" ]; then echo "  browser       $MDB_CHROMIUM (yours; nothing to download)"
    elif ls -d "$browsers"/chromium-* >/dev/null 2>&1; then echo "  browser       present in $browsers"
    else echo "  browser       will download Chromium (about 350 MB) into $browsers"; fi
    if command -v brew >/dev/null 2>&1; then echo "  packages      Homebrew present (not used here)"
    else echo "  packages      no Homebrew (not needed)"; fi
    echo "  checkout      $root"
    if [ "$links" = 1 ]; then
        case ":$PATH:" in
            *":$bin_dir:"*) echo "  commands      $bin_dir (on PATH)" ;;
            *) echo "  commands      $bin_dir (NOT on PATH; add it to your shell profile)" ;;
        esac
    else echo "  commands      not linked"; fi
    echo "  record        $log"
}

if [ "$uninstall" = 1 ]; then
    echo "Nothing below is run for you."
    echo
    echo "update:"
    echo "  cd '$root' && git pull --ff-only && sh scripts/install.sh"
    echo
    echo "uninstall, safe to remove (all can be rebuilt):"
    for p in "$venv" "$root"/.venv.partial-* "$browsers"; do
        [ -e "$p" ] && echo "  $p"
    done
    for name in mdb mdb-mcp; do
        [ -L "$bin_dir/$name" ] &&
            [ "$(readlink "$bin_dir/$name")" = "$venv/bin/$name" ] && echo "  $bin_dir/$name"
    done
    echo "  $root   (the checkout, once you have no local changes in it)"
    echo
    echo "shared with other tools, check before removing:"
    [ -n "$uv" ] && echo "  uv: $uv" && echo "  uv's Pythons: $("$uv" python dir 2>/dev/null)"
    echo
    echo "your data, keep unless you mean it:"
    echo "  $data   (archive, watch history, logs)"
    echo "  $HOME/.mdb   (policy, daemon socket)"
    exit 0
fi

manifest
[ "$plan_only" = 1 ] && exit 0

mkdir -p "$data" || { echo "install: cannot write $data" >&2; exit 1; }

record() {   # phase event [recovery]
    printf '{"ts":"%s","phase":"%s","event":"%s","os":"%s","arch":"%s","recovery":"%s"}\n' \
        "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$1" "$2" "$os" "$arch" "${3:-}" >>"$log"
}

phase=""
# A kill leaves a "start" with no "finish" in the record; re-running resumes.
run_phase() {   # name, recovery text, command...
    phase=$1; recovery=$2; shift 2
    echo "==> $phase"
    record "$phase" start
    if "$@"; then record "$phase" finish; return 0; fi
    record "$phase" failure "$recovery"
    echo "install: $phase failed. $recovery" >&2
    exit 1
}
trap 'record "${phase:-preflight}" interrupted "re-run scripts/install.sh"; exit 130' INT TERM

phase_uv() {
    [ -n "$uv" ] && return 0
    [ "$install_uv" = 1 ] || return 1
    tmp=$(mktemp -d) || return 1
    curl -fsSL https://astral.sh/uv/install.sh -o "$tmp/uv-install.sh" &&
        UV_NO_MODIFY_PATH=1 sh "$tmp/uv-install.sh" &&
        uv=$(find_uv)
}

phase_venv() {
    venv_usable && return 0
    if [ -e "$venv" ]; then
        aside="$root/.venv.partial-$(date +%Y%m%d%H%M%S)"
        mv "$venv" "$aside" || return 1
        echo "  set aside the unusable .venv as $aside"
    fi
    if found=$("$uv" python find --system --no-python-downloads '>=3.11' 2>/dev/null); then
        "$uv" venv --python "$found" "$venv"
    else
        "$uv" venv --python 3.13 "$venv"
    fi
}

phase_deps() {
    # safe to repeat: uv installs only what is missing
    if [ "$intel_mac" = 1 ]; then
        "$uv" pip install --python "$py" --only-binary cryptography -e "$root"
    else
        "$uv" pip install --python "$py" -e "$root"
    fi
}

phase_browser() { "$venv/bin/mdb" --install-browser; }

phase_links() {
    mkdir -p "$bin_dir" || return 1
    for name in mdb mdb-mcp; do
        dest="$bin_dir/$name"
        if [ -L "$dest" ] && [ "$(readlink "$dest")" = "$venv/bin/$name" ]; then continue; fi
        if [ -e "$dest" ] || [ -L "$dest" ]; then
            echo "  left $dest alone: something else is already there"
            continue
        fi
        ln -s "$venv/bin/$name" "$dest" || return 1
        echo "  linked $dest"
    done
}

run_phase uv "Install uv (https://docs.astral.sh/uv/) or run: sh scripts/install.sh --install-uv" phase_uv
run_phase venv "Check disk space and network, then re-run." phase_venv
run_phase deps "Re-run; finished downloads are kept. A source build here means no wheel for $os $arch." phase_deps
run_phase browser "Re-run, or later: '$venv/bin/mdb' --install-browser" phase_browser
[ "$links" = 1 ] && run_phase links "Check that $bin_dir is writable, or use --no-links." phase_links
[ "$verify" = 1 ] || exit 0

echo "==> verify"
failed=0
check() {   # name, confidence, what a pass does and does not show, command...
    name=$1; conf=$2; shows=$3; shift 3
    record "verify-$name" start
    if out=$("$@" 2>&1); then
        record "verify-$name" finish
        printf '  %-8s ok    confidence %-7s %s\n' "$name" "$conf" "$shows"
    else
        record "verify-$name" failure "see output"
        printf '  %-8s FAIL  %s\n' "$name" "$shows"
        printf '%s\n' "$out" | tail -8 | sed 's/^/      /'
        failed=1
    fi
}
version=$(sed -n 's/^version = "\(.*\)"/\1/p' "$root/pyproject.toml")
check_version() { [ "$("$venv/bin/mdb" --version)" = "mdb $version" ]; }
check_capture() {
    MDBROWSE_DAEMON=off "$venv/bin/mdb" https://example.com --private --raw |
        grep -q 'Example Domain'
}
check version high "installed command matches pyproject $version" check_version
check selftest high "compiler output matches fixtures; says nothing about the browser" \
    "$venv/bin/mdb" --selftest
check capture medium "browser and network work, on one simple page" check_capture
check mcp medium "MCP server imports; no tool was called" "$py" -c 'import mdb.mcp'

if [ "$failed" = 1 ]; then
    echo "install: verification failed; fix the cause and re-run" >&2
    [ "$os" = Linux ] &&
        echo "  missing system libraries? sudo '$py' -m playwright install-deps chromium" >&2
    exit 1
fi
echo "mdb $version is ready: $venv/bin/mdb"
