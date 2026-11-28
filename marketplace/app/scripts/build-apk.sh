#!/usr/bin/env bash
# Builds the signed Android APK for arm64 phones (every phone sold in the last
# several years) and copies it where the Worker serves it:
#   marketplace/worker/public/download/zentanee-lister.apk
#
# Needs: Android SDK (ANDROID_HOME), JDK 17 (Android Studio's bundled one is
# used by default) and the release keystore, which is NOT in the repo:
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
export JAVA_HOME="${JAVA_HOME_17:-/c/Program Files/Android/Android Studio/jbr}"

[ -f "$KEYSTORE" ] || { echo "Missing $KEYSTORE" >&2; exit 1; }
[ -n "${ANDROID_HOME:-}" ] || { echo "ANDROID_HOME is not set" >&2; exit 1; }
BUILD_TOOLS="$(ls -d "$ANDROID_HOME"/build-tools/* | sort -V | tail -1)"

# Windows: the native (CMake/ninja) build of react-native-worklets overflows the
# 260-character path limit from a deep folder like Desktop\zent\marketplace\app.
# A drive letter (subst) does not help because autolinking resolves real paths,
# so build from a copy in a short folder (default C:\zl, outside the repo).
BUILD_ROOT="$APP_DIR"
if [ "${OS:-}" = "Windows_NT" ]; then
  SHORT_WIN="${LISTER_BUILD_DIR:-C:\\zl}"
  APP_WIN="$(cygpath -w "$APP_DIR")"
  # Exclude by full path: a bare "/XD build" would also skip every build/
  # folder inside node_modules (compiled packages) and break the copy.
  cmd //c "robocopy \"$APP_WIN\" \"$SHORT_WIN\" /E /XD \"$APP_WIN\\android\" \"$APP_WIN\\.expo\" \"$APP_WIN\\build\" /NFL /NDL /NJH /NJS /NP" >/dev/null || [ $? -lt 8 ]
  BUILD_ROOT="$(cygpath -u "$SHORT_WIN")"
fi

(cd "$BUILD_ROOT" && CI=1 npx expo prebuild -p android --clean)
(cd "$BUILD_ROOT/android" && ./gradlew assembleRelease -PreactNativeArchitectures=arm64-v8a --no-daemon)

UNSIGNED="$BUILD_ROOT/android/app/build/outputs/apk/release/app-release.apk"
OUT="$APP_DIR/build/zentanee-lister.apk"
mkdir -p build
"$BUILD_TOOLS/zipalign" -f -p 4 "$UNSIGNED" build/aligned.apk
"$BUILD_TOOLS/apksigner" sign --ks "$KEYSTORE" --ks-key-alias zentlister \
  --ks-pass "file:$PASSFILE" --key-pass "file:$PASSFILE" --out "$OUT" build/aligned.apk
"$BUILD_TOOLS/apksigner" verify --print-certs "$OUT" | head -3
rm -f build/aligned.apk

cp "$OUT" ../worker/public/download/zentanee-lister.apk
ls -la "$OUT"
echo "Done. Deploy the Worker (cd ../worker && npx wrangler deploy) to publish the download."
