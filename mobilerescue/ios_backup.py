"""Offline reader for iTunes / Finder / idevicebackup2 iOS backups (iOS 10+).

Lets you browse and extract files, and export Messages, Contacts, Call
history, Notes and Photos to normal files - no device needed.
Encrypted backups need the backup password plus the optional
`iphone_backup_decrypt` package.
"""
from __future__ import annotations

import csv
import hashlib
import os
import plistlib
import re
import shutil
import sqlite3
import tempfile
import zlib
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterator

from . import util

APPLE_EPOCH = datetime(2001, 1, 1, tzinfo=timezone.utc)

# (domain, relativePath) of well-known databases
SMS_DB = ("HomeDomain", "Library/SMS/sms.db")
CONTACTS_DB = ("HomeDomain", "Library/AddressBook/AddressBook.sqlitedb")
CALLS_DB = ("HomeDomain", "Library/CallHistoryDB/CallHistory.storedata")
NOTES_DB = ("AppDomainGroup-group.com.apple.notes", "NoteStore.sqlite")
SAFARI_HISTORY = ("AppDomain-com.apple.mobilesafari", "Library/Safari/History.db")
SAFARI_HISTORY_ALT = ("HomeDomain", "Library/Safari/History.db")

MEDIA_EXT = {".jpg", ".jpeg", ".heic", ".png", ".gif", ".mov", ".mp4", ".m4v", ".dng", ".webp", ".aae"}


def default_backup_roots() -> list[Path]:
    home = Path.home()
    roots = [home / "Library/Application Support/MobileSync/Backup"]
    if os.name == "nt":
        appdata = Path(os.environ.get("APPDATA", home / "AppData/Roaming"))
        roots += [appdata / "Apple Computer/MobileSync/Backup", home / "Apple/MobileSync/Backup"]
    roots.append(home / ".local/share/mobilerescue/backups")
    return roots


def apple_time(value) -> str:
    if value in (None, "", 0):
        return ""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return str(value)
    if v > 1e11:  # nanoseconds (iOS 11+ Messages)
        v /= 1e9
    return (APPLE_EPOCH + timedelta(seconds=v)).astimezone().strftime("%Y-%m-%d %H:%M:%S")


def file_id(domain: str, relative_path: str) -> str:
    return hashlib.sha1(f"{domain}-{relative_path}".encode()).hexdigest()


@dataclass
class Entry:
    file_id: str
    domain: str
    path: str
    flags: int
    size: int | None = None

    @property
    def is_file(self) -> bool:
        return self.flags == 1


def _blob_size(blob) -> int | None:
    if not blob:
        return None
    try:
        objs = plistlib.loads(blob).get("$objects", [])
        for o in objs:
            if isinstance(o, dict) and "Size" in o:
                return int(o["Size"])
    except Exception:
        pass
    return None


class Backup:
    def __init__(self, path: str | os.PathLike, password: str | None = None):
        self.path = Path(path).expanduser()
        if not (self.path / "Manifest.plist").exists() and not (self.path / "Manifest.db").exists():
            raise ValueError(f"{self.path} does not look like an iOS backup (no Manifest.plist/Manifest.db)")
        self.info = self._read_plist("Info.plist")
        self.status = self._read_plist("Status.plist")
        self.manifest = self._read_plist("Manifest.plist")
        self.encrypted = bool(self.manifest.get("IsEncrypted"))
        self._tmp = None
        self._decrypter = None
        self._scratch: list[Path] = []
        if self.encrypted:
            self._open_encrypted(password)
        db = self._manifest_db_path()
        if not db.exists():
            raise ValueError("Manifest.db missing - backups from iOS 9 or earlier (Manifest.mbdb) are not supported")
        self.db = sqlite3.connect(f"file:{db}?mode=ro", uri=True)

    # -- setup ----------------------------------------------------------
    def _read_plist(self, name: str) -> dict:
        p = self.path / name
        if not p.exists():
            return {}
        try:
            with open(p, "rb") as fh:
                return plistlib.load(fh)
        except Exception:
            return {}

    def _open_encrypted(self, password: str | None):
        if not password:
            raise PermissionError("This backup is encrypted. Provide the backup password (the one set in "
                                  "Finder/iTunes 'Encrypt local backup').")
        try:
            from iphone_backup_decrypt import EncryptedBackup  # type: ignore
        except ImportError as e:
            raise RuntimeError("Encrypted backups need: pip install iphone_backup_decrypt") from e
        self._decrypter = EncryptedBackup(backup_directory=str(self.path), passphrase=password)
        self._tmp = Path(tempfile.mkdtemp(prefix="mobilerescue-"))
        self._decrypter.save_manifest_file(output_filename=str(self._tmp / "Manifest.db"))

    def _manifest_db_path(self) -> Path:
        return (self._tmp / "Manifest.db") if self._tmp else (self.path / "Manifest.db")

    def close(self):
        self.db.close()
        for d in self._scratch:
            shutil.rmtree(d, ignore_errors=True)
        if self._tmp:
            shutil.rmtree(self._tmp, ignore_errors=True)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # -- metadata -------------------------------------------------------
    def summary(self) -> dict:
        i = self.info
        return {
            "path": str(self.path),
            "device_name": i.get("Device Name") or i.get("Display Name"),
            "product_type": i.get("Product Type"),
            "ios_version": i.get("Product Version"),
            "serial": i.get("Serial Number"),
            "udid": i.get("Unique Identifier") or i.get("Target Identifier"),
            "phone_number": i.get("Phone Number"),
            "last_backup": str(i.get("Last Backup Date", "")),
            "encrypted": self.encrypted,
            "backup_complete": self.status.get("SnapshotState") in (None, "finished"),
            "installed_apps": len(i.get("Installed Applications", []) or []),
            "file_count": self.db.execute("SELECT COUNT(*) FROM Files WHERE flags=1").fetchone()[0],
        }

    def domains(self) -> list[tuple[str, int]]:
        return self.db.execute("SELECT domain, COUNT(*) FROM Files WHERE flags=1 GROUP BY domain "
                               "ORDER BY domain").fetchall()

    def entries(self, domain_like: str = "%", path_like: str = "%", files_only: bool = True,
                limit: int | None = None) -> list[Entry]:
        q = "SELECT fileID, domain, relativePath, flags, file FROM Files WHERE domain LIKE ? AND relativePath LIKE ?"
        if files_only:
            q += " AND flags=1"
        q += " ORDER BY domain, relativePath"
        if limit:
            q += f" LIMIT {int(limit)}"
        return [Entry(r[0], r[1], r[2], r[3], _blob_size(r[4])) for r in self.db.execute(q, (domain_like, path_like))]

    def find(self, domain: str, relative_path: str) -> Entry | None:
        r = self.db.execute("SELECT fileID, domain, relativePath, flags, file FROM Files "
                            "WHERE domain=? AND relativePath=?", (domain, relative_path)).fetchone()
        return Entry(r[0], r[1], r[2], r[3], _blob_size(r[4])) if r else None

    # -- file access ----------------------------------------------------
    def _stored_path(self, e: Entry) -> Path:
        p = self.path / e.file_id[:2] / e.file_id
        return p if p.exists() else self.path / e.file_id  # very old flat layout

    def copy_out(self, e: Entry, dest: Path) -> Path:
        dest.parent.mkdir(parents=True, exist_ok=True)
        if self._decrypter:
            self._decrypter.extract_file(relative_path=e.path, domain_like=e.domain, output_filename=str(dest))
        else:
            src = self._stored_path(e)
            if not src.exists():
                raise FileNotFoundError(f"payload for {e.domain}/{e.path} missing from backup")
            shutil.copyfile(src, dest)
        return dest

    def local_copy(self, domain: str, relative_path: str) -> Path | None:
        """Return a temporary readable copy of a file (plus SQLite -wal/-shm siblings)."""
        e = self.find(domain, relative_path)
        if not e:
            return None
        tmpdir = Path(tempfile.mkdtemp(prefix="mr-db-"))
        self._scratch.append(tmpdir)
        dest = tmpdir / Path(relative_path).name
        self.copy_out(e, dest)
        for suffix in ("-wal", "-shm"):
            side = self.find(domain, relative_path + suffix)
            if side:
                try:
                    self.copy_out(side, tmpdir / (dest.name + suffix))
                except FileNotFoundError:
                    pass
        return dest

    def extract(self, dest: str, domain_like: str = "%", path_like: str = "%",
                log: Callable[[str], None] | None = None) -> int:
        out = util.ensure_dir(dest)
        n = 0
        for e in self.entries(domain_like, path_like):
            target = out / util.safe_name(e.domain) / Path(*[util.safe_name(p) for p in e.path.split("/") if p])
            try:
                self.copy_out(e, target)
                n += 1
                if log and n % 200 == 0:
                    log(f"  extracted {n} files...")
            except FileNotFoundError as ex:
                if log:
                    log(f"  skip: {ex}")
        if log:
            log(f"Extracted {n} files to {out}")
        return n

    # -- exports --------------------------------------------------------
    def _open_db(self, spec: tuple[str, str]) -> sqlite3.Connection | None:
        p = self.local_copy(*spec)
        return sqlite3.connect(str(p)) if p else None

    def export_messages(self, dest: str, attachments: bool = True, log=None) -> Path:
        con = self._open_db(SMS_DB)
        if not con:
            raise FileNotFoundError("No Messages database in this backup")
        con.row_factory = sqlite3.Row
        cols = {r[1] for r in con.execute("PRAGMA table_info(message)")}
        body = "m.attributedBody" if "attributedBody" in cols else "NULL"
        rows = con.execute(f"""
            SELECT m.ROWID AS id, m.date AS date, m.is_from_me AS from_me, h.id AS handle,
                   m.text AS text, {body} AS attributed, m.service AS service,
                   c.chat_identifier AS chat, c.display_name AS chat_name
            FROM message m
            LEFT JOIN handle h ON h.ROWID = m.handle_id
            LEFT JOIN chat_message_join cmj ON cmj.message_id = m.ROWID
            LEFT JOIN chat c ON c.ROWID = cmj.chat_id
            ORDER BY m.date""").fetchall()
        att: dict[int, list[str]] = {}
        try:
            for r in con.execute("""SELECT maj.message_id, a.filename FROM message_attachment_join maj
                                    JOIN attachment a ON a.ROWID = maj.attachment_id"""):
                att.setdefault(r[0], []).append(r[1] or "")
        except sqlite3.Error:
            pass
        out = util.ensure_dir(dest)
        csv_path = out / "messages.csv"
        with open(csv_path, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["date", "chat", "chat_name", "direction", "contact", "service", "text", "attachments"])
            for r in rows:
                text = r["text"] or decode_attributed_body(r["attributed"])
                w.writerow([apple_time(r["date"]), r["chat"] or "", r["chat_name"] or "",
                            "sent" if r["from_me"] else "received", r["handle"] or "", r["service"] or "",
                            text or "", ";".join(Path(a).name for a in att.get(r["id"], []))])
        con.close()
        if log:
            log(f"Exported {len(rows)} messages to {csv_path}")
        if attachments:
            self.extract(str(out / "attachments"), "MediaDomain", "Library/SMS/Attachments/%", log)
        return csv_path

    def export_contacts(self, dest: str, log=None) -> Path:
        con = self._open_db(CONTACTS_DB)
        if not con:
            raise FileNotFoundError("No Contacts database in this backup")
        people = {r[0]: {"first": r[1] or "", "last": r[2] or "", "org": r[3] or "", "phones": [], "emails": []}
                  for r in con.execute("SELECT ROWID, First, Last, Organization FROM ABPerson")}
        for rid, prop, value in con.execute("SELECT record_id, property, value FROM ABMultiValue"):
            if rid in people and value:
                if prop == 3:
                    people[rid]["phones"].append(str(value))
                elif prop == 4:
                    people[rid]["emails"].append(str(value))
        con.close()
        out = util.ensure_dir(dest)
        vcf = out / "contacts.vcf"
        with open(vcf, "w", encoding="utf-8") as fh:
            for p in people.values():
                fn = " ".join(x for x in (p["first"], p["last"]) if x) or p["org"] or "(no name)"
                fh.write("BEGIN:VCARD\r\nVERSION:3.0\r\n")
                fh.write(f"N:{p['last']};{p['first']};;;\r\nFN:{fn}\r\n")
                if p["org"]:
                    fh.write(f"ORG:{p['org']}\r\n")
                for ph in p["phones"]:
                    fh.write(f"TEL;TYPE=CELL:{ph}\r\n")
                for em in p["emails"]:
                    fh.write(f"EMAIL:{em}\r\n")
                fh.write("END:VCARD\r\n")
        with open(out / "contacts.csv", "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["first", "last", "organization", "phones", "emails"])
            for p in people.values():
                w.writerow([p["first"], p["last"], p["org"], "; ".join(p["phones"]), "; ".join(p["emails"])])
        if log:
            log(f"Exported {len(people)} contacts to {vcf} and contacts.csv")
        return vcf

    def export_calls(self, dest: str, log=None) -> Path:
        con = self._open_db(CALLS_DB)
        if not con:
            raise FileNotFoundError("No call history in this backup")
        con.row_factory = sqlite3.Row
        rows = con.execute("SELECT * FROM ZCALLRECORD ORDER BY ZDATE").fetchall()
        out = util.ensure_dir(dest)
        path = out / "call_history.csv"
        with open(path, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["date", "number", "name", "direction", "answered", "duration_sec"])
            for r in rows:
                k = r.keys()
                addr = r["ZADDRESS"] if "ZADDRESS" in k else ""
                if isinstance(addr, bytes):
                    addr = addr.decode("utf-8", "replace")
                w.writerow([apple_time(r["ZDATE"]), addr or "", (r["ZNAME"] if "ZNAME" in k else "") or "",
                            "outgoing" if ("ZORIGINATED" in k and r["ZORIGINATED"]) else "incoming",
                            bool(r["ZANSWERED"]) if "ZANSWERED" in k else "",
                            round(r["ZDURATION"] or 0) if "ZDURATION" in k else ""])
        con.close()
        if log:
            log(f"Exported {len(rows)} calls to {path}")
        return path

    def export_notes(self, dest: str, log=None) -> Path:
        con = self._open_db(NOTES_DB)
        if not con:
            raise FileNotFoundError("No Notes database in this backup (notes may be iCloud-only)")
        obj_cols = {r[1] for r in con.execute("PRAGMA table_info(ZICCLOUDSYNCINGOBJECT)")}
        title = "o.ZTITLE1" if "ZTITLE1" in obj_cols else ("o.ZTITLE" if "ZTITLE" in obj_cols else "NULL")
        mod = "o.ZMODIFICATIONDATE1" if "ZMODIFICATIONDATE1" in obj_cols else "NULL"
        rows = con.execute(f"""SELECT n.Z_PK, {title}, {mod}, n.ZDATA FROM ZICNOTEDATA n
                               LEFT JOIN ZICCLOUDSYNCINGOBJECT o ON o.Z_PK = n.ZNOTE""").fetchall()
        out = util.ensure_dir(dest)
        n = 0
        for pk, t, m, data in rows:
            text = decode_note(data)
            if text is None:
                continue
            name = util.safe_name((t or text.split("\n", 1)[0] or f"note-{pk}")[:60])
            (out / f"{pk:05d} {name}.txt").write_text(
                (f"Modified: {apple_time(m)}\n\n" if m else "") + text, encoding="utf-8")
            n += 1
        con.close()
        if log:
            log(f"Exported {n} notes to {out}")
        return out

    def export_photos(self, dest: str, log=None) -> int:
        out = util.ensure_dir(dest)
        n = 0
        for e in self.entries("CameraRollDomain", "Media/%"):
            if Path(e.path).suffix.lower() in MEDIA_EXT and "/Thumbnails/" not in e.path:
                target = out / Path(e.path).relative_to("Media")
                try:
                    self.copy_out(e, target)
                    n += 1
                except FileNotFoundError:
                    pass
        if log:
            log(f"Exported {n} photos/videos to {out}")
        return n

    def export_safari_history(self, dest: str, log=None) -> Path:
        con = self._open_db(SAFARI_HISTORY) or self._open_db(SAFARI_HISTORY_ALT)
        if not con:
            raise FileNotFoundError("No Safari history in this backup")
        rows = con.execute("""SELECT v.visit_time, i.url, v.title FROM history_visits v
                              JOIN history_items i ON i.id = v.history_item ORDER BY v.visit_time""").fetchall()
        out = util.ensure_dir(dest)
        path = out / "safari_history.csv"
        with open(path, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["date", "url", "title"])
            for t, url, title in rows:
                w.writerow([apple_time(t), url, title or ""])
        con.close()
        if log:
            log(f"Exported {len(rows)} history visits to {path}")
        return path

    def export_all(self, dest: str, log=None) -> dict:
        out = util.ensure_dir(dest)
        results = {}
        for name, fn in (("messages", self.export_messages), ("contacts", self.export_contacts),
                         ("calls", self.export_calls), ("notes", self.export_notes),
                         ("photos", self.export_photos), ("safari", self.export_safari_history)):
            try:
                results[name] = str(fn(str(out / name), log=log))
            except Exception as e:
                results[name] = f"skipped: {e}"
                if log:
                    log(f"{name}: skipped ({e})")
        return results


def find_backups(roots: list[Path] | None = None) -> Iterator[Path]:
    for root in roots or default_backup_roots():
        if not root.is_dir():
            continue
        for d in sorted(root.iterdir()):
            if d.is_dir() and ((d / "Manifest.db").exists() or (d / "Manifest.plist").exists()):
                yield d


# ---- decoders ---------------------------------------------------------------

def decode_attributed_body(blob) -> str:
    """Pull the plain string out of an NSAttributedString typedstream (iOS 16+ Messages)."""
    if not blob:
        return ""
    try:
        i = blob.index(b"NSString")
        chunk = blob[i + len(b"NSString"):]
        j = chunk.index(b"+") + 1  # marker before the length-prefixed UTF-8 string
        n = chunk[j]
        j += 1
        if n == 0x81:
            n = int.from_bytes(chunk[j:j + 2], "little")
            j += 2
        elif n == 0x82:
            n = int.from_bytes(chunk[j:j + 4], "little")
            j += 4
        return chunk[j:j + n].decode("utf-8", "replace")
    except (ValueError, IndexError):
        return ""


def _varint(buf: bytes, i: int) -> tuple[int, int]:
    shift = result = 0
    while True:
        b = buf[i]
        i += 1
        result |= (b & 0x7F) << shift
        if not b & 0x80:
            return result, i
        shift += 7


def _pb_fields(buf: bytes) -> dict[int, list]:
    """Minimal protobuf decoder: field number -> list of raw values."""
    fields: dict[int, list] = {}
    i = 0
    while i < len(buf):
        key, i = _varint(buf, i)
        fn, wt = key >> 3, key & 7
        if wt == 0:
            v, i = _varint(buf, i)
        elif wt == 1:
            v, i = buf[i:i + 8], i + 8
        elif wt == 2:
            ln, i = _varint(buf, i)
            v, i = buf[i:i + ln], i + ln
        elif wt == 5:
            v, i = buf[i:i + 4], i + 4
        else:
            raise ValueError("unsupported wire type")
        fields.setdefault(fn, []).append(v)
    return fields


def decode_note(data) -> str | None:
    """Apple Notes body: gzip -> protobuf NoteStoreProto(2) -> Document(3) -> Note(2) text."""
    if not data:
        return None
    try:
        raw = zlib.decompress(data, 16 + zlib.MAX_WBITS) if data[:2] == b"\x1f\x8b" else data
        doc = _pb_fields(_pb_fields(raw)[2][0])
        note = _pb_fields(doc[3][0])
        return note[2][0].decode("utf-8", "replace")
    except Exception:
        try:
            text = re.sub(rb"[^\x09\x0a\x20-\x7e\xc2-\xf4\x80-\xbf]+", b" ", raw)  # type: ignore[name-defined]
            return text.decode("utf-8", "replace").strip() or None
        except Exception:
            return None
