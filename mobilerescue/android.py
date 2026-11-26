"""Live Android device operations via adb / fastboot.

Requires USB debugging enabled (Settings > Developer options) and the
'Allow USB debugging?' prompt accepted. Nothing here bypasses a lock screen.
"""
from __future__ import annotations

import re
import shlex
from datetime import datetime
from pathlib import Path
from typing import Callable

from . import util

Log = Callable[[str], None] | None

MEDIA_FOLDERS = ["DCIM", "Pictures", "Movies", "Music", "Download", "Documents", "Recordings",
                 "WhatsApp/Media", "Android/media/com.whatsapp/WhatsApp/Media", "Telegram"]


def adb(serial: str | None, *args: str, timeout: float | None = 60, check: bool = True) -> str:
    base = ["adb"] + (["-s", serial] if serial else [])
    return util.run_stdout([*base, *args], timeout=timeout, check=check)


def shell(serial: str, cmd: str, timeout: float | None = 60, check: bool = False) -> str:
    return adb(serial, "shell", cmd, timeout=timeout, check=check)


# ---- parsing helpers (pure, unit-tested) -------------------------------------

def parse_devices(text: str) -> list[dict]:
    devs = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith(("List of devices", "*")):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        d = {"serial": parts[0], "state": parts[1]}
        for p in parts[2:]:
            if ":" in p:
                k, v = p.split(":", 1)
                d[k] = v
        devs.append(d)
    return devs


def parse_getprop(text: str) -> dict:
    return dict(re.findall(r"^\[([^\]]+)\]: \[(.*)\]\s*$", text, re.M))


def parse_kv_block(text: str) -> dict:
    out = {}
    for line in text.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            out[k.strip()] = v.strip()
    return out


def parse_df(text: str) -> list[dict]:
    rows = []
    lines = [line for line in text.splitlines() if line.strip()]
    for line in lines[1:]:
        p = line.split()
        if len(p) >= 6:
            rows.append({"filesystem": p[0], "size_kb": _int(p[1]), "used_kb": _int(p[2]),
                         "avail_kb": _int(p[3]), "use": p[4], "mount": p[5]})
    return rows


def parse_content_rows(text: str) -> list[dict]:
    """Parse `content query` output: 'Row: 0 a=1, b=hello, world, c=NULL'."""
    rows = []
    for line in text.splitlines():
        m = re.match(r"Row: \d+ (.*)$", line)
        if not m:
            if rows and line and not line.startswith(("Error", "java.")):
                # continuation of a multi-line value (e.g. SMS body with newlines)
                last_key = list(rows[-1])[-1]
                rows[-1][last_key] += "\n" + line
            continue
        parts = re.split(r", (?=[A-Za-z_][A-Za-z0-9_]*=)", m.group(1))
        row = {}
        for part in parts:
            k, _, v = part.partition("=")
            row[k] = "" if v == "NULL" else v
        rows.append(row)
    return rows


def _int(s: str) -> int | None:
    try:
        return int(s)
    except ValueError:
        return None


# ---- discovery & diagnostics ----------------------------------------------

def list_devices() -> list[dict]:
    if not util.which("adb"):
        return []
    return parse_devices(adb(None, "devices", "-l", timeout=20, check=False))


def list_fastboot_devices() -> list[str]:
    if not util.which("fastboot"):
        return []
    out = util.run(["fastboot", "devices"], timeout=10, check=False)
    return [line.split()[0] for line in out.splitlines() if line.strip() and "fastboot" in line]


def props(serial: str) -> dict:
    return parse_getprop(shell(serial, "getprop"))


def diagnose(serial: str, log: Log = None) -> dict:
    log = log or (lambda s: None)
    r: dict = {"platform": "android", "id": serial, "collected_at": datetime.now().isoformat(timespec="seconds"),
               "errors": []}

    def attempt(name, fn):
        try:
            log(f"  - {name}")
            return fn()
        except Exception as e:
            r["errors"].append(f"{name}: {e}")
            return None

    p = attempt("properties", lambda: props(serial)) or {}
    r["device"] = {
        "manufacturer": p.get("ro.product.manufacturer"), "model": p.get("ro.product.model"),
        "device": p.get("ro.product.device"), "android_version": p.get("ro.build.version.release"),
        "sdk": p.get("ro.build.version.sdk"), "security_patch": p.get("ro.build.version.security_patch"),
        "build": p.get("ro.build.display.id"), "serial": p.get("ro.serialno") or serial,
        "bootloader": p.get("ro.bootloader"), "baseband": p.get("gsm.version.baseband"),
        "encryption": p.get("ro.crypto.state"), "verified_boot": p.get("ro.boot.verifiedbootstate"),
        "flash_locked": p.get("ro.boot.flash.locked"), "abi": p.get("ro.product.cpu.abi"),
    }
    b = attempt("battery", lambda: parse_kv_block(shell(serial, "dumpsys battery"))) or {}
    health_map = {"1": "unknown", "2": "good", "3": "overheat", "4": "dead", "5": "over voltage",
                  "6": "failure", "7": "cold"}
    r["battery"] = {
        "level_percent": _int(b.get("level", "")), "health": health_map.get(b.get("health", ""), b.get("health")),
        "temperature_c": (_int(b.get("temperature", "")) or 0) / 10 if b.get("temperature") else None,
        "voltage_mv": _int(b.get("voltage", "")), "charging": b.get("status") == "2",
        "technology": b.get("technology"),
    }
    cyc = attempt("battery cycles", lambda: shell(serial, "cat /sys/class/power_supply/battery/cycle_count").strip())
    if cyc and cyc.isdigit():
        r["battery"]["cycle_count"] = int(cyc)
    df = attempt("storage", lambda: parse_df(shell(serial, "df -k /data /sdcard"))) or []
    data = next((d for d in df if d["mount"] in ("/data", "/storage/emulated", "/sdcard")), None)
    if data and data["size_kb"]:
        r["storage"] = {"total_gb": round(data["size_kb"] / 1e6, 1), "free_gb": round(data["avail_kb"] / 1e6, 1),
                        "free_percent": round(100 * data["avail_kb"] / data["size_kb"], 1)}
    mem = attempt("memory", lambda: parse_kv_block(shell(serial, "cat /proc/meminfo"))) or {}
    if mem.get("MemTotal"):
        r["memory"] = {"total_mb": int(mem["MemTotal"].split()[0]) // 1024,
                       "available_mb": int(mem.get("MemAvailable", "0 kB").split()[0]) // 1024}
    up = attempt("uptime", lambda: shell(serial, "uptime").strip())
    r["uptime"] = up
    pk = attempt("apps", lambda: shell(serial, "pm list packages -3")) or ""
    r["third_party_apps"] = len([x for x in pk.splitlines() if x.startswith("package:")])
    crashes = attempt("recent crashes", lambda: shell(serial, "logcat -d -b crash -t 200"))
    r["recent_crash_lines"] = len([x for x in (crashes or "").splitlines()
                                   if x.strip() and "beginning of" not in x])
    r["checks"] = evaluate(r)
    return r


def evaluate(r: dict) -> list[dict]:
    checks = []

    def add(level, msg):
        checks.append({"level": level, "message": msg})

    b = r.get("battery") or {}
    if b.get("health") and b["health"] != "good":
        add("warn", f"Battery health reported as '{b['health']}'")
    elif b.get("health"):
        add("ok", "Battery health: good" + (f" ({b['cycle_count']} cycles)" if b.get("cycle_count") else ""))
    if (b.get("temperature_c") or 0) > 42:
        add("warn", f"Battery temperature high: {b['temperature_c']} C")
    s = r.get("storage")
    if s:
        add("warn" if s["free_percent"] < 10 else "ok",
            f"Storage free {s['free_gb']} GB of {s['total_gb']} GB ({s['free_percent']}%)")
    m = r.get("memory")
    if m and m["total_mb"] and m["available_mb"] / m["total_mb"] < 0.1:
        add("warn", f"Low available RAM: {m['available_mb']} MB of {m['total_mb']} MB")
    d = r.get("device") or {}
    if d.get("verified_boot") and d["verified_boot"] != "green":
        add("warn", f"Verified boot state is '{d['verified_boot']}' (modified/unlocked system)")
    patch = d.get("security_patch")
    if patch:
        try:
            age = (datetime.now() - datetime.strptime(patch, "%Y-%m-%d")).days
            add("warn" if age > 365 else "ok", f"Security patch {patch} ({age} days old)")
        except ValueError:
            pass
    if r.get("recent_crash_lines", 0) > 0:
        add("info", f"{r['recent_crash_lines']} lines in the crash log buffer - save a bugreport for details")
    for e in r.get("errors", []):
        add("info", f"Could not read {e}")
    return checks


# ---- data retrieval ---------------------------------------------------------

def pull(serial: str, remote: str, dest: str, log: Log = None) -> Path:
    out = util.ensure_dir(dest)
    util.stream(["adb", "-s", serial, "pull", "-a", remote, str(out)], log, check=False)
    return out


def pull_media(serial: str, dest: str, folders: list[str] | None = None, log: Log = None) -> Path:
    out = util.ensure_dir(dest)
    log = log or print
    for f in folders or MEDIA_FOLDERS:
        remote = f"/sdcard/{f}"
        exists = shell(serial, f"[ -d {shlex.quote(remote)} ] && echo yes").strip()
        if exists != "yes":
            continue
        log(f"Pulling {remote} ...")
        target = util.ensure_dir(out / Path(f).parent) if "/" in f else out
        pull(serial, remote, str(target), log)
    return out


def _content_query(serial: str, uri: str, projection: list[str], sort: str | None = None) -> list[dict]:
    cmd = f"content query --uri {uri} --projection {':'.join(projection)}"
    if sort:
        cmd += f" --sort {shlex.quote(sort)}"
    out = shell(serial, cmd, timeout=180)
    if "Permission Denial" in out or "SecurityException" in out:
        raise PermissionError(f"Android denied access to {uri} over adb on this device/version")
    return parse_content_rows(out)


def _write_csv(path: Path, rows: list[dict], fields: list[str], transform=None):
    import csv
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(transform(r) if transform else r)


def _ms(v: str) -> str:
    try:
        return datetime.fromtimestamp(int(v) / 1000).strftime("%Y-%m-%d %H:%M:%S")
    except (ValueError, TypeError, OSError):
        return v or ""


def export_contacts(serial: str, dest: str, log: Log = None) -> Path:
    rows = _content_query(serial, "content://com.android.contacts/data",
                          ["contact_id", "display_name", "mimetype", "data1"])
    people: dict[str, dict] = {}
    for r in rows:
        p = people.setdefault(r.get("contact_id", ""), {"name": r.get("display_name", ""), "phones": [], "emails": []})
        mt = r.get("mimetype", "")
        if mt.endswith("phone_v2"):
            p["phones"].append(r.get("data1", ""))
        elif mt.endswith("email_v2"):
            p["emails"].append(r.get("data1", ""))
    out = util.ensure_dir(dest)
    vcf = out / "contacts.vcf"
    with open(vcf, "w", encoding="utf-8") as fh:
        for p in people.values():
            fh.write(f"BEGIN:VCARD\r\nVERSION:3.0\r\nFN:{p['name'] or '(no name)'}\r\n")
            for ph in dict.fromkeys(p["phones"]):
                fh.write(f"TEL;TYPE=CELL:{ph}\r\n")
            for em in dict.fromkeys(p["emails"]):
                fh.write(f"EMAIL:{em}\r\n")
            fh.write("END:VCARD\r\n")
    if log:
        log(f"Exported {len(people)} contacts to {vcf}")
    return vcf


def export_sms(serial: str, dest: str, log: Log = None) -> Path:
    rows = _content_query(serial, "content://sms", ["date", "address", "type", "read", "body"], "date ASC")
    kinds = {"1": "received", "2": "sent", "3": "draft", "4": "outbox", "5": "failed", "6": "queued"}
    path = util.ensure_dir(dest) / "sms.csv"
    _write_csv(path, rows, ["date", "address", "type", "read", "body"],
               lambda r: {**r, "date": _ms(r.get("date", "")), "type": kinds.get(r.get("type", ""), r.get("type"))})
    if log:
        log(f"Exported {len(rows)} SMS to {path}")
    return path


def export_calls(serial: str, dest: str, log: Log = None) -> Path:
    rows = _content_query(serial, "content://call_log/calls", ["date", "number", "name", "type", "duration"],
                          "date ASC")
    kinds = {"1": "incoming", "2": "outgoing", "3": "missed", "4": "voicemail", "5": "rejected", "6": "blocked"}
    path = util.ensure_dir(dest) / "call_log.csv"
    _write_csv(path, rows, ["date", "number", "name", "type", "duration"],
               lambda r: {**r, "date": _ms(r.get("date", "")), "type": kinds.get(r.get("type", ""), r.get("type"))})
    if log:
        log(f"Exported {len(rows)} calls to {path}")
    return path


def packages(serial: str, third_party: bool = True) -> list[str]:
    out = shell(serial, "pm list packages" + (" -3" if third_party else ""))
    return sorted(x.split(":", 1)[1].strip() for x in out.splitlines() if x.startswith("package:"))


def backup_apks(serial: str, dest: str, pkgs: list[str] | None = None, log: Log = None) -> Path:
    out = util.ensure_dir(dest)
    log = log or print
    for pkg in pkgs or packages(serial):
        paths = [x.split(":", 1)[1].strip() for x in shell(serial, f"pm path {pkg}").splitlines()
                 if x.startswith("package:")]
        if not paths:
            continue
        target = util.ensure_dir(out / pkg)
        for p in paths:
            adb(serial, "pull", p, str(target / Path(p).name), timeout=600, check=False)
        log(f"  saved {pkg} ({len(paths)} apk)")
    return out


def export_all(serial: str, dest: str, log: Log = None) -> dict:
    out = util.ensure_dir(dest)
    res = {}
    for name, fn in (("contacts", export_contacts), ("sms", export_sms), ("calls", export_calls)):
        try:
            res[name] = str(fn(serial, str(out / name), log))
        except Exception as e:
            res[name] = f"skipped: {e}"
            if log:
                log(f"{name}: skipped ({e})")
    res["media"] = str(pull_media(serial, str(out / "media"), log=log))
    return res


def bugreport(serial: str, dest: str, log: Log = None) -> Path:
    out = util.ensure_dir(dest)
    path = out / f"bugreport-{util.safe_name(serial)}-{datetime.now():%Y%m%d-%H%M%S}.zip"
    util.stream(["adb", "-s", serial, "bugreport", str(path)], log)
    return path


def logcat(serial: str, dest: str) -> Path:
    path = Path(dest).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(adb(serial, "logcat", "-d", timeout=120, check=False), encoding="utf-8")
    return path


# ---- restore ----------------------------------------------------------------

def push(serial: str, local: str, remote: str = "/sdcard/Restored", log: Log = None) -> None:
    shell(serial, f"mkdir -p {shlex.quote(remote)}")
    util.stream(["adb", "-s", serial, "push", str(Path(local).expanduser()), remote], log)
    # Ask the media scanner to index restored photos/music
    shell(serial, f"am broadcast -a android.intent.action.MEDIA_SCANNER_SCAN_FILE -d file://{remote}")


def install_apks(serial: str, folder: str, log: Log = None) -> None:
    """Reinstall apps saved by backup_apks (handles split APKs)."""
    log = log or print
    root = Path(folder).expanduser()
    dirs = [d for d in root.iterdir() if d.is_dir()] if not list(root.glob("*.apk")) else [root]
    for d in dirs:
        apks = sorted(str(p) for p in d.glob("*.apk"))
        if not apks:
            continue
        cmd = ["adb", "-s", serial] + (["install-multiple", "-r"] if len(apks) > 1 else ["install", "-r"]) + apks
        try:
            util.run(cmd, timeout=600)
            log(f"  installed {d.name}")
        except Exception as e:
            log(f"  failed {d.name}: {e}")


def sideload(serial: str | None, ota_zip: str, log: Log = None) -> None:
    """Install an official OTA/firmware zip with the device in recovery 'Apply update from ADB'."""
    util.stream(["adb"] + (["-s", serial] if serial else []) + ["sideload", str(Path(ota_zip).expanduser())], log)


def reboot(serial: str, mode: str = "") -> str:
    """mode: '' (normal), 'recovery', 'bootloader', 'sideload'."""
    return adb(serial, "reboot", *([mode] if mode else []), timeout=30, check=False)


def fastboot_info(serial: str | None = None) -> str:
    return util.run(["fastboot"] + (["-s", serial] if serial else []) + ["getvar", "all"], timeout=30, check=False)


def fastboot_reboot(serial: str | None = None) -> str:
    return util.run(["fastboot"] + (["-s", serial] if serial else []) + ["reboot"], timeout=30, check=False)
