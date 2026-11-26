"""Command-line interface. Run `mobilerescue --help`."""
from __future__ import annotations

import argparse
import getpass
import json
import sys
from pathlib import Path

from . import __version__, android, ios, ios_backup, report, util

DEFAULT_OUT = str(Path.home() / "MobileRescue")


def _confirm(msg: str, yes: bool) -> bool:
    if yes:
        return True
    return input(f"{msg}\nType YES to continue: ").strip() == "YES"


def _pick_ios(udid: str | None) -> str:
    if udid:
        return udid
    devs = ios.list_devices()
    if not devs:
        sys.exit("No iOS device found. Connect via USB, unlock it and tap 'Trust'.")
    return devs[0]


def _pick_android(serial: str | None) -> str:
    if serial:
        return serial
    devs = [d for d in android.list_devices() if d["state"] == "device"]
    if not devs:
        sys.exit("No authorised Android device. Enable USB debugging and accept the prompt on the phone.")
    return devs[0]["serial"]


def cmd_doctor(a):
    d = util.doctor()
    print(f"OS: {d['os']}   Python: {d['python']}")
    for plat, info in d["platforms"].items():
        print(f"\n{plat.upper()} tools:")
        for t, p in info["tools"].items():
            print(f"  {'OK ' if p else '-- '} {t:22} {p or 'missing'}")
        if not all(info["tools"].values()):
            print(f"  install: {info['install']}")


def cmd_devices(a):
    print("iOS:")
    for u in ios.list_devices():
        print(f"  {u}")
    for r in ios.list_recovery_devices():
        print(f"  [recovery/DFU] {r.splitlines()[0] if r else ''}")
    print("Android:")
    for d in android.list_devices():
        print(f"  {d['serial']:20} {d['state']:12} {d.get('model', '')}")
    for s in android.list_fastboot_devices():
        print(f"  {s:20} fastboot")


def cmd_diagnose(a):
    if a.platform == "ios":
        r = ios.diagnose(_pick_ios(a.id), log=print)
    else:
        r = android.diagnose(_pick_android(a.id), log=print)
    print()
    print(report.to_text(r))
    jp, hp = report.save(r, a.out)
    print(f"\nSaved {hp}\n      {jp}")


def cmd_ios(a):
    log = print
    if a.action == "backup":
        p = ios.backup(_pick_ios(a.id), a.out, full=True, log=log)
        print(f"Backup stored in {p}")
    elif a.action == "restore":
        if not _confirm("Restoring a backup REPLACES the data currently on the device. "
                        "Turn off Find My iPhone first.", a.yes):
            return
        ios.restore_backup(_pick_ios(a.id), a.path, password=a.password, source_udid=a.source, log=log)
    elif a.action == "crashlogs":
        print(ios.crash_reports(_pick_ios(a.id), a.out, log))
    elif a.action == "syslog":
        print(ios.syslog_capture(_pick_ios(a.id), str(Path(a.out) / "syslog.txt"), a.seconds))
    elif a.action == "apps":
        print("\n".join(ios.apps(_pick_ios(a.id))))
    elif a.action == "pair":
        print(ios.pair(_pick_ios(a.id)))
    elif a.action == "enter-recovery":
        print(ios.enter_recovery(_pick_ios(a.id)))
    elif a.action == "exit-recovery":
        ios.exit_recovery(log)
    elif a.action == "firmware":
        warn = ("FACTORY RESTORE: this ERASES everything on the device and installs iOS."
                if a.erase else "Reinstall iOS keeping data (update mode). Make a backup first.")
        if _confirm(warn, a.yes):
            ios.firmware_restore(a.id, erase=a.erase, ipsw=a.ipsw, log=log)


def _open_backup(a) -> ios_backup.Backup:
    path = a.backup
    if not path:
        found = list(ios_backup.find_backups())
        if not found:
            sys.exit("No iOS backups found. Pass --backup PATH.")
        path = str(found[-1])
    try:
        return ios_backup.Backup(path, password=a.password)
    except PermissionError:
        return ios_backup.Backup(path, password=getpass.getpass("Backup password: "))


def cmd_backup(a):
    if a.action == "list":
        for p in ios_backup.find_backups():
            try:
                with ios_backup.Backup(p) as b:
                    s = b.summary()
                print(f"{p}\n   {s['device_name']} {s['product_type']} iOS {s['ios_version']} - {s['last_backup']}"
                      f" - {s['file_count']} files")
            except PermissionError:
                print(f"{p}\n   (encrypted)")
            except Exception as e:
                print(f"{p}\n   unreadable: {e}")
        return
    with _open_backup(a) as b:
        if a.action == "info":
            print(json.dumps(b.summary(), indent=2))
        elif a.action == "domains":
            for d, n in b.domains():
                print(f"{n:8}  {d}")
        elif a.action == "ls":
            for e in b.entries(a.domain, a.path, limit=a.limit):
                print(f"{e.size or '':>10}  {e.domain}  {e.path}")
        elif a.action == "extract":
            b.extract(a.out, a.domain, a.path, log=print)
        else:
            fn = {"messages": b.export_messages, "contacts": b.export_contacts, "calls": b.export_calls,
                  "notes": b.export_notes, "photos": b.export_photos, "safari": b.export_safari_history,
                  "all": b.export_all}[a.action]
            res = fn(str(Path(a.out) / a.action) if a.action != "all" else a.out, log=print)
            if isinstance(res, dict):
                print(json.dumps(res, indent=2))


def cmd_android(a):
    s = _pick_android(a.id) if a.action not in ("sideload", "fastboot-info", "fastboot-reboot") else a.id
    log = print
    if a.action == "export":
        print(json.dumps(android.export_all(s, a.out, log), indent=2))
    elif a.action == "media":
        android.pull_media(s, a.out, log=log)
    elif a.action == "pull":
        android.pull(s, a.remote, a.out, log)
    elif a.action == "contacts":
        android.export_contacts(s, a.out, log)
    elif a.action == "sms":
        android.export_sms(s, a.out, log)
    elif a.action == "calls":
        android.export_calls(s, a.out, log)
    elif a.action == "apks":
        android.backup_apks(s, a.out, log=log)
    elif a.action == "install":
        android.install_apks(s, a.local, log)
    elif a.action == "push":
        android.push(s, a.local, a.remote or "/sdcard/Restored", log)
    elif a.action == "bugreport":
        print(android.bugreport(s, a.out, log))
    elif a.action == "logcat":
        print(android.logcat(s, str(Path(a.out) / "logcat.txt")))
    elif a.action == "reboot":
        print(android.reboot(s, a.mode or ""))
    elif a.action == "sideload":
        if _confirm("Sideload installs the firmware zip from recovery ('Apply update from ADB'). "
                    "Only use official OTA files for your exact model.", a.yes):
            android.sideload(s, a.local, log)
    elif a.action == "fastboot-info":
        print(android.fastboot_info(s))
    elif a.action == "fastboot-reboot":
        print(android.fastboot_reboot(s))


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="mobilerescue", description="Diagnose, back up, restore and retrieve data "
                                "from iOS and Android devices you own.")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd")

    sub.add_parser("gui", help="open the desktop app (default)")
    sub.add_parser("doctor", help="check that adb / libimobiledevice are installed").set_defaults(fn=cmd_doctor)
    sub.add_parser("devices", help="list connected devices").set_defaults(fn=cmd_devices)

    d = sub.add_parser("diagnose", help="health report (battery, storage, OS, security)")
    d.add_argument("platform", choices=["ios", "android"])
    d.add_argument("--id", help="UDID / serial (default: first device)")
    d.add_argument("--out", default=str(Path(DEFAULT_OUT) / "reports"))
    d.set_defaults(fn=cmd_diagnose)

    i = sub.add_parser("ios", help="live iPhone/iPad operations")
    i.add_argument("action", choices=["backup", "restore", "crashlogs", "syslog", "apps", "pair",
                                      "enter-recovery", "exit-recovery", "firmware"])
    i.add_argument("--id")
    i.add_argument("--out", default=str(Path(DEFAULT_OUT) / "ios"))
    i.add_argument("--path", help="backup folder to restore from (the folder that CONTAINS the UDID folder)")
    i.add_argument("--source", help="UDID of the backup to restore if different from the target device")
    i.add_argument("--password", help="backup password for encrypted backups")
    i.add_argument("--seconds", type=int, default=30)
    i.add_argument("--erase", action="store_true", help="firmware: factory restore (wipes the device)")
    i.add_argument("--ipsw", help="firmware: local .ipsw file (default: download latest signed)")
    i.add_argument("--yes", action="store_true", help="skip confirmation prompts")
    i.set_defaults(fn=cmd_ios)

    b = sub.add_parser("backup", help="read an iOS backup on this computer (no device needed)")
    b.add_argument("action", choices=["list", "info", "domains", "ls", "extract", "messages", "contacts",
                                      "calls", "notes", "photos", "safari", "all"])
    b.add_argument("--backup", help="backup folder (default: newest found)")
    b.add_argument("--password")
    b.add_argument("--domain", default="%", help="SQL LIKE filter, e.g. CameraRollDomain or AppDomain-com.whatsapp%%")
    b.add_argument("--path", default="%", help="SQL LIKE filter on relative path, e.g. %%.jpg")
    b.add_argument("--limit", type=int)
    b.add_argument("--out", default=str(Path(DEFAULT_OUT) / "ios-export"))
    b.set_defaults(fn=cmd_backup)

    an = sub.add_parser("android", help="live Android operations")
    an.add_argument("action", choices=["export", "media", "pull", "contacts", "sms", "calls", "apks", "install",
                                       "push", "bugreport", "logcat", "reboot", "sideload", "fastboot-info",
                                       "fastboot-reboot"])
    an.add_argument("--id")
    an.add_argument("--out", default=str(Path(DEFAULT_OUT) / "android"))
    an.add_argument("--remote", help="device path, e.g. /sdcard/DCIM")
    an.add_argument("--local", help="local file/folder (push, install, sideload)")
    an.add_argument("--mode", choices=["recovery", "bootloader", "sideload"])
    an.add_argument("--yes", action="store_true")
    an.set_defaults(fn=cmd_android)
    return p


def main(argv=None):
    if sys.stdout is None:  # windowed Windows build: no console attached
        import os
        sys.stdout = sys.stderr = open(os.devnull, "w")
    args = build_parser().parse_args(argv)
    if not args.cmd or args.cmd == "gui":
        from .gui import run
        run()
        return
    try:
        args.fn(args)
    except (util.ToolMissing, util.CommandFailed, FileNotFoundError, PermissionError, RuntimeError, ValueError) as e:
        sys.exit(f"Error: {e}")
    except KeyboardInterrupt:
        sys.exit("Cancelled")
