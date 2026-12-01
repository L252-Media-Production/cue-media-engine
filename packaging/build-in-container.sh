#!/usr/bin/env bash
# Build the cue-media-engine .deb. Normally run inside an ubuntu:22.04 container by packaging/build-deb.sh: the oldest glibc
# (2.35) of the four targets (Debian 12/13, Ubuntu 22.04/24.04), so the bundled Python and the manylinux wheels run on all of them.
#
#   SRC=/src OUT=/out bash packaging/build-in-container.sh
#
# Environment:
#   SRC              the repository (default: the folder above this script); only read
#   OUT              where the .deb, the frozen requirements and the lintian report go (default: $SRC/dist/deb)
#   DEB_VERSION      overrides APP_VERSION from cpl/config.py; "-rcN" becomes "~rcN"
#   DEB_MAINTAINER   overrides the Maintainer field
#   SOURCE_DATE_EPOCH  file mtimes (default: the HEAD commit time)
#   LINT=1           also install and run lintian (report only: written next to the .deb, never fails the build)
#   STAGE_ONLY=1     assemble the tree into $STAGE_DIR and stop: no apt, no pip, no dpkg-deb (tests/test_deb_packaging.py;
#                    runs on macOS too, so keep this path bash 3.2 and BSD-tool friendly)
#   ARCH             amd64 or arm64 (STAGE_ONLY only; a real build asks dpkg)
#   PYTHON_TARBALL   a local copy of the pinned python-build-standalone tarball (packaging/python-standalone.json): used
#                    instead of downloading it; its SHA-256 is checked all the same. STAGE_ONLY stages python/ only when set.
#   PYTHON_PIN       another pin file instead of packaging/python-standalone.json (STAGE_ONLY only: tests with a fake tarball)
#   HOST_UID/HOST_GID  owner given to the output files (set by build-deb.sh)
set -euo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
SRC=${SRC:-$(cd "$HERE/.." && pwd)}
PKG=cue-media-engine
APP_REL=opt/cue-media-engine
SHARE_REL=usr/share/cue-media-engine
DOC_REL=usr/share/doc/cue-media-engine

die() { echo "build-deb: $*" >&2; exit 1; }
say() { echo "build-deb: $*"; }
g() { git -c safe.directory='*' -C "$SRC" "$@"; }

# ---------------------------------------------------------------- version
APP_VERSION=$(sed -nE 's/^APP_VERSION[[:space:]]*=[[:space:]]*"([^"]+)".*/\1/p' "$SRC/cpl/config.py" | head -n 1)
[ -n "$APP_VERSION" ] || die "APP_VERSION not found in cpl/config.py"
UPSTREAM_VERSION=${DEB_VERSION:-$APP_VERSION}
VERSION=$(printf '%s' "$UPSTREAM_VERSION" | sed -E 's/-rc([0-9]+)$/~rc\1/')
printf '%s' "$VERSION" | grep -Eq '^[0-9][A-Za-z0-9.+~-]*$' || die "not a valid package version: '$VERSION'"
MAINTAINER=${DEB_MAINTAINER:-L252 Media Production <support@cuemestage.com>}

# ---------------------------------------------------------------- target
PIN=$HERE/python-standalone.json
if [ "${STAGE_ONLY:-}" = 1 ]; then
    PIN=${PYTHON_PIN:-$PIN}
    if [ -z "${ARCH:-}" ]; then
        case "$(uname -m)" in x86_64|amd64) ARCH=amd64 ;; aarch64|arm64) ARCH=arm64 ;; *) ARCH=$(uname -m) ;; esac
    fi
    [ -n "${STAGE_DIR:-}" ] || die "STAGE_ONLY=1 needs STAGE_DIR"
else
    # read, not sourced: /etc/os-release sets VERSION, which is this script's package version
    OS=$(sed -nE 's/^(ID|VERSION_ID)="?([^"]*)"?$/\1=\2/p' /etc/os-release 2>/dev/null | LC_ALL=C sort | tr '\n' ' ')
    [ "$OS" = "ID=ubuntu VERSION_ID=22.04 " ] \
        || die "run this inside an ubuntu:22.04 container (packaging/build-deb.sh), or use STAGE_ONLY=1"
    export DEBIAN_FRONTEND=noninteractive
    say "installing build tools"
    apt-get update -qq
    # shellcheck disable=SC2046
    apt-get install -y -qq --no-install-recommends ca-certificates curl dpkg-dev git xz-utils \
        $( [ "${LINT:-}" = 1 ] && echo lintian ) >/dev/null
    ARCH=$(dpkg --print-architecture)
fi
case "$ARCH" in amd64|arm64) ;; *) die "architecture must be amd64 or arm64 (got '$ARCH')" ;; esac
UNIT_DIR=lib/systemd/system                 # read by systemd on all four targets (packaging/README.md)

# ---------------------------------------------------------------- the pinned Python (packaging/python-standalone.json)
[ -f "$PIN" ] || die "pin file $PIN is missing"
pin_key() { sed -nE "s/^[[:space:]]*\"$1\":[[:space:]]*\"([^\"]*)\".*/\1/p" "$PIN" | head -n 1; }
PBS_RELEASE=$(pin_key release)
PYFULL=$(pin_key python)
PYARCH_LINE=$(grep -E "^[[:space:]]*\"$ARCH\":[[:space:]]*\{" "$PIN" | head -n 1 || true)
PBS_NAME=$(printf '%s' "$PYARCH_LINE" | sed -nE 's/.*"name":[[:space:]]*"([^"]+)".*/\1/p')
PBS_SHA=$(printf '%s' "$PYARCH_LINE" | sed -nE 's/.*"sha256":[[:space:]]*"([^"]+)".*/\1/p')
printf '%s' "$PBS_RELEASE" | grep -Eq '^[0-9]{8}$' || die "$PIN: release must be a python-build-standalone tag (YYYYMMDD)"
printf '%s' "$PYFULL" | grep -Eq '^3\.12\.[0-9]+$' || die "$PIN: python must be 3.12.N (got '$PYFULL')"
printf '%s' "$PBS_SHA" | grep -Eq '^[0-9a-f]{64}$' || die "$PIN: no valid sha256 for $ARCH"
case "$ARCH" in amd64) PBS_CPU=x86_64 ;; arm64) PBS_CPU=aarch64 ;; esac
[ "$PBS_NAME" = "cpython-$PYFULL+$PBS_RELEASE-$PBS_CPU-unknown-linux-gnu-install_only_stripped.tar.gz" ] \
    || die "$PIN: unexpected file name for $ARCH: '$PBS_NAME'"
PY=${PYFULL%.*}                                     # 3.12
PBS_URL="https://github.com/astral-sh/python-build-standalone/releases/download/$PBS_RELEASE/$(printf '%s' "$PBS_NAME" | sed 's/+/%2B/g')"
sha256_of() {
    if command -v sha256sum >/dev/null; then sha256sum "$1" | cut -d' ' -f1; else shasum -a 256 "$1" | cut -d' ' -f1; fi
}

if [ -z "${SOURCE_DATE_EPOCH:-}" ]; then
    SOURCE_DATE_EPOCH=$(g log -1 --format=%ct)
fi
export SOURCE_DATE_EPOCH

STAGE=${STAGE_DIR:-$(mktemp -d)/root}
[ ! -e "$STAGE" ] || [ -z "$(ls -A "$STAGE" 2>/dev/null)" ] || die "STAGE_DIR $STAGE is not empty"
mkdir -p "$STAGE"
say "version $VERSION (APP_VERSION $APP_VERSION), $ARCH, python $PYFULL (python-build-standalone $PBS_RELEASE)"

# ---------------------------------------------------------------- the tree (tracked files only)
if [ -n "$(g status --porcelain --untracked-files=no -- player.py requirements.txt cpl static 2>/dev/null)" ]; then
    say "WARNING: player.py / requirements.txt / cpl / static have uncommitted changes; the working copy is packaged"
fi
mkdir -p "$STAGE/$APP_REL"
n=0
while IFS= read -r -d '' f; do
    case "$f" in
        *__pycache__*|*.pyc|*.key|.venv*) continue ;;
    esac
    mkdir -p "$STAGE/$APP_REL/$(dirname "$f")"
    cp "$SRC/$f" "$STAGE/$APP_REL/$f"
    n=$((n + 1))
done < <(g ls-files -z -- player.py requirements.txt cpl static)
[ "$n" -gt 0 ] || die "git ls-files found nothing to package"
printf '%s\n' "$UPSTREAM_VERSION" > "$STAGE/$APP_REL/VERSION"

mkdir -p "$STAGE/$DOC_REL"
cp "$SRC/LICENSE" "$STAGE/$DOC_REL/copyright"
cp "$SRC/NOTICE" "$STAGE/$DOC_REL/NOTICE"
cp "$SRC/README.md" "$STAGE/$DOC_REL/README.md"
cp "$PIN" "$STAGE/$DOC_REL/python-standalone.json"
CHDATE=$(LC_ALL=C date -u -d "@$SOURCE_DATE_EPOCH" '+%a, %d %b %Y %H:%M:%S +0000' 2>/dev/null \
         || LC_ALL=C date -u -r "$SOURCE_DATE_EPOCH" '+%a, %d %b %Y %H:%M:%S +0000')
printf '%s (%s) unstable; urgency=medium\n\n  * Cue Media Engine %s.\n    See CHANGELOG.md in the source repository.\n\n -- %s  %s\n' \
    "$PKG" "$VERSION" "$UPSTREAM_VERSION" "$MAINTAINER" "$CHDATE" | gzip -n -9 > "$STAGE/$DOC_REL/changelog.gz"

mkdir -p "$STAGE/$UNIT_DIR" "$STAGE/etc/default" "$STAGE/usr/share/lintian/overrides"
cp "$HERE/cue-media-engine.service" "$STAGE/$UNIT_DIR/cue-media-engine.service"
cp "$HERE/default" "$STAGE/etc/default/cue-media-engine"
cp "$HERE/lintian-overrides" "$STAGE/usr/share/lintian/overrides/$PKG"

mkdir -p "$STAGE/DEBIAN"
for s in postinst prerm postrm config templates; do cp "$HERE/$s" "$STAGE/DEBIAN/$s"; done
printf '/etc/default/cue-media-engine\n' > "$STAGE/DEBIAN/conffiles"

# ---------------------------------------------------------------- bundled Python: /opt/cue-media-engine/python
PYD="$STAGE/$APP_REL/python"
PYLIB="$PYD/lib/python$PY"
STAGED_PYTHON=
if [ "${STAGE_ONLY:-}" != 1 ] || [ -n "${PYTHON_TARBALL:-}" ]; then
    TB=${PYTHON_TARBALL:-}
    if [ -z "$TB" ]; then
        TB="$(mktemp -d)/$PBS_NAME"
        say "downloading $PBS_URL"
        curl -fsSL --proto '=https' --retry 3 -o "$TB" "$PBS_URL" || die "download of $PBS_NAME failed"
    fi
    [ -f "$TB" ] || die "PYTHON_TARBALL $TB does not exist"
    got=$(sha256_of "$TB")
    [ "$got" = "$PBS_SHA" ] || die "SHA-256 mismatch for $PBS_NAME: got $got, pinned $PBS_SHA ($PIN). Refusing to build."
    tar -xzf "$TB" --no-same-owner -C "$STAGE/$APP_REL" || die "cannot unpack $TB"
    [ -f "$PYD/bin/python$PY" ] || die "$TB has no python/bin/python$PY"
    # Not needed by the player and never imported by it (packaging/README.md, "The bundled Python"): Tk/IDLE, pip in the base
    # interpreter (each venv gets its own from ensurepip), the 2to3/pydoc launchers, the C headers and libpython (the interpreter is linked statically),
    # test suites and bytecode (compiled again below, after the build has used the interpreter).
    rm -rf "$PYLIB/idlelib" "$PYLIB/tkinter" "$PYLIB/turtledemo" "$PYLIB"/lib-dynload/_tkinter.* \
        "$PYD"/lib/libtcl* "$PYD"/lib/tcl[0-9]* "$PYD"/lib/tk[0-9]* "$PYD"/lib/itcl[0-9]* "$PYD"/lib/thread[0-9]* \
        "$PYLIB/site-packages/pip" "$PYLIB"/site-packages/pip-*.dist-info "$PYD"/bin/pip* "$PYD"/bin/idle3* "$PYD"/bin/2to3* "$PYD"/bin/pydoc3* \
        "$PYD"/lib/libpython* "$PYD/lib/pkgconfig" "$PYD/include" "$PYD"/bin/python3*-config
    find "$PYD" -depth -type d \( -name __pycache__ -o -name test -o -name tests \) -exec rm -rf {} +
    STAGED_PYTHON=1
fi
PYBIN="$PYD/bin/python3"

# ---------------------------------------------------------------- wheelhouse (real build only)
if [ "${STAGE_ONLY:-}" != 1 ]; then
    export PYTHONDONTWRITEBYTECODE=1                    # the build runs the staged interpreter: no stray __pycache__ in it
    have=$("$PYBIN" -c 'import sys; print("%d.%d.%d" % sys.version_info[:3])')
    [ "$have" = "$PYFULL" ] || die "the bundled interpreter says $have, pinned $PYFULL"
    say "checking that every packaged .py compiles with python $PYFULL"
    "$PYBIN" - "$STAGE/$APP_REL" <<'PY' || die "the code does not compile with the bundled python (above); the package would not run"
import pathlib, sys
bad = 0
for p in sorted(q for q in pathlib.Path(sys.argv[1]).rglob("*.py") if "python" not in q.relative_to(sys.argv[1]).parts[:1]):
    try:
        compile(p.read_bytes(), str(p), "exec", dont_inherit=True)
    except SyntaxError as e:
        print("  %s:%s: %s" % (p, e.lineno, e.msg), file=sys.stderr)
        bad = 1
sys.exit(bad)
PY
    WH="$STAGE/$SHARE_REL/wheels"
    mkdir -p "$WH"
    BV=$(mktemp -d)
    "$PYBIN" -m venv "$BV/dl"
    say "downloading wheels (binary only) for python $PYFULL / $ARCH"
    if ! "$BV/dl/bin/pip" download --disable-pip-version-check --no-cache-dir --only-binary=:all: \
            -r "$SRC/requirements.txt" -d "$WH"; then
        die "a binary wheel is missing for python $PYFULL on $ARCH: see the pip output above. No sdist builds are allowed."
    fi
    say "test install from the wheelhouse alone (--no-index)"
    "$PYBIN" -m venv "$BV/t"
    "$BV/t/bin/pip" install --disable-pip-version-check --no-cache-dir --no-index --find-links "$WH" -r "$SRC/requirements.txt" >/dev/null \
        || die "the wheelhouse does not install offline"
    "$BV/t/bin/pip" freeze --disable-pip-version-check | LC_ALL=C sort > "$STAGE/$SHARE_REL/requirements.frozen.txt"
    "$BV/t/bin/pip" check >/dev/null || die "pip check failed for the installed wheelhouse"
    # the player's own imports, with the dummy SDL driver
    SDL_AUDIODRIVER=dummy PYGAME_HIDE_SUPPORT_PROMPT=1 "$BV/t/bin/python" -c 'import pygame, pythonosc, aiohttp, numpy, scipy, yt_dlp' \
        || die "the installed wheelhouse cannot import the player's packages"
    rm -rf "$BV"
    say "wheelhouse: $(du -sh "$WH" | cut -f1), $(ls "$WH" | wc -l | tr -d ' ') wheels"
    # bytecode for the read-only stdlib: hash-based, so it stays valid whatever the file times are (and the build is repeatable)
    find "$PYD" -depth -type d -name __pycache__ -exec rm -rf {} +
    "$PYBIN" -m compileall -q -j 0 --invalidation-mode unchecked-hash "$PYLIB" >/dev/null || die "compiling the bundled stdlib failed"
    say "bundled python: $(du -sh "$PYD" | cut -f1)"
fi

# ---------------------------------------------------------------- modes, mtimes, control
find "$STAGE" -type d -exec chmod 0755 {} +
find "$STAGE" -type f -exec chmod 0644 {} +
chmod 0755 "$STAGE/DEBIAN/postinst" "$STAGE/DEBIAN/prerm" "$STAGE/DEBIAN/postrm" "$STAGE/DEBIAN/config"     # templates stays 0644
if [ -n "$STAGED_PYTHON" ]; then
    find "$PYD/bin" -type f -exec chmod 0755 {} +                 # the interpreter and its #! scripts (symlinks are left alone)
fi

SIZE=$(du -sk --exclude=DEBIAN "$STAGE" 2>/dev/null | cut -f1 || true)
if [ -z "$SIZE" ]; then                                    # BSD du has no --exclude
    SIZE=$(( $(du -sk "$STAGE" | cut -f1) - $(du -sk "$STAGE/DEBIAN" | cut -f1) ))
fi
sed -e "s|@VERSION@|$VERSION|" -e "s|@ARCH@|$ARCH|" -e "s|@MAINTAINER@|$MAINTAINER|" \
    -e "s|@INSTALLED_SIZE@|$SIZE|" -e "s|@PYTHON@|$PYFULL|" "$HERE/control.in" > "$STAGE/DEBIAN/control"
chmod 0644 "$STAGE/DEBIAN/control" "$STAGE/DEBIAN/conffiles"
! grep -q '@[A-Z_]*@' "$STAGE/DEBIAN/control" || die "unreplaced placeholder in DEBIAN/control"

if touch -h -d "@$SOURCE_DATE_EPOCH" "$STAGE" 2>/dev/null; then
    find "$STAGE" -exec touch -h -d "@$SOURCE_DATE_EPOCH" {} +
else
    T=$(TZ=UTC date -r "$SOURCE_DATE_EPOCH" '+%Y%m%d%H%M.%S')
    find "$STAGE" -exec env TZ=UTC touch -h -t "$T" {} +
fi

if [ "${STAGE_ONLY:-}" = 1 ]; then
    say "staged into $STAGE (STAGE_ONLY: no wheelhouse, no .deb$( [ -n "$STAGED_PYTHON" ] || echo ', no python/'))"
    exit 0
fi

# ---------------------------------------------------------------- .deb
OUT=${OUT:-$SRC/dist/deb}
mkdir -p "$OUT"
BASE="${PKG}_${VERSION}_${ARCH}"
DEB="$OUT/$BASE.deb"
dpkg-deb --root-owner-group -Zxz --build "$STAGE" "$DEB" >/dev/null
cp "$STAGE/$SHARE_REL/requirements.frozen.txt" "$OUT/$BASE.requirements.frozen.txt"
say "built $DEB ($(du -h "$DEB" | cut -f1), Installed-Size $SIZE KiB)"

if [ "${LINT:-}" = 1 ]; then
    say "lintian (report only)"
    lintian --tag-display-limit 0 --info "$DEB" > "$OUT/$BASE.lintian.txt" 2>&1 || true
    cat "$OUT/$BASE.lintian.txt"
    grep -c '^E:' "$OUT/$BASE.lintian.txt" | sed 's/^/build-deb: lintian errors: /' || true
fi

if [ -n "${HOST_UID:-}" ]; then
    chown "$HOST_UID:${HOST_GID:-$HOST_UID}" "$OUT" "$OUT/$BASE".* 2>/dev/null || true
fi
