"""Live iOS device operations via libimobiledevice.

Requires the device to be unlocked and to have trusted this computer
("Trust This Computer?" prompt). Nothing here bypasses a passcode.
"""
from __future__ import annotations

import plistlib
from datetime import datetime
from pathlib import Path
from typing import Callable

from . import util

Log = Callable[[str], None] | None


def _plist(text: str):
    start = text.find("<?xml")
    if start < 0:
        start = text.find("<plist")
    if start < 0:
        raise ValueError("no plist in output")
    return plistlib.loads(text[start:].encode("utf-8"))


def list_devices() -> list[str]:
    if not util.which("idevice_id"):
        return []
    out = util.run_stdout(["idevice_id", "-l"], timeout=15, check=False)
    return [line.strip() for line in out.splitlines() if line.strip()]


def list_recovery_devices() -> list[str]:
    """Devices in Recovery/DFU mode (not visible to idevice_id)."""
    if not util.which("irecovery"):
        return []
    out = util.run(["irecovery", "-q"], timeout=10, check=False)
    if "ECID" not in out:
        return []
    return [out.strip()]


def info(udid: str, domain: str | None = None) -> dict:
    args = ["ideviceinfo", "-u", udid, "-x"]
    if domain:
        args += ["-q", domain]
    return _plist(util.run_stdout(args, timeout=30))


def pair_status(udid: str) -> str:
    out = util.run(["idevicepair", "-u", udid, "validate"], timeout=20, check=False)
    return out.strip()


def pair(udid: str) -> str:
    return util.run(["idevicepair", "-u", udid, "pair"], timeout=60, check=False).strip()


def battery_ioreg(udid: str) -> dict:
    out = util.run_stdout(["idevicediagnostics", "-u", udid, "ioregentry", "AppleSmartBattery"], timeout=30)
    data = _plist(out)
    return data.get("IORegistry", data)


def battery_health(ioreg: dict) -> dict:
    design = ioreg.get("DesignCapacity")
    full = (ioreg.get("AppleRawMaxCapacity") or ioreg.get("NominalChargeCapacity")
            or (ioreg.get("BatteryData") or {}).get("MaxCapacity"))
    res = {
        "cycle_count": ioreg.get("CycleCount"),
        "design_capacity_mAh": design,
        "full_charge_capacity_mAh": full,
        "temperature_c": round(ioreg["Temperature"] / 100, 1) if isinstance(ioreg.get("Temperature"), int) else None,
        "is_charging": ioreg.get("IsCharging"),
        "external_connected": ioreg.get("ExternalConnected"),
    }
    if design and full:
        res["health_percent"] = round(100 * full / design, 1)
    return res


def diagnose(udid: str, log: Log = None) -> dict:
    """Collect a health snapshot of a connected iPhone/iPad."""
    log = log or (lambda s: None)
    report: dict = {"platform": "ios", "id": udid, "collected_at": datetime.now().isoformat(timespec="seconds"),
                    "checks": [], "errors": []}

    def attempt(name, fn):
        try:
            log(f"  - {name}")
            return fn()
        except Exception as e:  # keep going; partial reports are still useful
            report["errors"].append(f"{name}: {e}")
            return None

    report["pairing"] = attempt("pairing", lambda: pair_status(udid))
    base = attempt("device info", lambda: info(udid)) or {}
    report["device"] = {k: base.get(k) for k in (
        "DeviceName", "ProductType", "ProductVersion", "BuildVersion", "SerialNumber", "ModelNumber",
        "HardwareModel", "CPUArchitecture", "ActivationState", "PasswordProtected", "WiFiAddress",
        "BluetoothAddress", "RegionInfo", "TimeZone", "PhoneNumber", "InternationalMobileEquipmentIdentity",
    ) if k in base}

    disk = attempt("storage", lambda: info(udid, "com.apple.disk_usage")) or {}
    if disk.get("TotalDataCapacity"):
        total, avail = disk["TotalDataCapacity"], disk.get("TotalDataAvailable", 0)
        report["storage"] = {"total_gb": round(total / 1e9, 1), "free_gb": round(avail / 1e9, 1),
                             "free_percent": round(100 * avail / total, 1)}

    batt = attempt("battery", lambda: info(udid, "com.apple.mobile.battery")) or {}
    report["battery"] = {"level_percent": batt.get("BatteryCurrentCapacity"),
                         "charging": batt.get("BatteryIsCharging")}
    ioreg = attempt("battery health", lambda: battery_ioreg(udid))
    if ioreg:
        report["battery"].update(battery_health(ioreg))

    bk = attempt("backup settings", lambda: info(udid, "com.apple.mobile.backup")) or {}
    report["backup"] = {"encryption_enabled": bk.get("WillEncrypt"), "last_cloud_backup": str(bk.get("LastCloudBackupDate", ""))}

    report["checks"] = evaluate(report)
    return report


def evaluate(r: dict) -> list[dict]:
    checks = []

    def add(level, msg):
        checks.append({"level": level, "message": msg})

    b = r.get("battery") or {}
    h = b.get("health_percent")
    if h is not None:
        add("warn" if h < 80 else "ok", f"Battery health {h}% ({b.get('cycle_count')} cycles)"
            + (" - below 80%, replacement recommended" if h < 80 else ""))
    if (b.get("temperature_c") or 0) > 40:
        add("warn", f"Battery temperature high: {b['temperature_c']} C")
    s = r.get("storage") or {}
    if s:
        add("warn" if s["free_percent"] < 10 else "ok",
            f"Storage free {s['free_gb']} GB of {s['total_gb']} GB ({s['free_percent']}%)")
    d = r.get("device") or {}
    if d.get("ActivationState") and d["ActivationState"] != "Activated":
        add("warn", f"Activation state: {d['ActivationState']}")
    if r.get("pairing") and "SUCCESS" not in r["pairing"].upper():
        add("error", "Device is not paired/trusted - unlock it and tap 'Trust'")
    if (r.get("backup") or {}).get("encryption_enabled") is False:
        add("info", "Local backups are not encrypted (Health/Keychain data will be excluded)")
    for e in r.get("errors", []):
        add("info", f"Could not read {e}")
    return checks


# ---- backup / restore -------------------------------------------------------

def backup(udid: str, dest: str, full: bool = True, log: Log = None) -> Path:
    out = util.ensure_dir(dest)
    args = ["idevicebackup2", "-u", udid, "backup"]
    if full:
        args.append("--full")
    args.append(str(out))
    util.stream(args, log)
    return out / udid


def restore_backup(udid: str, backup_dir: str, password: str | None = None, source_udid: str | None = None,
                   log: Log = None) -> None:
    """Restore a local backup to the device. Find My iPhone must be off."""
    args = ["idevicebackup2", "-u", udid]
    if source_udid:
        args += ["-s", source_udid]
    args += ["restore", "--system", "--settings", "--reboot"]
    if password:
        args += ["--password", password]
    args.append(str(Path(backup_dir).expanduser()))
    util.stream(args, log)


def crash_reports(udid: str, dest: str, log: Log = None) -> Path:
    out = util.ensure_dir(dest)
    util.stream(["idevicecrashreport", "-u", udid, "-e", str(out)], log)
    return out


def syslog_capture(udid: str, dest: str, seconds: int = 30) -> Path:
    import subprocess
    out = Path(dest).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "wb") as fh:
        p = subprocess.Popen([util.require("idevicesyslog"), "-u", udid], stdout=fh, stderr=subprocess.STDOUT, **util.NO_WINDOW)
        try:
            p.wait(timeout=seconds)
        except subprocess.TimeoutExpired:
            p.terminate()
            p.wait(5)
    return out


def apps(udid: str) -> list[str]:
    out = util.run(["ideviceinstaller", "-u", udid, "-l"], timeout=60, check=False)
    return [line for line in out.splitlines() if line and not line.startswith(("Total", "CFBundle"))]


# ---- firmware / recovery ----------------------------------------------------

def enter_recovery(udid: str) -> str:
    return util.run(["ideviceenterrecovery", udid], timeout=30, check=False)


def exit_recovery(log: Log = None) -> None:
    """Fix a device stuck in Recovery mode by telling iBoot to boot normally."""
    for cmd in (["irecovery", "-c", "setenv auto-boot true"], ["irecovery", "-c", "saveenv"],
                ["irecovery", "-c", "reboot"]):
        (log or print)(" ".join(cmd))
        util.run(cmd, timeout=30, check=False)


def firmware_restore(udid: str | None, erase: bool, ipsw: str | None = None, log: Log = None) -> None:
    """Reinstall iOS. erase=True wipes ALL data (factory restore); erase=False is an update-style reinstall.

    Without an IPSW path the latest signed firmware is downloaded automatically.
    """
    args = ["idevicerestore"]
    if udid:
        args += ["-u", udid]
    if erase:
        args.append("-e")
    args += [ipsw] if ipsw else ["-l"]
    util.stream(args, log)
