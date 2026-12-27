#!/bin/bash
# Builds the standalone Anagno (AMA-143), for Macs without this repository, uv or developer tools:
#   macapp/build-anagno/Anagno.app                    the shell, a Python 3.11 with its packages, the core, its pages, defaults
#   macapp/build-anagno/Anagno-<version>-arm64.dmg    the app and a link to /Applications
#
#   ./scripts/package-anagno-dmg.sh                                         ad-hoc signature
#   ANAGNO_SIGN_ID="Developer ID Application: ..." ./scripts/package-anagno-dmg.sh
#                                                                           signature with a secure timestamp, ready for notarytool
#   ANAGNO_VERSION=1.2.0      version (default: the one in Info.plist)
#   ANAGNO_PYTHON_HOME=/path  a python-build-standalone 3.11 for arm64 (default: the one uv installed)
#   SKIP_DMG=1                only the app
#
# Only files git tracks are copied from core/ and ui/, as they are in the working tree. Never launches or installs the app.
set -euo pipefail
cd "$(dirname "$0")/.."
MACAPP="$PWD"
REPO="$(cd .. && pwd)"
OUT="$MACAPP/build-anagno"
APP="$OUT/Anagno.app"
RES="$APP/Contents/Resources"
PY_SRC="${ANAGNO_PYTHON_HOME:-$HOME/.local/share/uv/python/cpython-3.11.18-macos-aarch64-none}"
VERSION="${ANAGNO_VERSION:-$(/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' Info.plist)}"
SIGN_ID="${ANAGNO_SIGN_ID:--}"
DMG="$OUT/Anagno-$VERSION-arm64.dmg"
MIN_OS=14.0
step() { echo "==> $*"; }
die() { echo "error: $*" >&2; exit 1; }
[ -x "$PY_SRC/bin/python3.11" ] || die "no Python 3.11 in $PY_SRC (uv python install 3.11)"
command -v uv >/dev/null || die "uv is needed to build (not to run) the app"

step "app shell"
APP_VERSION="$VERSION" BRAND=anagno ./build.sh

step "Python runtime"
PY="$RES/python"
SITE="$PY/lib/python3.11/site-packages"
mkdir -p "$PY/bin" "$PY/lib"
cp "$PY_SRC/bin/python3.11" "$PY/bin/python3.11"   # statically linked: needs no libpython
ln -s python3.11 "$PY/bin/python3"
# the standard library without its tests, Tk, installers and build files
rsync -a --exclude='__pycache__' --exclude='/site-packages/*' --exclude='/test' --exclude='tests' --exclude='/idlelib' --exclude='/turtledemo' \
  --exclude='/tkinter' --exclude='/turtle.py' --exclude='/lib2to3' --exclude='/ensurepip' --exclude='/config-3.11-darwin' \
  --exclude='_tkinter*' --exclude='/EXTERNALLY-MANAGED' "$PY_SRC/lib/python3.11/" "$PY/lib/python3.11/"
# sysconfig data records where uv put this Python
perl -pi -e 'BEGIN { $from = quotemeta shift } s/$from/\/install/g' "$PY_SRC" "$PY"/lib/python3.11/_sysconfigdata__*.py

step "Python packages"
MACOSX_DEPLOYMENT_TARGET=$MIN_OS uv pip install --quiet --no-config --python "$PY/bin/python3.11" --target "$SITE" --python-platform aarch64-apple-darwin \
  --only-binary :all: --require-hashes --no-deps --link-mode copy -r scripts/anagno-requirements.txt
rm -rf "$SITE/bin" "$SITE/.lock"                   # console scripts name the build folder in their first line
find "$SITE" -depth -type d \( -name tests -o -name __pycache__ \) -exec rm -rf {} +
# Resources itself goes on the module path, relative to this file: `import core` works wherever the app is
printf '../../../..\n' > "$SITE/anagno.pth"

step "core, pages, defaults"
copy_tracked() {   # SRC_DIR DEST_DIR
  local extra
  extra="$(git -C "$REPO" ls-files --others --exclude-standard -- "$1")"
  [ -z "$extra" ] || printf '   warning: not tracked by git, left out: %s\n' $extra
  mkdir -p "$2"
  git -C "$REPO" ls-files -z -- "$1" | (cd "$REPO" && while IFS= read -r -d '' f; do [ -f "$f" ] && printf '%s\0' "${f#"$1"/}"; done) |
    rsync -a --from0 --files-from=- "$REPO/$1/" "$2/"
}
copy_tracked core "$RES/core"
copy_tracked ui "$RES/webui"
"$PY/bin/python3" -P -s -B scripts/anagno-config.py "$REPO" "$RES/defaults"
cp "$RES/defaults/blocklist.yaml" "$RES/blocklist.yaml"

step "native helpers"
# built here: a user's Mac has no swiftc. The core looks them up by the hash of their source (core/screen_read.py).
mkdir -p "$RES/core/native/bin"
"$PY/bin/python3" -P -s -B - <<'PY' | while IFS=$'\t' read -r src name; do
from core.screen_read import Helper
from core.select_ask import RegionHelper
for h in (Helper("."), RegionHelper(".")):
    print(h.source, h.target().name, sep="\t")
PY
  (cd "$(dirname "$src")" && swiftc -O -target "arm64-apple-macos$MIN_OS" -module-cache-path "$OUT/obj/modcache" -o "bin/$name" "$(basename "$src")")
done
[ "$(find "$RES/core/native/bin" -type f | wc -l)" -eq 2 ] || die "native helpers not built"

step "bytecode"
# compiled now, without the build folder in it and never checked against file times: nothing is written into the app later
"$PY/bin/python3" -P -s -B -m compileall -q -j 0 -s "$RES" --invalidation-mode unchecked-hash "$PY/lib/python3.11" "$RES/core"

step "clean"
find "$APP" \( -name .DS_Store -o -name '*.bak*' -o -name '*.orig' \) -delete
chmod -R u+rwX,go+rX,go-w "$APP"
xattr -cr "$APP"

step "check contents"
bad=0
flag() { [ -z "$2" ] || { printf 'error: %s:\n%s\n' "$1" "$(head -5 <<<"$2")" >&2; bad=1; }; }
flag "private or development files" "$(cd "$APP" && find . \( -name '*.bak*' -o -name '.env*' -o -name .git -o -name '*.log' -o -name '*.zip' -o -name '*.jsonl' \
  -o -name persona -o -name integrations -o -name 'hub-token' -o -path '*/data/state*' -o -path './Contents/Resources/data*' -o -iname '*ham''merspoon*' \) \
  -not -path '*/site-packages/*' -print)"
flag "links that leave the app" "$(cd "$APP" && find . -type l | while IFS= read -r l; do
  t="$(readlink "$l")"; case "$t" in (/*|*..*) echo "$l -> $t";; esac; [ -e "$l" ] || echo "$l is broken"; done)"
flag "this Mac's paths" "$(LC_ALL=C grep -rlaF -e "$HOME/" -e "$REPO" -e "$PY_SRC" "$APP" || true)"
flag "keys" "$(LC_ALL=C grep -rlaE 'sk-ant-[A-Za-z0-9_-]{20,}|sk-or-v1-[0-9a-f]{20,}|AIza[0-9A-Za-z_-]{35}|-----BEGIN [A-Z ]*PRIVATE KEY-----[^"'"'"']{0,3}[A-Za-z0-9+/]{40}' "$APP" || true)"
macho() { find "$1" -type f -size +3c -print0 | perl -0ne 'chomp; open(F, "<:raw", $_) or next; read(F, $m, 4); print "$_\0" if $m =~ /^(\xcf\xfa\xed\xfe|\xce\xfa\xed\xfe|\xca\xfe\xba\xbe|\xca\xfe\xba\xbf)$/'; }
flag "libraries from outside the system and the app" "$(macho "$APP" | xargs -0 otool -L | grep -E '^[[:space:]]' | grep -vE '^[[:space:]]+(/usr/lib/|/System/|@loader_path|@rpath|@executable_path|/DLC/)' || true)"
[ "$bad" = 0 ] || die "the app is not clean"

step "codesign ($([ "$SIGN_ID" = - ] && echo ad-hoc || echo "$SIGN_ID"))"
STAMP=--timestamp=none
case "$SIGN_ID" in "Developer ID"*) STAMP=--timestamp ;; esac
sign() { codesign --force --options runtime "$STAMP" --sign "$SIGN_ID" "$@"; }
# inside out: libraries, helpers, Python, then the app, whose seal covers all of them
macho "$RES" > "$OUT/obj/macho.list"
echo "   $(tr -cd '\0' < "$OUT/obj/macho.list" | wc -c | tr -d ' ') nested binaries"
xargs -0 -n 40 codesign --force --options runtime "$STAMP" --sign "$SIGN_ID" --prefix com.kimi.anagno. < "$OUT/obj/macho.list" 2>"$OUT/obj/codesign.log" ||
  { tail -5 "$OUT/obj/codesign.log" >&2; die "codesign failed"; }
sign --identifier com.kimi.anagno.python --entitlements Anagno-python.entitlements "$PY/bin/python3.11"
sign --identifier com.kimi.anagno --entitlements Anagno.entitlements "$APP"
xargs -0 -n 40 codesign --verify --strict < "$OUT/obj/macho.list"
codesign --verify --strict --verbose=1 "$APP"

if [ "${SKIP_DMG:-0}" != 1 ]; then
  step "disk image"
  STAGE="$OUT/obj/dmg"
  rm -rf "$STAGE" "$DMG"
  mkdir -p "$STAGE"
  cp -Rc "$APP" "$STAGE/" 2>/dev/null || ditto "$APP" "$STAGE/Anagno.app"
  ln -s /Applications "$STAGE/Applications"
  hdiutil create -quiet -volname Anagno -srcfolder "$STAGE" -fs APFS -format UDZO -ov "$DMG"
  rm -rf "$STAGE"
  [ "$SIGN_ID" = - ] || codesign --force "$STAMP" --sign "$SIGN_ID" "$DMG"
  hdiutil verify -quiet "$DMG"
fi
step "done"
du -sh "$APP" "$([ "${SKIP_DMG:-0}" = 1 ] && echo "$APP/Contents/MacOS" || echo "$DMG")"
