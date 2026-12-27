# LOCK0 manual test checklist

Run every command from `macapp/lockhelper`. Write down what you see at each step.

## 1. Build and selftest (no sudo)
```
cd macapp/lockhelper
./build.sh && ./build/amadeus-lockhelper selftest
```
Expect: every line says `PASS`, last line `ALL ... CHECKS PASSED` (no FAIL line).

## 2. Install
```
sudo ./install-dev.sh
./build/amadeus-lockhelper status
```
Expect: install prints `socket ready`. Status prints `{"ok":true,"state":"unlocked"}`.
macOS may show a "Background Items Added" notification. That is normal; do not turn it off in
System Settings > General > Login Items.

## 3. One-minute lock
1. Open Chess.app.
2. Run:
   ```
   ./build/amadeus-lockhelper start-test --minutes 1 --site example.com --app com.apple.Chess
   ```
3. Expect within 5 s:
   - Chess quits. Opening it again: it quits again within about 2 s.
   - `curl -m 5 https://example.com` fails.
   - Safari cannot load example.com.
   - `https://canvas.university` still loads.
   - `./build/amadeus-lockhelper status` shows `"state":"locked"` and `remaining_seconds`.
   - `grep -A3 "BEGIN AMADEUS" /etc/hosts` shows the section.

## 4. Unlock on time
Wait 1 minute (plus up to 60 s). Expect:
- Chess opens and stays open.
- `curl -m 5 https://example.com` works; Safari loads example.com.
- `grep AMADEUS /etc/hosts` prints nothing.
- `sudo pfctl -a com.apple/amadeus-lock -s rules` prints nothing.
- Status shows `unlocked`.

## 5. Reboot test
1. Check System Settings > [your name] > iCloud > Private Relay and write down whether it is on.
2. `./build/amadeus-lockhelper start-test --minutes 5 --site example.com --app com.apple.Chess`
3. Note the `end` time in the reply. Wait about 10 s (so the first lookup is saved), then restart the Mac within 2 minutes.
4. After login: Chess still quits, example.com still blocked, status shows `locked` with the same `end`.
5. After login, run `grep pf_anchor_loaded /Library/Logs/AmadeusLock/helper.log | tail -2`; ips must be above 0.
6. Optional: `grep -E 'lock_restored|resolve_retry|resolved' /Library/Logs/AmadeusLock/helper.log | tail -5`.
   `lock_restored` should show `saved_ips` above 0. If the network was slow at boot you may see
   `resolve_retry`; it should stop once a `resolved` line shows `"unresolved_sites":0`.
7. After the end time (plus up to 60 s): everything is unblocked as in step 4.

## 6. Caps and second start
1. `./build/amadeus-lockhelper start-test --minutes 30 --site example.com`
   Expect: rejected (the client refuses anything over 10).
2. Daemon cap check, bypassing the client limit:
   ```
   END=$(date -u -v+30M +%Y-%m-%dT%H:%M:%SZ)
   echo "{\"cmd\":\"start\",\"kind\":\"test\",\"end\":\"$END\",\"sites\":[\"example.com\"],\"apps\":[]}" | nc -U /var/run/amadeus-lock.sock
   ```
   Expect: `{"detail":"test lock is at most 10 minutes","error":"cap_exceeded","ok":false}`.
3. Stop command check: `echo '{"cmd":"stop"}' | nc -U /var/run/amadeus-lock.sock`
   Expect: `"error":"unknown_cmd"`.
4. Start a 2-minute lock, then while it runs start another one:
   ```
   ./build/amadeus-lockhelper start-test --minutes 2 --site example.com
   ./build/amadeus-lockhelper start-test --minutes 1 --site example.org
   ```
   Expect: the second one says `already_locked`. Wait for the first lock to end.

## 7. Send results
Send your notes for steps 1-6 and a copy of the log:
```
cp /Library/Logs/AmadeusLock/helper.log ~/Desktop/helper.log
```

## 8. Emergency only
```
sudo ./uninstall-dev.sh
```
It stops both jobs, removes every rule, and prints each file it removed.
