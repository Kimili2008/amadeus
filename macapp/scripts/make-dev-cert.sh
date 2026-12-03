#!/bin/bash
# Creates a self-signed code-signing certificate "Amadeus Dev" in the login keychain, so rebuilt app
# versions keep the same designated requirement and macOS privacy (TCC) grants — microphone, calendars,
# accessibility — survive rebuilds. Ad-hoc signatures change with every build, so TCC forgets them.
#
# Run ONCE, by hand:   ./scripts/make-dev-cert.sh
# Then build with:     AMADEUS_SIGN_ID="Amadeus Dev" ./build.sh
#
# What it does: openssl makes a key + self-signed cert with the codeSigning extended key usage,
# packs them as .p12, imports into the login keychain (allowing /usr/bin/codesign to use the key),
# and marks the cert trusted for code signing for the current user (macOS asks for your password).
# Remove later with Keychain Access (search "Amadeus Dev") or:
#   security delete-identity -c "Amadeus Dev" ~/Library/Keychains/login.keychain-db
set -euo pipefail

NAME="Amadeus Dev"
KEYCHAIN="$HOME/Library/Keychains/login.keychain-db"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

if security find-identity -v -p codesigning | grep -q "\"$NAME\""; then
  echo "\"$NAME\" already exists:"; security find-identity -v -p codesigning | grep "\"$NAME\""; exit 0
fi

cat > "$TMP/cert.cnf" <<EOF
[ req ]
distinguished_name = dn
x509_extensions = ext
prompt = no
[ dn ]
CN = $NAME
[ ext ]
basicConstraints = critical, CA:false
keyUsage = critical, digitalSignature
extendedKeyUsage = critical, codeSigning
subjectKeyIdentifier = hash
EOF

openssl req -x509 -newkey rsa:2048 -nodes -days 3650 \
  -keyout "$TMP/key.pem" -out "$TMP/cert.pem" -config "$TMP/cert.cnf" 2>/dev/null

PASS="amadeus-$(date +%s)"
# -legacy keeps the p12 readable by `security import` when openssl is 3.x; fall back if unsupported.
openssl pkcs12 -export -legacy -inkey "$TMP/key.pem" -in "$TMP/cert.pem" -name "$NAME" \
  -out "$TMP/id.p12" -passout pass:"$PASS" 2>/dev/null \
|| openssl pkcs12 -export -inkey "$TMP/key.pem" -in "$TMP/cert.pem" -name "$NAME" \
  -out "$TMP/id.p12" -passout pass:"$PASS"

security import "$TMP/id.p12" -k "$KEYCHAIN" -P "$PASS" -T /usr/bin/codesign
security add-trusted-cert -r trustRoot -p codeSign -k "$KEYCHAIN" "$TMP/cert.pem"

echo
security find-identity -v -p codesigning | grep "\"$NAME\"" || { echo "import finished but identity not listed as valid"; exit 1; }
echo
echo "Done. Build with:  AMADEUS_SIGN_ID=\"$NAME\" ./build.sh"
echo "After the first signed launch, grant mic/calendar/accessibility once more; later rebuilds keep them."
