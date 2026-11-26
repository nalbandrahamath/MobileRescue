#!/usr/bin/env bash
# Install everything build_dmg.sh needs: Homebrew packages, Google's adb/fastboot,
# and idevicerestore built from source (it is not in Homebrew). Safe to re-run.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
command -v brew >/dev/null || { echo "Install Homebrew first: https://brew.sh"; exit 1; }

brew install libimobiledevice ideviceinstaller libirecovery libtatsu libzip openssl@3 \
             autoconf automake libtool pkgconf dylibbundler create-dmg

mkdir -p "$ROOT/vendor/bin"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

if [ ! -x "$ROOT/vendor/bin/adb" ]; then
  echo "==> Android platform-tools (Google)"
  curl -fsSL -o "$WORK/pt.zip" https://dl.google.com/android/repository/platform-tools-latest-darwin.zip
  unzip -q "$WORK/pt.zip" -d "$WORK"
  cp "$WORK/platform-tools/adb" "$WORK/platform-tools/fastboot" "$ROOT/vendor/bin/"
fi

if [ ! -x "$ROOT/vendor/bin/idevicerestore" ]; then
  echo "==> idevicerestore (from source)"
  git clone -q --depth 1 https://github.com/libimobiledevice/idevicerestore.git "$WORK/idr"
  ( cd "$WORK/idr"
    export PKG_CONFIG_PATH="$(brew --prefix openssl@3)/lib/pkgconfig:$(brew --prefix)/lib/pkgconfig"
    ./autogen.sh --prefix="$WORK/inst" >/dev/null
    make -j"$(sysctl -n hw.ncpu)" >/dev/null
    make install >/dev/null )
  cp "$WORK/inst/bin/idevicerestore" "$ROOT/vendor/bin/"
fi
"$ROOT/vendor/bin/idevicerestore" --version
"$ROOT/vendor/bin/adb" version | head -1
