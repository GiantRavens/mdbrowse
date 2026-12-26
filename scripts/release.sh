#!/usr/bin/env bash
# Publish the version in pyproject.toml: gate, push, tag, GitHub release,
# Homebrew tap bump. Pushing code alone never reaches `brew install` users,
# who build from the tagged tarball the formula pins.
#
# First, commit the release itself: the version in pyproject.toml and
# src/mdb/__init__.py, and a CHANGELOG.md heading naming it. Then:
#
#   scripts/release.sh --dry-run   say what would happen; change nothing
#   scripts/release.sh             do it
#
#   --include-tap-edits   commit uncommitted formula edits with the bump
#
# The order is the point: nothing leaves this machine until the gate is green.
# Every step is skipped if already done, so a failed run can be run again.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
dry_run=false
tap_edits=false
for arg in "$@"; do
    case "$arg" in
        --dry-run) dry_run=true ;;
        --include-tap-edits) tap_edits=true ;;
        *) echo "release: unknown option $arg" >&2; exit 2 ;;
    esac
done

repo=GiantRavens/mdbrowse
problems=0
stop() {   # a reason not to release; a dry run lists them all
    if $dry_run; then echo "WOULD STOP: $*"; problems=$((problems + 1))
    else echo "release: $*" >&2; exit 1; fi
}
run() { if $dry_run; then echo "DRY-RUN: $*"; else "$@"; fi; }

version=$(sed -n 's/^version = "\(.*\)"/\1/p' pyproject.toml)
tag="v$version"
url="https://github.com/$repo/archive/refs/tags/$tag.tar.gz"
head=$(git rev-parse HEAD)
echo "release mdbrowse $version"

# --- preflight --------------------------------------------------------------
grep -qx "__version__ = \"$version\"" src/mdb/__init__.py ||
    stop "src/mdb/__init__.py does not say $version"
if [ -f uv.lock ]; then
    locked=$(awk '/^name = "mdb"$/ { getline; gsub(/^version = "|"$/, ""); print; exit }' uv.lock)
    [ "$locked" = "$version" ] || stop "uv.lock says ${locked:-nothing}, not $version (run uv lock)"
fi
[ -z "$(git status --porcelain)" ] || stop "working tree not clean; commit first"
[ "$(git branch --show-current)" = main ] || stop "releases are cut from main only"
command -v gh >/dev/null || stop "the gh command is required"

# this version's CHANGELOG section, without its heading: the release notes
notes=$(awk -v v="$version" '
    /^## / { if (found) exit
             n = split($0, w, /[ :]+/)
             for (i = 2; i <= n; i++) if (w[i] == v) { found = 1; next } }
    found' CHANGELOG.md)
[ -n "$(printf '%s' "$notes" | tr -d '[:space:]')" ] ||
    stop "CHANGELOG.md has no section for $version (relnote cut writes one)"

git fetch --quiet origin main || stop "cannot reach origin"
git merge-base --is-ancestor origin/main HEAD ||
    stop "origin/main has commits that are not here; pull first"

# public repo: every outgoing commit is the maintainer's, with no AI trailers
me="$(git config user.name) <$(git config user.email)>"
others=$(git log origin/main..HEAD --format='%an <%ae>' | grep -vxF "$me" || true)
[ -z "$others" ] || stop "outgoing commits by another author: $(echo "$others" | sort -u)"
if git log origin/main..HEAD --format=%B |
        grep -qiE '^(co-authored-by|claude-session):|generated with'; then
    stop "an outgoing commit message carries an AI attribution line"
fi

for ref in "$(git rev-parse -q --verify "refs/tags/$tag^{commit}" || true)" \
           "$(git ls-remote origin "refs/tags/$tag^{}" | cut -f1)"; do
    if [ -n "$ref" ] && [ "$ref" != "$head" ]; then
        stop "tag $tag already exists on another commit; bump the version"
        break
    fi
done

# --- the tap checkout --------------------------------------------------------
tap=${RELEASE_TAP_DIR:-}
if [ -z "$tap" ] && command -v brew >/dev/null; then
    tap="$(brew --repository)/Library/Taps/giantravens/homebrew-tap"
fi
formula="$tap/Formula/mdbrowse.rb"
if [ ! -f "$formula" ]; then
    stop "no tap checkout with Formula/mdbrowse.rb (set RELEASE_TAP_DIR)"
elif [ -n "$(git -C "$tap" status --porcelain)" ]; then
    if ! $tap_edits; then
        git -C "$tap" status --short
        stop "the tap has uncommitted changes; settle them, or pass --include-tap-edits"
    elif [ -n "$(git -C "$tap" status --porcelain | grep -v ' Formula/mdbrowse.rb$' || true)" ]; then
        stop "the tap has changes outside Formula/mdbrowse.rb"
    fi
fi

last=$(git describe --tags --abbrev=0 --match 'v*' --exclude "$tag" 2>/dev/null || true)
if [ -n "$last" ] && git diff "$last" HEAD -- pyproject.toml | grep -qE '^[+-] +"'; then
    echo "NOTE: dependencies changed since $last. The formula pins each one:"
    echo "      run 'brew update-python-resources mdbrowse' and test it after this."
fi

# --- the gate, before anything leaves this machine ----------------------------
gate=${RELEASE_GATE:-".venv/bin/python tests/checkin.py"}
keep_awake=""
command -v caffeinate >/dev/null && keep_awake="caffeinate -dims"
if $dry_run; then
    echo "DRY-RUN: gate: $gate"
else
    echo "running the gate..."
    # STRICT: a wedged live sweep must fail a release, not pass on fixtures
    MDB_CHECKIN_STRICT=1 $keep_awake $gate || { echo "release: gate failed; nothing was pushed" >&2; exit 1; }
    [ -z "$(git status --porcelain)" ] || stop "the gate changed the working tree"
fi

# --- push, tag, GitHub release ----------------------------------------------
run git push origin main
git rev-parse -q --verify "refs/tags/$tag" >/dev/null ||
    run git tag -a "$tag" -m "mdbrowse $version"
run git push origin "$tag"
if gh release view "$tag" --repo "$repo" >/dev/null 2>&1; then
    echo "GitHub release $tag exists"
else
    run gh release create "$tag" --repo "$repo" --title "mdbrowse $version" --notes "$notes"
fi

# --- checksum and formula ----------------------------------------------------
if $dry_run; then
    echo "DRY-RUN: checksum $url"
    echo "DRY-RUN: set url and sha256 in $formula, commit, push"
    [ "$problems" = 0 ] || { echo "$problems reason(s) to stop"; exit 1; }
    exit 0
fi
tarball=$(mktemp)
curl -fsSL --retry 5 --retry-delay 3 -o "$tarball" "$url" ||
    { echo "release: could not fetch $url; run again" >&2; exit 1; }
sha=$(shasum -a 256 "$tarball" | cut -d' ' -f1)

$tap_edits || git -C "$tap" pull --ff-only --quiet
# Only the formula's own url and sha256 (two-space indent). Every resource has
# its own pair, indented further, which must not change.
URL="$url" SHA="$sha" perl -pi -e \
    's/^  url ".*"/  url "$ENV{URL}"/; s/^  sha256 ".*"/  sha256 "$ENV{SHA}"/' "$formula"
if [ -n "$(git -C "$tap" status --porcelain)" ]; then
    git -C "$tap" commit --quiet -m "mdbrowse $version" -- Formula/mdbrowse.rb
fi
git -C "$tap" push --quiet

echo "released mdbrowse $version"
echo "update with: brew update && brew upgrade mdbrowse"
