"""Tkinter desktop app (no third-party dependencies)."""
from __future__ import annotations

import queue
import subprocess
import sys
import threading
import traceback
import webbrowser
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from . import __version__, android, ios, ios_backup, report, util


def _open_path(p: Path | str):
    p = str(p)
    if sys.platform == "darwin":
        subprocess.Popen(["open", p])
    elif sys.platform.startswith("win"):
        import os
        os.startfile(p)  # type: ignore[attr-defined]
    else:
        subprocess.Popen(["xdg-open", p])


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(f"MobileRescue {__version__} - iOS & Android diagnose / restore / retrieve")
        self.geometry("1100x760")
        self.minsize(900, 600)
        self.q: queue.Queue = queue.Queue()
        self.busy = False
        self.out_dir = tk.StringVar(value=str(Path.home() / "MobileRescue"))
        self.backup_obj: ios_backup.Backup | None = None
        self.last_report: dict | None = None

        style = ttk.Style(self)
        if "aqua" not in style.theme_names() and "clam" in style.theme_names():
            style.theme_use("clam")

        top = ttk.Frame(self, padding=(10, 8))
        top.pack(fill="x")
        ttk.Label(top, text="Output folder:").pack(side="left")
        ttk.Entry(top, textvariable=self.out_dir, width=60).pack(side="left", padx=6)
        ttk.Button(top, text="Choose…", command=self._choose_out).pack(side="left")
        ttk.Button(top, text="Open", command=lambda: _open_path(util.ensure_dir(self.out_dir.get()))).pack(side="left", padx=4)

        paned = ttk.PanedWindow(self, orient="vertical")
        paned.pack(fill="both", expand=True, padx=10)
        self.nb = ttk.Notebook(paned)
        paned.add(self.nb, weight=4)

        logf = ttk.Frame(paned)
        paned.add(logf, weight=1)
        bar = ttk.Frame(logf)
        bar.pack(fill="x")
        ttk.Label(bar, text="Activity log").pack(side="left")
        self.progress = ttk.Progressbar(bar, mode="indeterminate", length=200)
        self.progress.pack(side="right")
        self.status = ttk.Label(bar, text="Ready")
        self.status.pack(side="right", padx=8)
        self.log_text = tk.Text(logf, height=9, wrap="word", font=("Menlo", 11))
        self.log_text.pack(fill="both", expand=True, pady=(2, 8))

        self._build_devices_tab()
        self._build_ios_tab()
        self._build_android_tab()
        self._build_backup_browser_tab()
        self._build_setup_tab()

        self.after(100, self._drain)
        self.after(300, self.refresh_devices)
        self.after(400, self.refresh_backups)

    # ---- plumbing -------------------------------------------------------
    def log(self, msg: str):
        self.q.put(("log", msg))

    def _drain(self):
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "log":
                    self.log_text.insert("end", payload + "\n")
                    self.log_text.see("end")
                elif kind == "call":
                    payload()
        except queue.Empty:
            pass
        self.after(100, self._drain)

    def task(self, label: str, fn, *args, done=None):
        if self.busy:
            messagebox.showinfo("Busy", "Another operation is still running.")
            return
        self.busy = True
        self.status.config(text=label + "…")
        self.progress.start(12)
        self.log(f"▶ {label}")

        def worker():
            try:
                res = fn(*args)
                self.q.put(("call", lambda: done(res) if done else None))
                self.log(f"✔ {label} finished")
            except Exception as e:
                self.log(f"✖ {label} failed: {e}")
                if not isinstance(e, (util.ToolMissing, util.CommandFailed, PermissionError, FileNotFoundError)):
                    self.log(traceback.format_exc(limit=3))
                msg = str(e)
                self.q.put(("call", lambda: messagebox.showerror(label, msg)))
            finally:
                self.q.put(("call", self._idle))

        threading.Thread(target=worker, daemon=True).start()

    def _idle(self):
        self.busy = False
        self.progress.stop()
        self.status.config(text="Ready")

    def _choose_out(self):
        d = filedialog.askdirectory(initialdir=self.out_dir.get())
        if d:
            self.out_dir.set(d)

    def out(self, *parts: str) -> str:
        return str(Path(self.out_dir.get()).expanduser().joinpath(*parts))

    # ---- Devices & diagnose --------------------------------------------
    def _build_devices_tab(self):
        f = ttk.Frame(self.nb, padding=10)
        self.nb.add(f, text="Devices & Diagnose")
        left = ttk.Frame(f)
        left.pack(side="left", fill="y")
        self.dev_tree = ttk.Treeview(left, columns=("platform", "id", "state", "model"), show="headings", height=12)
        for c, w in (("platform", 80), ("id", 220), ("state", 110), ("model", 140)):
            self.dev_tree.heading(c, text=c.title())
            self.dev_tree.column(c, width=w, anchor="w")
        self.dev_tree.pack(fill="y", expand=True)
        btns = ttk.Frame(left)
        btns.pack(fill="x", pady=6)
        ttk.Button(btns, text="Refresh", command=self.refresh_devices).pack(side="left")
        ttk.Button(btns, text="Run diagnostics", command=self.run_diagnose).pack(side="left", padx=4)
        ttk.Button(btns, text="Open HTML report", command=self.open_report).pack(side="left")
        ttk.Label(left, wraplength=540, foreground="#666", justify="left", text=(
            "iPhone/iPad: connect by USB, unlock, tap 'Trust This Computer'.\n"
            "Android: enable Developer options → USB debugging, then accept the RSA prompt.")).pack(anchor="w")
        self.report_text = tk.Text(f, wrap="word", font=("Menlo", 11))
        self.report_text.pack(side="left", fill="both", expand=True, padx=(10, 0))

    def selected_device(self, platform: str | None = None) -> tuple[str, str] | None:
        sel = self.dev_tree.selection()
        items = [self.dev_tree.item(i, "values") for i in (sel or self.dev_tree.get_children())]
        for v in items:
            if (platform is None or v[0] == platform) and v[2] in ("device", "paired"):
                return v[0], v[1]
        return None

    def refresh_devices(self):
        def scan():
            rows = []
            for u in ios.list_devices():
                name = ""
                try:
                    name = ios.info(u).get("DeviceName", "")
                except Exception:
                    pass
                rows.append(("ios", u, "paired" if name else "untrusted", name))
            for r in ios.list_recovery_devices():
                rows.append(("ios", r.splitlines()[0][:40], "recovery/DFU", ""))
            for d in android.list_devices():
                rows.append(("android", d["serial"], d["state"], d.get("model", "")))
            for s in android.list_fastboot_devices():
                rows.append(("android", s, "fastboot", ""))
            return rows

        def show(rows):
            self.dev_tree.delete(*self.dev_tree.get_children())
            for r in rows:
                self.dev_tree.insert("", "end", values=r)
            if not rows:
                missing = [p for p, i in util.doctor()["platforms"].items() if not any(i["tools"].values())]
                self.log("No devices found." + (f" Missing tools for: {', '.join(missing)} (see Setup tab)."
                                                if missing else ""))
            else:
                self.log(f"Found {len(rows)} device(s)")

        self.task("Scanning for devices", scan, done=show)

    def run_diagnose(self):
        dev = self.selected_device()
        if not dev:
            messagebox.showinfo("Diagnose", "Select a connected (paired/authorised) device first.")
            return
        plat, did = dev
        fn = ios.diagnose if plat == "ios" else android.diagnose

        def done(r):
            self.last_report = r
            self.report_text.delete("1.0", "end")
            self.report_text.insert("end", report.to_text(r))
            jp, hp = report.save(r, self.out("reports"))
            self.last_report["_html"] = str(hp)
            self.log(f"Report saved: {hp}")

        self.task(f"Diagnosing {plat} {did}", fn, did, self.log, done=done)

    def open_report(self):
        if self.last_report and self.last_report.get("_html"):
            webbrowser.open(Path(self.last_report["_html"]).as_uri())
        else:
            messagebox.showinfo("Report", "Run diagnostics first.")

    # ---- iOS ------------------------------------------------------------
    def _section(self, parent, title, buttons):
        lf = ttk.LabelFrame(parent, text=title, padding=8)
        lf.pack(fill="x", pady=5)
        for i, (text, cmd, tip) in enumerate(buttons):
            ttk.Button(lf, text=text, command=cmd, width=26).grid(row=i, column=0, sticky="w", pady=2)
            ttk.Label(lf, text=tip, foreground="#666").grid(row=i, column=1, sticky="w", padx=10)

    def _ios_dev(self) -> str | None:
        d = self.selected_device("ios")
        if not d:
            messagebox.showinfo("iOS", "No paired iOS device. Refresh on the Devices tab, unlock the device and tap Trust.")
            return None
        return d[1]

    def _build_ios_tab(self):
        f = ttk.Frame(self.nb, padding=10)
        self.nb.add(f, text="iOS Backup & Restore")
        self._section(f, "Back up / retrieve", [
            ("Full backup to computer", self.ios_backup, "idevicebackup2 full backup (photos, messages, app data)"),
            ("Pull crash logs", lambda: self._ios_simple("Crash logs", ios.crash_reports, self.out("ios", "crashlogs")),
             "Diagnose app crashes, panics, battery shutdowns"),
            ("Capture 30s system log", lambda: self._ios_simple("Syslog", ios.syslog_capture,
                                                                self.out("ios", "syslog.txt"), 30), "Live device log"),
            ("Pair / Trust again", lambda: self._ios_simple("Pairing", ios.pair), "Re-establish trust with this computer"),
        ])
        self._section(f, "Restore", [
            ("Restore a backup…", self.ios_restore, "Puts a previous backup back on the device (turn off Find My)"),
            ("Reinstall iOS (keep data)", lambda: self.ios_firmware(False), "Fixes a corrupted system / boot loop"),
            ("Factory restore (ERASE)", lambda: self.ios_firmware(True), "Wipes device and installs latest iOS"),
        ])
        self._section(f, "Recovery mode", [
            ("Enter recovery mode", lambda: self._ios_simple("Enter recovery", ios.enter_recovery), "For restore when the device misbehaves"),
            ("Exit recovery mode", lambda: self.task("Exit recovery", ios.exit_recovery, self.log),
             "Fixes a device stuck on the 'connect to computer' screen"),
        ])

    def _ios_simple(self, label, fn, *args):
        u = self._ios_dev()
        if u:
            self.task(label, fn, u, *args, done=lambda r: self.log(str(r)) if r else None)

    def ios_backup(self):
        u = self._ios_dev()
        if u:
            self.task("iOS full backup", ios.backup, u, self.out("ios-backups"), True, self.log,
                      done=lambda p: (self.log(f"Backup at {p}"), self.refresh_backups()))

    def ios_restore(self):
        u = self._ios_dev()
        if not u:
            return
        d = filedialog.askdirectory(title="Choose the backup folder (named with the device UDID)",
                                    initialdir=self.out("ios-backups"))
        if not d:
            return
        src = Path(d)
        if not (src / "Manifest.plist").exists():
            messagebox.showerror("Restore", "That folder is not a device backup (no Manifest.plist).")
            return
        if not messagebox.askyesno("Restore backup", "This REPLACES the data currently on the device with the backup.\n"
                                   "Find My iPhone must be turned off.\n\nContinue?", icon="warning"):
            return
        pw = None
        if _is_encrypted(src):
            pw = simpledialog.askstring("Backup password", "This backup is encrypted. Password:", show="•")
            if pw is None:
                return
        self.task("Restoring backup", ios.restore_backup, u, str(src.parent), pw, src.name, self.log)

    def ios_firmware(self, erase: bool):
        devs = ios.list_devices()
        u = devs[0] if devs else None
        if erase:
            word = simpledialog.askstring("Factory restore", "This ERASES ALL DATA on the device and installs the latest "
                                          "signed iOS.\nBack up first. Type ERASE to continue:")
            if word != "ERASE":
                return
        elif not messagebox.askyesno("Reinstall iOS", "Reinstall the latest iOS while keeping data?\n"
                                     "Make a backup first if the device still boots.", icon="warning"):
            return
        ipsw = None
        if messagebox.askyesno("Firmware", "Use a local .ipsw file?\n(No = download the latest signed firmware)"):
            ipsw = filedialog.askopenfilename(filetypes=[("iOS firmware", "*.ipsw")]) or None
        self.task("iOS firmware restore", ios.firmware_restore, u, erase, ipsw, self.log)

    # ---- Android --------------------------------------------------------
    def _and_dev(self) -> str | None:
        d = self.selected_device("android")
        if not d:
            messagebox.showinfo("Android", "No authorised Android device. Enable USB debugging and accept the prompt.")
            return None
        return d[1]

    def _build_android_tab(self):
        f = ttk.Frame(self.nb, padding=10)
        self.nb.add(f, text="Android Retrieve & Restore")

        def a(label, fn, *args):
            def go():
                s = self._and_dev()
                if s:
                    self.task(label, fn, s, *args, done=lambda r: self.log(str(r)) if r else None)
            return go

        self._section(f, "Retrieve data", [
            ("Export everything", a("Android export", android.export_all, self.out("android", "export"), self.log),
             "Contacts (vCard), SMS, call log (CSV) + photos, videos, downloads, documents"),
            ("Photos & media only", a("Pull media", android.pull_media, self.out("android", "media"), None, self.log),
             "DCIM, Pictures, Movies, Music, Download, WhatsApp media…"),
            ("Pull a folder…", self.and_pull, "Copy any folder from internal storage"),
            ("Back up installed apps (APK)", a("APK backup", android.backup_apks, self.out("android", "apks"), None, self.log),
             "App installers only (app data is not accessible without root)"),
        ])
        self._section(f, "Restore", [
            ("Push folder to phone…", self.and_push, "Copies files back to /sdcard/Restored and rescans media"),
            ("Reinstall saved APKs…", self.and_install, "Installs apps from an APK backup folder"),
            ("Sideload official OTA…", self.and_sideload, "Repair firmware: phone in recovery → 'Apply update from ADB'"),
        ])
        self._section(f, "Diagnose / boot", [
            ("Save bug report", a("Bug report", android.bugreport, self.out("android", "reports"), self.log),
             "Full system diagnostics zip (takes 1-3 min)"),
            ("Save logcat", a("Logcat", android.logcat, self.out("android", "logcat.txt")), "Current system log"),
            ("Reboot to recovery", a("Reboot recovery", android.reboot, "recovery"), ""),
            ("Reboot to bootloader", a("Reboot bootloader", android.reboot, "bootloader"), "Fastboot mode"),
            ("Fastboot: device info", lambda: self.task("fastboot getvar", android.fastboot_info, None,
                                                        done=self.log), "For phones that only reach the bootloader"),
            ("Fastboot: reboot", lambda: self.task("fastboot reboot", android.fastboot_reboot, None, done=self.log), ""),
        ])

    def and_pull(self):
        s = self._and_dev()
        if not s:
            return
        remote = simpledialog.askstring("Pull folder", "Device path:", initialvalue="/sdcard/")
        if remote:
            self.task(f"Pull {remote}", android.pull, s, remote, self.out("android", "pulled"), self.log)

    def and_push(self):
        s = self._and_dev()
        if not s:
            return
        d = filedialog.askdirectory(title="Folder to copy to the phone")
        if d:
            self.task("Push to phone", android.push, s, d, "/sdcard/Restored", self.log)

    def and_install(self):
        s = self._and_dev()
        if not s:
            return
        d = filedialog.askdirectory(title="APK backup folder", initialdir=self.out("android", "apks"))
        if d:
            self.task("Install APKs", android.install_apks, s, d, self.log)

    def and_sideload(self):
        z = filedialog.askopenfilename(title="Official OTA / full OTA zip", filetypes=[("OTA zip", "*.zip")])
        if not z:
            return
        if not messagebox.askyesno("Sideload", "Put the phone in recovery and choose 'Apply update from ADB' first.\n"
                                   "Only use the official package for your exact model.\n\nStart sideload?", icon="warning"):
            return
        devs = android.list_devices()
        self.task("ADB sideload", android.sideload, devs[0]["serial"] if devs else None, z, self.log)

    # ---- iOS backup browser --------------------------------------------
    def _build_backup_browser_tab(self):
        f = ttk.Frame(self.nb, padding=10)
        self.nb.add(f, text="iOS Backup Explorer")
        top = ttk.Frame(f)
        top.pack(fill="x")
        ttk.Label(top, text="Backups on this computer:").pack(side="left")
        self.backup_combo = ttk.Combobox(top, width=80, state="readonly")
        self.backup_combo.pack(side="left", padx=6)
        ttk.Button(top, text="Open", command=self.open_selected_backup).pack(side="left")
        ttk.Button(top, text="Browse…", command=self.browse_backup).pack(side="left", padx=4)
        ttk.Button(top, text="Rescan", command=self.refresh_backups).pack(side="left")

        self.backup_info = ttk.Label(f, text="No backup open. Backups are read-only; nothing is changed.",
                                     foreground="#666")
        self.backup_info.pack(anchor="w", pady=6)

        ex = ttk.Frame(f)
        ex.pack(fill="x")
        for label, name in (("Export ALL", "all"), ("Messages + attachments", "messages"), ("Contacts", "contacts"),
                            ("Call history", "calls"), ("Notes", "notes"), ("Photos & videos", "photos"),
                            ("Safari history", "safari")):
            ttk.Button(ex, text=label, command=lambda n=name: self.backup_export(n)).pack(side="left", padx=2)

        sf = ttk.Frame(f)
        sf.pack(fill="x", pady=(10, 4))
        ttk.Label(sf, text="Domain like").pack(side="left")
        self.f_domain = ttk.Entry(sf, width=30)
        self.f_domain.insert(0, "%")
        self.f_domain.pack(side="left", padx=4)
        ttk.Label(sf, text="Path like").pack(side="left")
        self.f_path = ttk.Entry(sf, width=30)
        self.f_path.insert(0, "%")
        self.f_path.pack(side="left", padx=4)
        ttk.Button(sf, text="Search", command=self.backup_search).pack(side="left")
        ttk.Button(sf, text="Extract matches", command=self.backup_extract).pack(side="left", padx=4)
        ttk.Label(sf, text="e.g. AppDomain-net.whatsapp% / %.pdf", foreground="#666").pack(side="left")

        self.file_tree = ttk.Treeview(f, columns=("domain", "path", "size"), show="headings")
        for c, w in (("domain", 300), ("path", 520), ("size", 90)):
            self.file_tree.heading(c, text=c.title())
            self.file_tree.column(c, width=w, anchor="w" if c != "size" else "e")
        self.file_tree.pack(fill="both", expand=True)

    def refresh_backups(self):
        items = [str(p) for p in ios_backup.find_backups()]
        self.backup_combo["values"] = items
        if items and not self.backup_combo.get():
            self.backup_combo.current(len(items) - 1)

    def browse_backup(self):
        d = filedialog.askdirectory(title="Select an iOS backup folder")
        if d:
            vals = list(self.backup_combo["values"]) + [d]
            self.backup_combo["values"] = vals
            self.backup_combo.set(d)
            self.open_selected_backup()

    def open_selected_backup(self):
        path = self.backup_combo.get()
        if not path:
            messagebox.showinfo("Backup", "No backup selected.")
            return
        pw = None
        if _is_encrypted(Path(path)):
            pw = simpledialog.askstring("Encrypted backup", "Backup password:", show="•")
            if pw is None:
                return

        def opn():
            b = ios_backup.Backup(path, password=pw)
            return b, b.summary()

        def done(res):
            if self.backup_obj:
                self.backup_obj.close()
            self.backup_obj, s = res
            self.backup_info.config(text=f"{s['device_name']} · {s['product_type']} · iOS {s['ios_version']} · "
                                         f"{s['last_backup']} · {s['file_count']} files · "
                                         f"{'encrypted' if s['encrypted'] else 'not encrypted'}")
            self.backup_search()

        # sqlite connections must be used from the thread that created them
        try:
            done(opn())
        except Exception as e:
            messagebox.showerror("Open backup", str(e))

    def _need_backup(self) -> bool:
        if not self.backup_obj:
            messagebox.showinfo("Backup", "Open a backup first.")
            return False
        return True

    def backup_search(self):
        if not self._need_backup():
            return
        self.file_tree.delete(*self.file_tree.get_children())
        rows = self.backup_obj.entries(self.f_domain.get() or "%", self.f_path.get() or "%", limit=5000)
        for e in rows:
            self.file_tree.insert("", "end", values=(e.domain, e.path, e.size or ""))
        self.log(f"{len(rows)} file(s) shown" + (" (first 5000)" if len(rows) == 5000 else ""))

    def _with_backup_thread(self, label, method_name, *args):
        """Run a Backup method in a worker thread with its own connection."""
        path = str(self.backup_obj.path)
        pw_needed = self.backup_obj.encrypted
        pw = simpledialog.askstring("Password", "Backup password:", show="•") if pw_needed else None

        def work():
            with ios_backup.Backup(path, password=pw) as b:
                return getattr(b, method_name)(*args, log=self.log)

        self.task(label, work, done=lambda r: self.log(str(r)))

    def backup_export(self, name: str):
        if not self._need_backup():
            return
        method = {"all": "export_all", "messages": "export_messages", "contacts": "export_contacts",
                  "calls": "export_calls", "notes": "export_notes", "photos": "export_photos",
                  "safari": "export_safari_history"}[name]
        dev = util.safe_name(self.backup_obj.info.get("Device Name", "iphone"))
        dest = self.out("ios-export", dev) if name == "all" else self.out("ios-export", dev, name)
        self._with_backup_thread(f"Export {name}", method, dest)

    def backup_extract(self):
        if not self._need_backup():
            return
        dev = util.safe_name(self.backup_obj.info.get("Device Name", "iphone"))
        self._with_backup_thread("Extract files", "extract", self.out("ios-export", dev, "files"),
                                 self.f_domain.get() or "%", self.f_path.get() or "%")

    # ---- setup ----------------------------------------------------------
    def _build_setup_tab(self):
        f = ttk.Frame(self.nb, padding=10)
        self.nb.add(f, text="Setup")
        ttk.Button(f, text="Check required tools", command=self.show_doctor).pack(anchor="w")
        self.doctor_text = tk.Text(f, wrap="word", font=("Menlo", 11), height=24)
        self.doctor_text.pack(fill="both", expand=True, pady=6)
        self.show_doctor()

    def show_doctor(self):
        d = util.doctor()
        t = self.doctor_text
        t.delete("1.0", "end")
        t.insert("end", f"OS: {d['os']}   Python {d['python']}\n")
        for plat, info in d["platforms"].items():
            t.insert("end", f"\n{plat.upper()}\n")
            for tool, p in info["tools"].items():
                t.insert("end", f"  {'✔' if p else '✖'} {tool:22} {p or 'missing'}\n")
            if not all(info["tools"].values()):
                t.insert("end", f"  Install: {info['install']}\n")
        t.insert("end", "\nTools can also be placed in a 'vendor/bin' folder next to the app.\n"
                        "This app only works with devices you own and can unlock; it does not bypass passcodes, "
                        "Activation Lock or FRP.\n")


def _is_encrypted(path: Path) -> bool:
    import plistlib
    try:
        with open(path / "Manifest.plist", "rb") as fh:
            return bool(plistlib.load(fh).get("IsEncrypted"))
    except Exception:
        return False


def run():
    app = App()
    app.mainloop()
