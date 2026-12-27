#!/bin/bash
# Screen control sidecar setup: Freefall (github.com/walidboulanouar/freefall, MIT) pinned at a tag,
# in data/vendor/freefall (gitignored), its own venv, the headless client built with the Command Line
# Tools and signed with a stable identity (macOS permissions survive rebuilds). Idempotent.
#
#   scripts/screen_setup.sh            clone or check out the pin, apply the patch, venv, build, sign
#   SCREEN_SIGN_ID="Amadeus Dev"       signing identity (default "Amadeus Dev"; "-" = ad hoc)
#
# The patch scripts/freefall-amadeus.patch adds the Amadeus hook (study lock pre-check of every
# command line, confirmations routed to the Amadeus confirm card, click points for state events).
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TAG="v0.2.0"
COMMIT="e92774592e0f7502c630040acdf3fe2df6da1872"
REPO="https://github.com/walidboulanouar/freefall.git"
DIR="$ROOT/data/vendor/freefall"
PATCH="$ROOT/scripts/freefall-amadeus.patch"
SIGN_ID="${SCREEN_SIGN_ID:-Amadeus Dev}"

mkdir -p "$ROOT/data/vendor"
if [ ! -d "$DIR/.git" ]; then
  echo "==> clone $REPO at $TAG"
  git clone --depth 1 --branch "$TAG" "$REPO" "$DIR"
fi
cd "$DIR"
HEAD="$(git rev-parse HEAD)"
if [ "$HEAD" != "$COMMIT" ]; then
  echo "==> check out $TAG"
  git fetch --depth 1 origin "refs/tags/$TAG:refs/tags/$TAG"
  git checkout -q "$COMMIT"
fi

echo "==> patch"
if git apply --reverse --check "$PATCH" 2>/dev/null; then
  echo "    already applied"
else
  git apply "$PATCH"
  echo "    applied"
fi

echo "==> venv (Python 3.12, exact pins from pyproject)"
[ -x .venv/bin/python ] || uv venv --python 3.12 .venv
uv pip install --quiet --python .venv/bin/python -e .

echo "==> headless client (swift build -c release --product freefall-client)"
(cd app && swift build -c release --product freefall-client)
BIN="$(cd app && swift build -c release --show-bin-path)"
mkdir -p app/build
cp "$BIN/freefall-client" app/build/freefall-client
codesign --force --options runtime --identifier com.kimi.amadeus.screen-client --sign "$SIGN_ID" \
  app/build/freefall-client
codesign --verify --strict app/build/freefall-client
echo "==> done: $DIR/app/build/freefall-client"
echo "    permissions check: $DIR/app/build/freefall-client doctor"
