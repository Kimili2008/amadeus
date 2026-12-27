#!/bin/bash
# Regenerates Resources/AppIcon.icns from Resources/icon-src/astar-icon.png (needs python3 + Pillow, sips-free).
#   ./scripts/make-appicon.sh [source.png]
set -euo pipefail
cd "$(dirname "$0")/.."
SRC="${1:-Resources/icon-src/astar-icon.png}"
OUT=Resources/icon-src
python3 "$OUT/make_icon.py" "$SRC" "$OUT/AppIcon-master-1024.png"
rm -rf "$OUT/AppIcon.iconset"; mkdir -p "$OUT/AppIcon.iconset"
python3 - "$OUT" <<'PY'
import sys
from PIL import Image
out = sys.argv[1]
im = Image.open(f"{out}/AppIcon-master-1024.png").convert("RGBA")
for sz in (16, 32, 128, 256, 512):
    im.resize((sz, sz), Image.LANCZOS).save(f"{out}/AppIcon.iconset/icon_{sz}x{sz}.png")
    im.resize((sz * 2, sz * 2), Image.LANCZOS).save(f"{out}/AppIcon.iconset/icon_{sz}x{sz}@2x.png")
PY
iconutil -c icns "$OUT/AppIcon.iconset" -o Resources/AppIcon.icns
echo "wrote Resources/AppIcon.icns"
