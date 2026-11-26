#!/usr/bin/env bash
# Run inside an MSYS2 UCRT64 shell on Windows. Installs libimobiledevice and copies the
# .exe tools plus every non-system DLL they need into one folder for build_windows.ps1.
#   bash packaging/windows/collect_msys2_tools.sh build/ios-tools
set -euo pipefail
OUT="${1:-build/ios-tools}"
P="mingw-w64-ucrt-x86_64"
pacman -S --needed --noconfirm "$P-libimobiledevice" "$P-libirecovery"
pacman -S --needed --noconfirm "$P-ideviceinstaller" || echo "ideviceinstaller not available - app list disabled"
pacman -S --needed --noconfirm "$P-idevicerestore" || echo "idevicerestore not available - firmware restore disabled"

mkdir -p "$OUT"
TOOLS=(idevice_id ideviceinfo idevicepair idevicebackup2 idevicediagnostics idevicesyslog idevicecrashreport
       ideviceinstaller ideviceenterrecovery irecovery idevicerestore)
for t in "${TOOLS[@]}"; do
  exe="/ucrt64/bin/$t.exe"
  [ -f "$exe" ] || { echo "skip $t (not installed)"; continue; }
  cp "$exe" "$OUT/"
  # copy DLL dependencies that come from MSYS2 (Windows system DLLs are left out)
  ldd "$exe" | awk '{print $3}' | grep -i '^/ucrt64/' | while read -r dll; do cp -n "$dll" "$OUT/"; done
done
ls "$OUT"
