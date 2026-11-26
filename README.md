# MobileRescue

A desktop app (GUI + CLI) that **diagnoses, backs up, restores and retrieves data** from iPhones/iPads and Android phones. It is pure Python with no pip dependencies, and it calls the official device tools (libimobiledevice for iOS, adb/fastboot for Android).

> It works only with devices you own or are authorised to service, and the device must be unlocked and trusted. It does **not** bypass passcodes, Activation Lock, FRP or encryption.

## Features

| | iOS | Android |
|---|---|---|
| **Diagnose** | Model, iOS build, battery health % and cycles, temperature, storage, activation/pairing, backup encryption, plus an HTML/JSON report | Model, Android version, security-patch age, battery health and temperature, storage, RAM, verified-boot state, crash log, plus an HTML/JSON report |
| **Back up** | Full local backup (`idevicebackup2`) | Media folders, any folder, APKs |
| **Retrieve data** | **Offline backup explorer**: Messages and attachments, Contacts (vCard/CSV), Call history, Notes, Photos/videos, Safari history, and any file by domain/path (e.g. WhatsApp) | Contacts (vCard), SMS and call log (CSV), DCIM/Pictures/Downloads/WhatsApp media |
| **Restore** | Restore a backup, reinstall iOS keeping data, factory restore, enter/exit recovery mode | Push files back, reinstall APKs, sideload an official OTA, reboot to recovery/bootloader, fastboot info |
| **Logs** | Crash reports, syslog | Bug report zip, logcat |

## Setup

```bash
# macOS
brew install libimobiledevice ideviceinstaller libirecovery
# idevicerestore (firmware reinstall) is not in Homebrew: build it from github.com/libimobiledevice/idevicerestore
brew install --cask android-platform-tools
```
Linux: `sudo apt install libimobiledevice-utils ideviceinstaller usbmuxd idevicerestore adb fastboot`.
Windows: install Apple Devices/iTunes (for drivers) and Android Platform-Tools, and put the `.exe` files in `vendor\bin`.

Check what's installed:
```bash
python3 -m mobilerescue doctor
```

## Run

```bash
python3 -m mobilerescue          # GUI
python3 -m mobilerescue --help   # CLI
```

CLI examples:
```bash
python3 -m mobilerescue devices
python3 -m mobilerescue diagnose ios
python3 -m mobilerescue ios backup --out ~/MobileRescue/ios-backups
python3 -m mobilerescue backup list
python3 -m mobilerescue backup all --out ~/Recovered
python3 -m mobilerescue backup extract --domain "AppDomainGroup-group.net.whatsapp%" --out ~/Recovered/whatsapp
python3 -m mobilerescue android export --out ~/Recovered/android
python3 -m mobilerescue ios firmware --erase      # factory restore, asks you to type YES
```

Encrypted iOS backups: run `pip install iphone_backup_decrypt`, then supply the backup password when prompted.

## Build a standalone app

Both installers bundle every device tool, so users don't need Homebrew, adb or libimobiledevice.

### macOS `.dmg` (build on a Mac)
```bash
./packaging/macos/fetch_tools.sh    # one-time: Homebrew packages, adb, idevicerestore built from source
```
```bash
./packaging/macos/build_dmg.sh      # creates dist/MobileRescue-<version>-macos-arm64.dmg
```
The app is ad-hoc signed. On other Macs, Gatekeeper says it's from an unidentified developer: right-click the app and choose **Open** the first time. To distribute it widely, sign it with an Apple Developer ID (`SIGN_ID="Developer ID Application: …" ./packaging/macos/build_dmg.sh`) and notarize it. The DMG runs on Apple Silicon only; build on an Intel Mac for an Intel version.

### Windows `.exe` installer (build on Windows)
A Windows build can't be made on a Mac. Either:
- **GitHub Actions (easiest):** push this repo to GitHub and run the **Build installers** workflow (`.github/workflows/build.yml`), or push a `v1.0.0` tag. It builds both the `.dmg` and `MobileRescue-<version>-windows-setup.exe` and attaches them as downloadable artifacts.
- **On a Windows PC:** install Python, [MSYS2](https://www.msys2.org) and [Inno Setup 6](https://jrsoftware.org/isinfo.php). Then run `bash packaging/windows/collect_msys2_tools.sh build/ios-tools` in an MSYS2 UCRT64 shell, followed by `powershell -ExecutionPolicy Bypass -File packaging\windows\build_windows.ps1 -IosToolsDir build\ios-tools`.

On Windows, iPhone support also needs Apple's USB driver: install **Apple Devices** (Microsoft Store) or iTunes. The installer reminds users of this.

## Tests

```bash
python3 -m unittest discover -s tests
```
The tests build a synthetic iOS backup and check every exporter, plus the Android output parsers and health rules.

## Limits

- Android SMS and call-log export use `content query` over adb. Some recent Android versions and OEM skins deny this; the app reports it and carries on. App-private data (`/data/data`) needs root and isn't read.
- iOS backups from iOS 9 or earlier (`Manifest.mbdb`) aren't supported.
- Deleted-data carving (recovering already-deleted records) isn't implemented.
