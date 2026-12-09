#!/bin/bash
# Builds build/amadeus-lockhelper (arm64, macOS 14+) and signs it ad hoc. No root needed.
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p build
# BETA-PACK: UNIVERSAL=1 = arm64 + x86_64 (lipo); default arm64 only.
ARCHS=(arm64)
[ "${UNIVERSAL:-0}" = "1" ] && ARCHS=(arm64 x86_64)
SLICES=()
for A in "${ARCHS[@]}"; do
  swiftc -O -swift-version 5 \
      -target "$A-apple-macos14.0" \
      -module-name AmadeusLockHelper \
      -o "build/amadeus-lockhelper-$A" \
      Sources/*.swift
  SLICES+=("build/amadeus-lockhelper-$A")
done
lipo -create "${SLICES[@]}" -output build/amadeus-lockhelper
echo "archs: $(lipo -archs build/amadeus-lockhelper)"
codesign --force --sign - --identifier com.kimi.amadeus.lockhelper build/amadeus-lockhelper
echo "built: $(pwd)/build/amadeus-lockhelper"
