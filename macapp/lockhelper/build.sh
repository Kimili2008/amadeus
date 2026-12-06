#!/bin/bash
# Builds build/amadeus-lockhelper (arm64, macOS 14+) and signs it ad hoc. No root needed.
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p build
swiftc -O -swift-version 5 \
    -target arm64-apple-macos14.0 \
    -module-name AmadeusLockHelper \
    -o build/amadeus-lockhelper \
    Sources/*.swift
codesign --force --sign - --identifier com.kimi.amadeus.lockhelper build/amadeus-lockhelper
echo "built: $(pwd)/build/amadeus-lockhelper"
