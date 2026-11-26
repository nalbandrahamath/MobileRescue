#!/usr/bin/env bash
# Build MobileRescue.app with all device tools bundled, then wrap it in a DMG.
#
# Needs: Homebrew with libimobiledevice ideviceinstaller libirecovery dylibbundler create-dmg,
#        adb/fastboot/idevicerestore in vendor/bin (see README).
# Output: dist/MobileRescue-<version>-macos-<arch>.dmg
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"

VERSION=$(python3 -c "import mobilerescue; print(mobilerescue.__version__)")
ARCH=$(uname -m)
APP="dist/MobileRescue.app"
TOOLS="$APP/Contents/Resources/tools"
SIGN_ID="${SIGN_ID:--}"   # "-" = ad-hoc. Set SIGN_ID="Developer ID Application: ..." to sign for distribution.

IOS_TOOLS=(idevice_id ideviceinfo idevicepair idevicebackup2 idevicediagnostics idevicesyslog
           idevicecrashreport ideviceinstaller ideviceenterrecovery irecovery)

echo "==> Python build environment"
[ -x .build-venv/bin/pyinstaller ] || { python3 -m venv .build-venv && .build-venv/bin/pip install -q pyinstaller; }

echo "==> PyInstaller"
rm -rf build dist
.build-venv/bin/pyinstaller --noconfirm --clean --windowed --name MobileRescue \
  --osx-bundle-identifier com.mobilerescue.app run_mobilerescue.py >/dev/null

echo "==> Bundling device tools"
mkdir -p "$TOOLS/bin" "$TOOLS/libs"
for t in "${IOS_TOOLS[@]}"; do
  src="$(command -v "$t" || true)"
  [ -n "$src" ] || { echo "missing $t - brew install libimobiledevice ideviceinstaller libirecovery"; exit 1; }
  cp "$(python3 -c "import os,sys; print(os.path.realpath(sys.argv[1]))" "$src")" "$TOOLS/bin/$t"
done
for t in adb fastboot idevicerestore; do
  [ -x "vendor/bin/$t" ] || { echo "missing vendor/bin/$t (see README)"; exit 1; }
  cp "vendor/bin/$t" "$TOOLS/bin/"
done
chmod u+w "$TOOLS/bin/"*

# Copy Homebrew dylibs into the bundle and point the tools at them, so the app runs without Homebrew.
X_ARGS=()
for t in "${IOS_TOOLS[@]}" idevicerestore; do X_ARGS+=(-x "$TOOLS/bin/$t"); done  # adb/fastboot are self-contained
dylibbundler -of -b "${X_ARGS[@]}" -d "$TOOLS/libs" -p "@executable_path/../libs/" >/dev/null

echo "==> Checking no Homebrew paths remain"
if otool -L "$TOOLS/bin/"* "$TOOLS/libs/"* | grep -E "/opt/homebrew|/usr/local/(opt|Cellar)"; then
  echo "ERROR: some binaries still reference Homebrew"; exit 1
fi

echo "==> Code signing ($SIGN_ID)"
for f in "$TOOLS/libs/"* "$TOOLS/bin/"*; do
  codesign --force --sign "$SIGN_ID" --timestamp=none "$f" 2>/dev/null
done
codesign --force --deep --sign "$SIGN_ID" "$APP"
codesign --verify --deep --strict "$APP"

echo "==> Smoke test"
"$TOOLS/bin/ideviceinfo" --version
"$TOOLS/bin/idevicerestore" --version
"$TOOLS/bin/adb" version | head -1

echo "==> DMG"
DMG="dist/MobileRescue-$VERSION-macos-$ARCH.dmg"
rm -f "$DMG"
STAGE="dist/dmg-stage"; rm -rf "$STAGE"; mkdir -p "$STAGE"; cp -R "$APP" "$STAGE/"
create-dmg --volname "MobileRescue $VERSION" --window-size 540 360 --icon-size 96 \
  --icon "MobileRescue.app" 140 170 --app-drop-link 400 170 --hide-extension "MobileRescue.app" \
  "$DMG" "$STAGE" >/dev/null
rm -rf "$STAGE"
[ "$SIGN_ID" = "-" ] || codesign --sign "$SIGN_ID" "$DMG"
ls -lh "$DMG"
echo "Done: $DMG"
