import csv
import gzip
import plistlib
import sqlite3
import tempfile
import unittest
from pathlib import Path

from mobilerescue import android, ios, ios_backup, report


def _pb_len(field: int, payload: bytes) -> bytes:
    def varint(n):
        out = b""
        while True:
            b = n & 0x7F
            n >>= 7
            out += bytes([b | (0x80 if n else 0)])
            if not n:
                return out
    return varint((field << 3) | 2) + varint(len(payload)) + payload


def make_backup(root: Path) -> Path:
    """Build a minimal but structurally real iOS 17-style backup."""
    b = root / "00008110-TEST"
    b.mkdir()
    (b / "Info.plist").write_bytes(plistlib.dumps({"Device Name": "Test iPhone", "Product Type": "iPhone15,2", "Product Version": "17.5",
                   "Serial Number": "SER123", "Unique Identifier": "00008110-TEST",
                   "Installed Applications": ["com.a", "com.b"]}))
    (b / "Manifest.plist").write_bytes(plistlib.dumps({"IsEncrypted": False}))
    (b / "Status.plist").write_bytes(plistlib.dumps({"SnapshotState": "finished"}))
    man = sqlite3.connect(b / "Manifest.db")
    man.execute("CREATE TABLE Files (fileID TEXT PRIMARY KEY, domain TEXT, relativePath TEXT, flags INTEGER, file BLOB)")

    def add(domain, rel, data: bytes):
        fid = ios_backup.file_id(domain, rel)
        (b / fid[:2]).mkdir(exist_ok=True)
        (b / fid[:2] / fid).write_bytes(data)
        blob = plistlib.dumps({"$objects": ["$null", {"Size": len(data)}]}, fmt=plistlib.FMT_BINARY)
        man.execute("INSERT INTO Files VALUES (?,?,?,1,?)", (fid, domain, rel, blob))

    def db_bytes(script: str) -> bytes:
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "x.db"
            c = sqlite3.connect(p)
            c.executescript(script)
            c.commit()
            c.close()
            return p.read_bytes()

    add("HomeDomain", "Library/SMS/sms.db", db_bytes("""
        CREATE TABLE handle (ROWID INTEGER PRIMARY KEY, id TEXT);
        CREATE TABLE message (ROWID INTEGER PRIMARY KEY, date INTEGER, is_from_me INTEGER, handle_id INTEGER,
                              text TEXT, attributedBody BLOB, service TEXT);
        CREATE TABLE chat (ROWID INTEGER PRIMARY KEY, chat_identifier TEXT, display_name TEXT);
        CREATE TABLE chat_message_join (chat_id INTEGER, message_id INTEGER);
        CREATE TABLE attachment (ROWID INTEGER PRIMARY KEY, filename TEXT);
        CREATE TABLE message_attachment_join (message_id INTEGER, attachment_id INTEGER);
        INSERT INTO handle VALUES (1, '+15551234567');
        INSERT INTO message VALUES (1, 700000000000000000, 0, 1, 'Hello there', NULL, 'iMessage');
        INSERT INTO message VALUES (2, 700000100000000000, 1, 1, NULL,
            X'040B73747265616D747970656481E803840140848484124E5341747472696275746564537472696E67008484084E534F626A656374008592848484084E53537472696E67019484012B0A52657374206F6B21',
            'iMessage');
        INSERT INTO chat VALUES (1, '+15551234567', '');
        INSERT INTO chat_message_join VALUES (1,1),(1,2);
        INSERT INTO attachment VALUES (1, '~/Library/SMS/Attachments/ab/01/IMG_1.jpg');
        INSERT INTO message_attachment_join VALUES (1,1);
    """))
    add("MediaDomain", "Library/SMS/Attachments/ab/01/IMG_1.jpg", b"\xff\xd8jpegdata")
    add("HomeDomain", "Library/AddressBook/AddressBook.sqlitedb", db_bytes("""
        CREATE TABLE ABPerson (ROWID INTEGER PRIMARY KEY, First TEXT, Last TEXT, Organization TEXT);
        CREATE TABLE ABMultiValue (record_id INTEGER, property INTEGER, value TEXT);
        INSERT INTO ABPerson VALUES (1, 'Ada', 'Lovelace', 'Engines Ltd');
        INSERT INTO ABMultiValue VALUES (1, 3, '+44 20 1234'), (1, 4, 'ada@example.com');
    """))
    add("HomeDomain", "Library/CallHistoryDB/CallHistory.storedata", db_bytes("""
        CREATE TABLE ZCALLRECORD (Z_PK INTEGER PRIMARY KEY, ZADDRESS TEXT, ZDATE REAL, ZDURATION REAL,
                                  ZORIGINATED INTEGER, ZANSWERED INTEGER, ZNAME TEXT);
        INSERT INTO ZCALLRECORD VALUES (1, '+15559876543', 700000000.0, 62.4, 1, 1, NULL);
    """))
    note_pb = _pb_len(2, _pb_len(3, _pb_len(2, "Shopping list\nmilk, eggs".encode())))
    note_gz = gzip.compress(note_pb)
    with tempfile.TemporaryDirectory() as t:
        p = Path(t) / "n.db"
        c = sqlite3.connect(p)
        c.executescript("""CREATE TABLE ZICNOTEDATA (Z_PK INTEGER PRIMARY KEY, ZNOTE INTEGER, ZDATA BLOB);
                           CREATE TABLE ZICCLOUDSYNCINGOBJECT (Z_PK INTEGER PRIMARY KEY, ZTITLE1 TEXT,
                                                               ZMODIFICATIONDATE1 REAL);
                           INSERT INTO ZICCLOUDSYNCINGOBJECT VALUES (7, 'Shopping list', 700000000.0);""")
        c.execute("INSERT INTO ZICNOTEDATA VALUES (1, 7, ?)", (note_gz,))
        c.commit()
        c.close()
        add("AppDomainGroup-group.com.apple.notes", "NoteStore.sqlite", p.read_bytes())
    add("CameraRollDomain", "Media/DCIM/100APPLE/IMG_0001.HEIC", b"heicdata")
    add("CameraRollDomain", "Media/PhotoData/Thumbnails/x.jpg", b"thumb")
    man.commit()
    man.close()
    return b


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.path = make_backup(self.root)
        self.out = self.root / "out"

    def tearDown(self):
        self.tmp.cleanup()

    def test_discovery_and_summary(self):
        self.assertEqual(list(ios_backup.find_backups([self.root])), [self.path])
        with ios_backup.Backup(self.path) as b:
            s = b.summary()
        self.assertEqual(s["device_name"], "Test iPhone")
        self.assertEqual(s["installed_apps"], 2)
        self.assertEqual(s["file_count"], 7)
        self.assertFalse(s["encrypted"])

    def test_messages(self):
        with ios_backup.Backup(self.path) as b:
            p = b.export_messages(str(self.out / "m"))
        rows = list(csv.DictReader(p.read_text(encoding="utf-8").splitlines()))
        self.assertEqual([r["text"] for r in rows], ["Hello there", "Rest ok!"])
        self.assertEqual(rows[0]["direction"], "received")
        self.assertEqual(rows[1]["direction"], "sent")
        self.assertEqual(rows[0]["attachments"], "IMG_1.jpg")
        self.assertTrue(rows[0]["date"].startswith("2023-"))
        self.assertEqual(len(list((self.out / "m" / "attachments").rglob("IMG_1.jpg"))), 1)

    def test_contacts_calls_notes_photos(self):
        with ios_backup.Backup(self.path) as b:
            vcf = b.export_contacts(str(self.out / "c")).read_text()
            calls = list(csv.DictReader(b.export_calls(str(self.out / "k")).read_text(encoding="utf-8").splitlines()))
            notes_dir = b.export_notes(str(self.out / "n"))
            n = b.export_photos(str(self.out / "p"))
        self.assertIn("FN:Ada Lovelace", vcf)
        self.assertIn("EMAIL:ada@example.com", vcf)
        self.assertEqual(calls[0]["direction"], "outgoing")
        self.assertEqual(calls[0]["duration_sec"], "62")
        note = next(notes_dir.glob("*.txt")).read_text()
        self.assertIn("milk, eggs", note)
        self.assertEqual(n, 1)  # thumbnail skipped
        self.assertTrue((self.out / "p" / "DCIM/100APPLE/IMG_0001.HEIC").exists())

    def test_extract_filter_and_export_all(self):
        with ios_backup.Backup(self.path) as b:
            n = b.extract(str(self.out / "x"), "CameraRollDomain", "%.HEIC")
            res = b.export_all(str(self.out / "all"))
        self.assertEqual(n, 1)
        self.assertTrue(res["safari"].startswith("skipped"))
        self.assertFalse(res["messages"].startswith("skipped"))

    def test_not_a_backup(self):
        with self.assertRaises(ValueError):
            ios_backup.Backup(self.root)

    def test_encrypted_needs_password(self):
        (self.path / "Manifest.plist").write_bytes(plistlib.dumps({"IsEncrypted": True}))
        with self.assertRaises(PermissionError):
            ios_backup.Backup(self.path)


class AndroidParsingTests(unittest.TestCase):
    def test_devices(self):
        out = ("List of devices attached\nR58M123 device usb:1-1 product:beyond model:SM_G973F device:beyond1\n"
               "emulator-5554 unauthorized\n")
        d = android.parse_devices(out)
        self.assertEqual(d[0]["model"], "SM_G973F")
        self.assertEqual(d[1]["state"], "unauthorized")

    def test_getprop_and_battery(self):
        p = android.parse_getprop("[ro.product.model]: [Pixel 8]\n[ro.build.version.release]: [15]\n")
        self.assertEqual(p["ro.product.model"], "Pixel 8")
        b = android.parse_kv_block("Current Battery Service state:\n  level: 77\n  health: 2\n  temperature: 312\n")
        self.assertEqual(b["level"], "77")

    def test_content_rows_with_commas_and_newlines(self):
        out = ("Row: 0 date=1700000000000, address=+15551112222, type=1, read=1, body=Hi, are you there?\n"
               "second line\nRow: 1 date=1700000001000, address=NULL, type=2, read=1, body=ok\n")
        rows = android.parse_content_rows(out)
        self.assertEqual(rows[0]["body"], "Hi, are you there?\nsecond line")
        self.assertEqual(rows[1]["address"], "")

    def test_df(self):
        out = ("Filesystem     1K-blocks     Used Available Use% Mounted on\n"
               "/dev/block/dm-5 115000000 90000000 25000000  79% /data\n")
        self.assertEqual(android.parse_df(out)[0]["avail_kb"], 25000000)

    def test_evaluate(self):
        r = {"battery": {"health": "overheat", "temperature_c": 45}, "storage": {"free_percent": 5, "free_gb": 1,
             "total_gb": 64}, "device": {"verified_boot": "orange", "security_patch": "2020-01-01"}, "errors": []}
        levels = [c["level"] for c in android.evaluate(r)]
        self.assertEqual(levels.count("warn"), 5)


class IOSHelpersTests(unittest.TestCase):
    def test_battery_health(self):
        h = ios.battery_health({"DesignCapacity": 3200, "AppleRawMaxCapacity": 2720, "CycleCount": 512,
                                "Temperature": 3050})
        self.assertEqual(h["health_percent"], 85.0)
        self.assertEqual(h["temperature_c"], 30.5)

    def test_report_render(self):
        r = {"platform": "ios", "id": "X", "collected_at": "2026-11-26T10:00:00",
             "device": {"DeviceName": "<b>Phone</b>"}, "battery": {"health_percent": 75, "cycle_count": 900},
             "errors": []}
        r["checks"] = ios.evaluate(r)
        self.assertEqual(r["checks"][0]["level"], "warn")
        html = report.to_html(r)
        self.assertIn("&lt;b&gt;Phone", html)
        self.assertIn("Battery health 75%", report.to_text(r))


if __name__ == "__main__":
    unittest.main()
