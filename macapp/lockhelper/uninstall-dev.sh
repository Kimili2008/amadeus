#!/bin/bash
# DEVELOPMENT ONLY emergency exit. Removed before the real release.
# Stops both jobs, removes every rule (hosts section, pf anchor, pf token), and removes
# the binary, plists, socket and state. Run with: sudo ./uninstall-dev.sh
set -u

if [ "$(id -u)" -ne 0 ]; then
    echo "Run with sudo: sudo ./uninstall-dev.sh" >&2
    exit 1
fi

HERE="$(cd "$(dirname "$0")" && pwd)"
DEST_BIN="/Library/PrivilegedHelperTools/com.kimi.amadeus.lockhelper"
STATE_DIR="/Library/Application Support/AmadeusLock"
STATE="$STATE_DIR/state.json"
SOCK="/var/run/amadeus-lock.sock"
LABELS=("com.kimi.amadeus.lockhelper" "com.kimi.amadeus.lockhelper.cleanup")

# 1. Stop both jobs so nothing re-applies rules.
for L in "${LABELS[@]}"; do
    if launchctl print "system/$L" >/dev/null 2>&1; then
        launchctl bootout "system/$L" && echo "removed job: system/$L"
    else
        echo "job not loaded: system/$L"
    fi
done

# 2. Remember the pf token, then remove the state file so `cleanup` treats the lock as gone.
#    (The helper itself has no stop command; this script is the only way out during development.)
TOKEN=""
if [ -f "$STATE" ]; then
    TOKEN="$(/usr/bin/plutil -extract pf_token raw -o - "$STATE" 2>/dev/null || true)"
    rm -f "$STATE" && echo "removed state: $STATE"
fi
rm -f "$STATE_DIR/.state.lock"

# 3. Run cleanup once: removes the /etc/hosts section, flushes the pf anchor, flushes DNS.
CLEAN_BIN="$DEST_BIN"
[ -x "$CLEAN_BIN" ] || CLEAN_BIN="$HERE/build/amadeus-lockhelper"
if [ -x "$CLEAN_BIN" ]; then
    "$CLEAN_BIN" cleanup && echo "ran cleanup: $CLEAN_BIN cleanup"
else
    echo "WARNING: no helper binary found; removing the anchor directly" >&2
    /sbin/pfctl -a com.apple/amadeus-lock -F all 2>/dev/null
fi

# 4. Release the pf enable token taken by the lock (if any).
if [ -n "$TOKEN" ] && [[ "$TOKEN" =~ ^[0-9]+$ ]]; then
    /sbin/pfctl -X "$TOKEN" 2>/dev/null && echo "released pf token: $TOKEN"
fi

# 5. Remove files.
[ -S "$SOCK" ] && rm -f "$SOCK" && echo "removed socket: $SOCK"
[ -f "$DEST_BIN" ] && rm -f "$DEST_BIN" && echo "removed binary: $DEST_BIN"
for L in "${LABELS[@]}"; do
    P="/Library/LaunchDaemons/$L.plist"
    [ -f "$P" ] && rm -f "$P" && echo "removed plist: $P"
done

# 6. Report what is left on purpose.
if grep -q "^# BEGIN AMADEUS LOCK$" /etc/hosts; then
    echo "WARNING: /etc/hosts still has an AMADEUS LOCK section. Original copy: $STATE_DIR/hosts.orig" >&2
else
    echo "checked: /etc/hosts has no AMADEUS LOCK section"
fi
echo "kept: $STATE_DIR/hosts.orig (backup of your original /etc/hosts, if it exists)"
echo "kept: /Library/Logs/AmadeusLock/ (logs)"
echo "done."
