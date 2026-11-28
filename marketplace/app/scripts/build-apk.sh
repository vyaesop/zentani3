#!/usr/bin/env bash
# Produces the signed Android APK at marketplace/app/build/zentanee-lister.apk.
# It is too big for the Worker's static files (25 MB limit), so publish it as a
# GitHub release asset; /download/zentanee-lister.apk on the Worker redirects
# there (APK_URL in worker/wrangler.jsonc):
#   gh release create lister-vX.Y.Z build/zentanee-lister.apk --repo vyaesop/zentani3
#
#   bash scripts/build-apk.sh                 # build here (Linux/macOS), then sign
#   bash scripts/build-apk.sh app-release.apk # only sign an APK built elsewhere
#
# On Windows, build on GitHub instead: React Native's native (CMake/ninja)
# builds exceed the 260-character path limit even from C:\zl. Run
#   gh workflow run marketplace-apk.yml --repo vyaesop/zentani3
#   gh run download <run-id> --repo vyaesop/zentani3 -n zentanee-lister-unsigned-arm64-v8a
# and pass the downloaded app-release.apk to this script.
#
# Signing needs the release keystore, which is NOT in the repo:
#   ~/.zent-marketplace/lister-release.keystore
#   ~/.zent-marketplace/lister-keystore-password.txt
# Every update must be signed with that same keystore or phones refuse it.
# Bump expo.android.versionCode in app.json before each new release.
set -euo pipefail

cd "$(dirname "$0")/.."
APP_DIR="$(pwd)"
SECRETS="${LISTER_SECRETS_DIR:-$HOME/.zent-marketplace}"
KEYSTORE="$SECRETS/lister-release.keystore"
PASSFILE="$SECRETS/lister-keystore-password.txt"

[ -f "$KEYSTORE" ] || { echo "Missing $KEYSTORE" >&2; exit 1; }
if [ "${OS:-}" = "Windows_NT" ]; then
  # apksigner is Java: it needs C:\ paths, not /c/ ones.
  KEYSTORE="$(cygpath -w "$KEYSTORE")"
  PASSFILE="$(cygpath -w "$PASSFILE")"
fi
[ -n "${ANDROID_HOME:-}" ] || { echo "ANDROID_HOME is not set" >&2; exit 1; }
BUILD_TOOLS="$(ls -d "$ANDROID_HOME"/build-tools/* | sort -V | tail -1)"
# apksigner.bat on Windows, apksigner elsewhere
APKSIGNER="$BUILD_TOOLS/apksigner"; [ -f "$APKSIGNER" ] || APKSIGNER="$BUILD_TOOLS/apksigner.bat"

if [ $# -ge 1 ]; then
  UNSIGNED="$1"
else
  if [ "${OS:-}" = "Windows_NT" ]; then
    echo "Building on Windows hits the path limit; use the GitHub workflow (see the header)." >&2
    exit 1
  fi
  CI=1 npx expo prebuild -p android --clean
  (cd android && ./gradlew assembleRelease -PreactNativeArchitectures=arm64-v8a --no-daemon)
  UNSIGNED="android/app/build/outputs/apk/release/app-release.apk"
fi

OUT="$APP_DIR/build/zentanee-lister.apk"
mkdir -p build
"$BUILD_TOOLS/zipalign" -f -p 4 "$UNSIGNED" build/aligned.apk
# The key password equals the store password (one line in PASSFILE), so --ks-pass
# alone is enough; giving the same file to --key-pass makes apksigner read line 2.
"$APKSIGNER" sign --ks "$KEYSTORE" --ks-key-alias zentlister \
  --ks-pass "file:$PASSFILE" --out "$OUT" build/aligned.apk
"$APKSIGNER" verify --print-certs "$OUT" | head -3
rm -f build/aligned.apk

ls -la "$OUT"
echo "Done. Publish it as a GitHub release, then point APK_URL in worker/wrangler.jsonc at it and deploy the Worker."
