import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from booksort.library.db import LibraryDB


class ScanTombstoneTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmpdir = self._tmp.name
        self.db = LibraryDB(os.path.join(self.tmpdir, "library.sqlite"), base_dir=self.tmpdir)

    def tearDown(self):
        self.db.close()
        self._tmp.cleanup()

    def test_tombstoned_scan_uid_is_not_resurrected(self):
        first = self.db.record_scan({"scan_uid": "retry-1"})
        self.assertTrue(first)
        self.assertEqual(first["scan_uid"], "retry-1")
        self.assertTrue(self.db.delete_scan(first["id"]))

        replayed = self.db.record_scan({"scan_uid": "retry-1"})
        self.assertEqual(replayed, {})
        self.assertEqual(self.db.list_scans()["total"], 0)

    def test_tombstone_matches_whitespace_and_scan_id_alias(self):
        first = self.db.record_scan({"scan_uid": "  retry-ws  "})
        self.assertEqual(first["scan_uid"], "retry-ws")
        self.assertTrue(self.db.delete_scan(first["id"]))

        self.assertEqual(self.db.record_scan({"scan_uid": "retry-ws"}), {})
        self.assertEqual(self.db.record_scan({"scan_id": "  retry-ws  "}), {})
        self.assertEqual(self.db.list_scans()["total"], 0)

    def test_scan_id_alias_recorded_stripped_and_tombstoned(self):
        first = self.db.record_scan({"scan_id": "  alias-1  "})
        self.assertEqual(first["scan_uid"], "alias-1")
        self.assertTrue(self.db.delete_scan(first["id"]))

        self.assertEqual(self.db.record_scan({"scan_uid": "alias-1"}), {})
        self.assertEqual(self.db.record_scan({"scan_id": "alias-1"}), {})
        self.assertEqual(self.db.list_scans()["total"], 0)

    def test_valid_duplicate_returns_existing_scan(self):
        first = self.db.record_scan({"scan_uid": "dup-1", "via": "first"})
        second = self.db.record_scan({"scan_uid": "dup-1", "via": "second"})
        self.assertEqual(second["id"], first["id"])
        self.assertEqual(second["via"], "first")
        self.assertEqual(self.db.list_scans()["total"], 1)

    def test_different_physical_scans_are_distinct(self):
        first = self.db.record_scan({"scan_uid": "phys-1"})
        second = self.db.record_scan({"scan_uid": "phys-2"})
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(self.db.list_scans()["total"], 2)

    def test_empty_uid_generates_unique_nonempty_ids(self):
        r1 = self.db.record_scan({"scan_uid": ""})
        r2 = self.db.record_scan({"scan_id": "   "})
        r3 = self.db.record_scan({})
        uids = [r1["scan_uid"], r2["scan_uid"], r3["scan_uid"]]
        for uid in uids:
            self.assertTrue(uid)
            self.assertEqual(uid, uid.strip())
        self.assertEqual(len(set(uids)), 3)
        self.assertEqual(self.db.list_scans()["total"], 3)

    def test_whitespace_primary_falls_back_to_alias_stripped(self):
        active = self.db.record_scan({"scan_uid": "alias-ws", "via": "first"})
        self.assertTrue(active)
        replayed = self.db.record_scan({"scan_uid": "   ", "scan_id": "  alias-ws  "})
        self.assertEqual(replayed["id"], active["id"])
        self.assertEqual(replayed["via"], "first")

        self.assertTrue(self.db.delete_scan(active["id"]))
        self.assertEqual(self.db.record_scan({"scan_uid": "   ", "scan_id": "alias-ws"}), {})
        self.assertEqual(self.db.record_scan({"scan_uid": " ", "scan_id": "  alias-ws  "}), {})
        self.assertEqual(self.db.list_scans()["total"], 0)

    def test_csv_blank_padded_primary_uses_tombstoned_alias(self):
        first = self.db.record_scan({"scan_uid": "csv-alias-1"})
        self.assertTrue(self.db.delete_scan(first["id"]))

        csv_path = os.path.join(self.tmpdir, "scan_log.csv")
        with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
            import csv
            writer = csv.DictWriter(
                f,
                fieldnames=["scan_uid", "scan_id", "time", "ocr_text", "bin", "via", "ai_note", "ocr_conf"],
            )
            writer.writeheader()
            writer.writerow({
                "scan_uid": "   ",
                "scan_id": "  csv-alias-1  ",
                "time": "2026-01-01 00:00:00",
                "ocr_text": "ghost",
                "bin": "PASS",
                "via": "sync",
                "ai_note": "",
                "ocr_conf": "0.9",
            })
            writer.writerow({
                "scan_uid": "   ",
                "scan_id": "   ",
                "time": "2026-01-02 00:00:00",
                "ocr_text": "fresh",
                "bin": "PASS",
                "via": "sync",
                "ai_note": "",
                "ocr_conf": "0.9",
            })

        self.db.sync_legacy_files(force=True)
        scans = self.db.list_scans()
        self.assertEqual(scans["total"], 1)
        imported = scans["items"][0]
        self.assertTrue(imported["scan_uid"].startswith("csv_2_"))
        self.assertNotEqual(imported["scan_uid"], "   ")

    def test_csv_sync_reads_tombstones_inside_active_transaction(self):
        csv_path = os.path.join(self.tmpdir, "scan_log.csv")
        with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
            import csv
            writer = csv.DictWriter(
                f,
                fieldnames=["scan_uid", "time", "ocr_text", "bin", "via", "ai_note", "ocr_conf"],
            )
            writer.writeheader()
            writer.writerow({
                "scan_uid": "txn-1",
                "time": "2026-01-01 00:00:00",
                "ocr_text": "book",
                "bin": "PASS",
                "via": "sync",
                "ai_note": "",
                "ocr_conf": "0.9",
            })

        conn = self.db._connect()
        tombstone_reads = []
        previous_trace = conn.set_trace_callback(
            lambda sql: tombstone_reads.append((sql, conn.in_transaction))
            if "scan_tombstones" in sql
            else None
        )
        try:
            self.db.sync_legacy_files(force=True)
        finally:
            conn.set_trace_callback(previous_trace)

        self.assertEqual(len(tombstone_reads), 1)
        self.assertIn("SELECT scan_uid FROM scan_tombstones", tombstone_reads[0][0])
        self.assertTrue(tombstone_reads[0][1])
        self.assertEqual(self.db.list_scans()["total"], 1)

    def test_deleted_uid_does_not_block_a_different_scan(self):
        first = self.db.record_scan({"scan_uid": "old-1"})
        self.assertTrue(self.db.delete_scan(first["id"]))

        fresh = self.db.record_scan({"scan_uid": "new-1"})
        self.assertTrue(fresh)
        self.assertEqual(fresh["scan_uid"], "new-1")
        self.assertEqual(self.db.list_scans()["total"], 1)


if __name__ == "__main__":
    unittest.main()
