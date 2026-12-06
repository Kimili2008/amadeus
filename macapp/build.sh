#!/bin/bash
# Builds macapp/build/Amadeus.app with the Command Line Tools only (swiftc, no Xcode / SwiftPM deps), then codesigns it.
#   ./build.sh                                   ad-hoc signature, identifier com.kimi.amadeus, hardened runtime + entitlements
#   AMADEUS_SIGN_ID="Amadeus Dev" ./build.sh     sign with a keychain identity (see scripts/make-dev-cert.sh)
#   AMADEUS_PRIVATE_ASSETS=/path/to/dir ./build.sh
#                                                copy extra, non-redistributable UI assets (e.g. amadeus-logo.png)
#                                                from a directory OUTSIDE the repo into the app bundle
#   DEBUG=1 ./build.sh                           -Onone -g
# build/ is output only (gitignored). Never launches the app.
set -euo pipefail
cd "$(dirname "$0")"

APP="build/Amadeus.app"
C="$APP/Contents"
SDK="$(xcrun --sdk macosx --show-sdk-path)"
BUILD_NO="$(date +%Y.%m.%d)"
OPT=(-O)
[ "${DEBUG:-0}" = "1" ] && OPT=(-Onone -g)

echo "==> clean"
rm -rf "$APP" build/obj build/AppIcon.iconset
mkdir -p "$C/MacOS" "$C/Resources" build/obj

echo "==> swiftc ($(swiftc --version 2>&1 | head -1))"
swiftc "${OPT[@]}" \
  -swift-version 5 \
  -target arm64-apple-macos14.0 \
  -sdk "$SDK" \
  -module-name Amadeus \
  -module-cache-path build/obj/modcache \
  -framework AppKit -framework WebKit -framework Carbon -framework EventKit \
  -framework AVFoundation -framework ServiceManagement -framework ApplicationServices \
  Sources/*.swift \
  -o "$C/MacOS/Amadeus"

echo "==> Info.plist (build $BUILD_NO)"
sed "s/__BUILD__/$BUILD_NO/" Info.plist > "$C/Info.plist"
printf 'APPL????' > "$C/PkgInfo"

echo "==> resources"
cp -R Resources/ui "$C/Resources/ui"
# Focus shortcut (Do Not Disturb / Sleep), offered once on first launch. Only a signed file can be imported:
#   shortcuts sign --mode anyone --input "Resources/Amadeus Focus.unsigned.shortcut" --output "Resources/Amadeus Focus.shortcut"
if [ -f "Resources/Amadeus Focus.shortcut" ]; then
  cp "Resources/Amadeus Focus.shortcut" "$C/Resources/Amadeus Focus.shortcut"
  chmod 644 "$C/Resources/Amadeus Focus.shortcut"
else
  echo "   note: Resources/Amadeus Focus.shortcut not signed yet (see README); Focus offer disabled"
fi
# Study / sleep lock lists (categories, counts, domains, app bundle IDs) for the lock card and the sleep rule.
if [ -f "blocklist.yaml" ]; then
  cp "blocklist.yaml" "$C/Resources/blocklist.yaml"
  chmod 644 "$C/Resources/blocklist.yaml"
else
  echo "   warning: blocklist.yaml missing (the study lock card will not open)"
fi

if [ -n "${AMADEUS_PRIVATE_ASSETS:-}" ]; then
  PA="${AMADEUS_PRIVATE_ASSETS/#\~/$HOME}"
  if [ -d "$PA" ]; then
    echo "==> private assets from $PA"
    # Only plain image files; nothing from the private dir overrides the public HTML/JS/CSS.
    for f in "$PA"/*.png "$PA"/*.svg; do
      [ -f "$f" ] || continue
      cp "$f" "$C/Resources/ui/" && echo "   + $(basename "$f")"
    done
  else
    echo "   (AMADEUS_PRIVATE_ASSETS=$PA is not a directory, skipped)"
  fi
fi

echo "==> icon"
SRC="$C/Resources/ui/amadeus-logo.png"
if [ ! -f "$SRC" ]; then
  echo "   (no amadeus-logo.png; default macOS app icon, UI shows a text wordmark)"
elif command -v iconutil >/dev/null && command -v sips >/dev/null; then
  W=$(sips -g pixelWidth "$SRC" | awk '/pixelWidth/{print $2}')
  H=$(sips -g pixelHeight "$SRC" | awk '/pixelHeight/{print $2}')
  S=$(( W > H ? W : H ))
  mkdir -p build/AppIcon.iconset
  sips -p "$S" "$S" --padColor 120B05 "$SRC" --out build/obj/icon-square.png >/dev/null 2>&1
  for sz in 16 32 128 256 512; do
    sips -z $sz $sz build/obj/icon-square.png --out "build/AppIcon.iconset/icon_${sz}x${sz}.png" >/dev/null
    d=$(( sz * 2 ))
    sips -z $d $d build/obj/icon-square.png --out "build/AppIcon.iconset/icon_${sz}x${sz}@2x.png" >/dev/null
  done
  iconutil -c icns build/AppIcon.iconset -o "$C/Resources/AppIcon.icns" || echo "   (icon skipped)"
else
  echo "   (iconutil/sips missing, icon skipped)"
fi

echo "==> codesign"
SIGN_ID="${AMADEUS_SIGN_ID:--}"
codesign --force --options runtime --timestamp=none \
  --entitlements Amadeus.entitlements \
  --identifier com.kimi.amadeus \
  --sign "$SIGN_ID" "$APP"
codesign --verify --strict --verbose=1 "$APP"

echo "==> done: $APP (signed with: $([ "$SIGN_ID" = "-" ] && echo ad-hoc || echo "$SIGN_ID"))"
