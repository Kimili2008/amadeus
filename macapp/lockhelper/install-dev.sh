#!/bin/bash
# Development install of the Amadeus Lock helper (phase 0). Run with: sudo ./install-dev.sh
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
    echo "Run with sudo: sudo ./install-dev.sh" >&2
    exit 1
fi

HERE="$(cd "$(dirname "$0")" && pwd)"
SRC_BIN="$HERE/build/amadeus-lockhelper"
DEST_BIN="/Library/PrivilegedHelperTools/com.kimi.amadeus.lockhelper"
LABELS=("com.kimi.amadeus.lockhelper" "com.kimi.amadeus.lockhelper.cleanup")

if [ ! -x "$SRC_BIN" ]; then
    echo "Binary not found. Run ./build.sh first (without sudo)." >&2
    exit 1
fi

# Re-install: stop old jobs first (a running lock survives; the daemon restores it from the state file).
for L in "${LABELS[@]}"; do
    if launchctl print "system/$L" >/dev/null 2>&1; then
        launchctl bootout "system/$L" || true
        echo "stopped existing job: $L"
    fi
done

mkdir -p /Library/PrivilegedHelperTools
install -o root -g wheel -m 0755 "$SRC_BIN" "$DEST_BIN"
echo "installed binary: $DEST_BIN"

mkdir -p "/Library/Application Support/AmadeusLock" /Library/Logs/AmadeusLock
chown root:wheel "/Library/Application Support/AmadeusLock" /Library/Logs/AmadeusLock
chmod 0755 "/Library/Application Support/AmadeusLock" /Library/Logs/AmadeusLock

for L in "${LABELS[@]}"; do
    install -o root -g wheel -m 0644 "$HERE/$L.plist" "/Library/LaunchDaemons/$L.plist"
    echo "installed plist: /Library/LaunchDaemons/$L.plist"
done

for L in "${LABELS[@]}"; do
    launchctl bootstrap system "/Library/LaunchDaemons/$L.plist"
    echo "bootstrapped: system/$L"
done

# Give the daemon a moment to create its socket.
for _ in 1 2 3 4 5 6 7 8 9 10; do
    [ -S /var/run/amadeus-lock.sock ] && break
    sleep 0.5
done
if [ -S /var/run/amadeus-lock.sock ]; then
    echo "socket ready: /var/run/amadeus-lock.sock"
else
    echo "WARNING: socket not found yet. Check: launchctl print system/com.kimi.amadeus.lockhelper" >&2
    echo "         and /Library/Logs/AmadeusLock/daemon.stderr.log" >&2
fi
echo "done. Next: $HERE/build/amadeus-lockhelper status"
