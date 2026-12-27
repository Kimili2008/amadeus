#!/bin/bash
# Builds macapp/build/Amadeus.app with the Command Line Tools only (swiftc, no Xcode / SwiftPM deps), then codesigns it.
#   ./build.sh                                   ad-hoc signature, identifier com.kimi.amadeus, hardened runtime + entitlements
#   AMADEUS_SIGN_ID="Amadeus Dev" ./build.sh     sign with a keychain identity (see scripts/make-dev-cert.sh)
#   AMADEUS_PRIVATE_ASSETS=/path/to/dir ./build.sh
#                                                copy extra, non-redistributable UI assets (e.g. amadeus-logo.png)
#                                                from a directory OUTSIDE the repo into the app bundle
#   DEBUG=1 ./build.sh                           -Onone -g
#   BRAND=anagno ./build.sh                      the shell of Anagno.app (own id, port, folders) in build-anagno/, without the
#                                                Python runtime; scripts/package-anagno-dmg.sh makes the complete app
# build/ is output only (gitignored). Never launches the app.
set -euo pipefail
cd "$(dirname "$0")"

# Brand (AMA-143). Sources/Brand.swift reads these from Info.plist; without them the app is Amadeus.
BRAND="${BRAND:-amadeus}"
DEFINES=()
case "$BRAND" in
  amadeus)
    NAME=Amadeus; BUNDLE_ID=com.kimi.amadeus; OUT=build; ENTITLEMENTS=Amadeus.entitlements
    SIGN_ID="${AMADEUS_SIGN_ID:--}" ;;
  anagno)
    NAME=Anagno; BUNDLE_ID=com.kimi.anagno; OUT=build-anagno; ENTITLEMENTS=Anagno.entitlements
    HUB_PORT=12494; URL_SCHEME=anagno
    SIGN_ID="${ANAGNO_SIGN_ID:--}"
    DEFINES=(-D STANDALONE)   # leaves the developer paths and the private assets out of the binary
    AMADEUS_PRIVATE_ASSETS="" ;;
  *) echo "unknown BRAND: $BRAND (amadeus | anagno)" >&2; exit 2 ;;
esac

APP="$OUT/$NAME.app"
C="$APP/Contents"
SDK="$(xcrun --sdk macosx --show-sdk-path)"
BUILD_NO="$(date +%Y.%m.%d)"
OPT=(-O)
[ "${DEBUG:-0}" = "1" ] && OPT=(-Onone -g)

echo "==> clean"
rm -rf "$APP" "$OUT/obj" "$OUT/AppIcon.iconset"
mkdir -p "$C/MacOS" "$C/Resources" "$OUT/obj"

echo "==> swiftc ($(swiftc --version 2>&1 | head -1))"
swiftc "${OPT[@]}" ${DEFINES[@]+"${DEFINES[@]}"} \
  -swift-version 5 \
  -target arm64-apple-macos14.0 \
  -sdk "$SDK" \
  -module-name "$NAME" \
  -module-cache-path "$OUT/obj/modcache" \
  -framework AppKit -framework WebKit -framework Carbon -framework EventKit \
  -framework AVFoundation -framework ServiceManagement -framework ApplicationServices \
  Sources/*.swift \
  -o "$C/MacOS/$NAME"

echo "==> Info.plist (build $BUILD_NO)"
sed "s/__BUILD__/$BUILD_NO/" Info.plist > "$C/Info.plist"
if [ "$BRAND" != amadeus ]; then
  pb() { /usr/libexec/PlistBuddy -c "$1" "$C/Info.plist"; }
  for k in CFBundleExecutable CFBundleName CFBundleDisplayName; do pb "Set :$k $NAME"; done
  pb "Set :CFBundleIdentifier $BUNDLE_ID"
  pb "Set :CFBundleURLTypes:0:CFBundleURLName $BUNDLE_ID"
  pb "Set :CFBundleURLTypes:0:CFBundleURLSchemes:0 $URL_SCHEME"
  [ -z "${APP_VERSION:-}" ] || pb "Set :CFBundleShortVersionString $APP_VERSION"
  pb "Add :BrandDefaultsDomain string $BUNDLE_ID"
  pb "Add :BrandSupportFolder string $NAME"
  pb "Add :BrandHubPort integer $HUB_PORT"
  pb "Set :NSMicrophoneUsageDescription $NAME uses the microphone so you can talk to your tutor."
  pb "Set :NSCameraUsageDescription $NAME uses the camera only while you have it switched on."
  for k in NSCalendarsFullAccessUsageDescription NSCalendarsUsageDescription; do
    pb "Set :$k $NAME reads the events of today so your tutor can take them into account."
  done
  pb "Add :NSAppleEventsUsageDescription string $NAME controls another app only when you ask it to."
fi
plutil -lint -s "$C/Info.plist"
printf 'APPL????' > "$C/PkgInfo"

echo "==> resources"
cp -R Resources/ui "$C/Resources/ui"
find "$C/Resources/ui" -name "*.bak*" -type f -delete   # local backups stay out of the app
if [ "$BRAND" != amadeus ]; then   # the pages name the app, its id and its port in plain text
  find "$C/Resources/ui" -type f \( -name "*.html" -o -name "*.js" \) -exec \
    perl -pi -e "s/com\\.kimi\\.amadeus/$BUNDLE_ID/g; s/\\b12394\\b/$HUB_PORT/g; s/\\bAmadeus\\b/$NAME/g" {} +
fi
# Focus shortcut (Do Not Disturb / Sleep), offered once on first launch. Only a signed file can be imported:
#   shortcuts sign --mode anyone --input "Resources/Amadeus Focus.unsigned.shortcut" --output "Resources/Amadeus Focus.shortcut"
if [ "$BRAND" != amadeus ]; then
  :   # not part of this app
elif [ -f "Resources/Amadeus Focus.shortcut" ]; then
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
# App icon (AMA-136): Resources/AppIcon.icns, built from the user's Astar logo with the macOS squircle
# grid (source + generator: Resources/icon-src/, see scripts/make-appicon.sh). CFBundleIconFile=AppIcon.
if [ -f "Resources/AppIcon.icns" ]; then
  cp "Resources/AppIcon.icns" "$C/Resources/AppIcon.icns"
  chmod 644 "$C/Resources/AppIcon.icns"
else
  echo "   warning: Resources/AppIcon.icns missing; default macOS app icon"
fi

echo "==> codesign"
codesign --force --options runtime --timestamp=none \
  --entitlements "$ENTITLEMENTS" \
  --identifier "$BUNDLE_ID" \
  --sign "$SIGN_ID" "$APP"
codesign --verify --strict --verbose=1 "$APP"

echo "==> done: $APP (signed with: $([ "$SIGN_ID" = "-" ] && echo ad-hoc || echo "$SIGN_ID"))"
