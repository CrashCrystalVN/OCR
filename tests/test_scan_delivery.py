"""Logging regressions with temporary SQLite and no external services."""
import os
import queue
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch, Mock

import numpy as np
from booksort.data import scan_log_mixin as log


class ScanDelivery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = log.ldb.LibraryDB(str(self.root / "library.db"), tmp.name)
        self.addCleanup(self.db.close)
        self.app = log.ScanLoggingMixin()
        self.app.csv_lock = threading.Lock()
        self.app._disable_slims_bg = True
        self.app.classification_sync_enabled = True
        self.scan = dict(id=1, text="Toán 10", bin="1R")
        for target in [
            patch.object(log.ldb, "get_db", return_value=self.db),
            patch.object(log.core, "SCAN_LOG_FILE", str(self.root / "log.csv")),
            patch.object(log.core, "SCANS_DIR", str(self.root / "scans")),
            patch.object(log.core.dbglog, "log_debug_error"),
            patch("booksort.data.firebase_sync.schedule_judge_live_push"),
            patch.object(log, "time", Mock(strftime=Mock(return_value="20261217_000001"))),
        ]:
            target.start()
            self.addCleanup(target.stop)

    def rows(self):
        return self.db._connect().execute("SELECT * FROM scans ORDER BY id").fetchall()

    def test_retry_after_clock_change(self):
        self.app._io_q = queue.Queue()
        self.app._append_scan_log(self.scan)
        self.app._append_scan_log(self.scan)
        self.app._write_scan_log_sync(*self.app._io_q.get())
        log.time.strftime.return_value = "20261217_000002"
        self.app._write_scan_log_sync(*self.app._io_q.get())
        self.assertEqual(len(self.rows()), 1)

    def test_distinct_sessions_same_display_number(self):
        for name in ("First", "Second"):
            self.app._append_scan_log(dict(self.scan, text=name), np.zeros((40,40,3), np.uint8))
        self.assertEqual([r["ocr_text"] for r in self.rows()], ["First", "Second"])
        self.assertEqual(len(list((self.root/"scans").glob("*.jpg"))), 2)

    def test_locked_csv_does_not_drop_sqlite(self):
        with patch.object(log, "open", side_effect=PermissionError("busy"), create=True):
            self.app._append_scan_log(self.scan)
        self.assertEqual(len(self.rows()), 1)

    def test_failed_image_does_not_publish_broken_link(self):
        with patch.object(log.cv2, "imwrite", return_value=False), patch.object(log.cv2, "imencode", return_value=(False,None)):
            self.app._write_scan_log_sync(self.scan, np.zeros((40,40,3), np.uint8))
        self.assertEqual(self.rows()[0]["image_path"], "")

    def test_same_operation_separate_messages(self):
        self.app._append_scan_log(dict(self.scan, op_id="book1"))
        log.time.strftime.return_value = "20261217_000002"
        self.app._append_scan_log(dict(self.scan, op_id="book1"))
        self.assertEqual(len(self.rows()), 1)

    def test_retry_preserves_cover_and_csv(self):
        import csv
        for level in (0, 255):
            self.app._append_scan_log(dict(self.scan, op_id="repeat"), np.full((40,40,3), level, np.uint8))
        with (self.root / "log.csv").open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 1)
        stored = self.rows()[0]
        self.assertEqual(rows[0]["scan_id"], stored["scan_uid"])
        image = np.fromfile(self.root / stored["image_path"], dtype=np.uint8)
        self.assertEqual(log.cv2.imdecode(image, 1).max(), 0)

    def test_deferred_engine_change_snapshots_enqueue_state(self):
        self.app._io_q = queue.Queue()
        self.app.active_mode = "mode5"
        self.app.ai_engine = "fast"
        scan = dict(self.scan)
        self.app._append_scan_log(scan)
        self.app.active_mode = "mode1"
        self.app.ai_engine = "hybrid"
        self.app._write_scan_log_sync(*self.app._io_q.get())
        stored = self.rows()[0]
        self.assertEqual(stored["mode_key"], "mode5")
        self.assertEqual(stored["engine"], "fast")
        self.assertNotIn("mode_key", scan)
        self.assertNotIn("engine", scan)

    def test_csv_import_just_before_sqlite_insert_keeps_full_record(self):
        import csv
        original = self.db.record_scan
        csv_path = self.root / "scan_log.csv"

        def import_csv_then_insert(rec):
            self.db.sync_legacy_files(force=True)
            return original(rec)

        self.app.active_mode = "mode5"
        self.app.ai_engine = "fast"
        with patch.object(log.core, "SCAN_LOG_FILE", str(csv_path)), \
                patch.object(self.db, "record_scan", side_effect=import_csv_then_insert):
            self.app._append_scan_log(dict(self.scan, metadata={"title": "Meta"}))
        stored = self.rows()[0]
        self.assertEqual(stored["mode_key"], "mode5")
        self.assertEqual(stored["engine"], "fast")
        self.assertIn("Meta", str(stored["metadata_json"]))
        with csv_path.open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["scan_id"], stored["scan_uid"])

    def test_sqlite_failure_still_writes_csv(self):
        import csv
        with patch.object(self.db, "record_scan", side_effect=RuntimeError("db down")):
            self.app._append_scan_log(dict(self.scan, op_id="dbfail"))
        self.assertEqual(self.rows(), [])
        with (self.root / "log.csv").open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["ocr_text"], "Toán 10")

    def test_duplicate_message_two_writers(self):
        from concurrent.futures import ThreadPoolExecutor
        def write(i):
            self.app._append_scan_log(dict(self.scan, op_id="same"), np.full((40,40,3), i, np.uint8))
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(write, range(8)))
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual(len(list((self.root / "scans").iterdir())), 1)

    def test_fresh_csv_recovery_under_sqlite_failure(self):
        import csv
        csv_path = self.root / "scan_log.csv"
        self.app.active_mode = "mode5"
        self.app.ai_engine = "fast"
        with patch.object(log.core, "SCAN_LOG_FILE", str(csv_path)), \
                patch.object(self.db, "record_scan", side_effect=RuntimeError("db down")):
            self.app._append_scan_log(dict(self.scan, scan_uid="retry-0", bin="1R", text="Sách A"))
            self.app._append_scan_log(dict(self.scan, scan_uid="retry-1", bin="1R", text="Sách B"))
        self.assertEqual(self.rows(), [])
        with csv_path.open(encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            self.assertEqual(reader.fieldnames, log.core.CSV_HEADER)
            rows = list(reader)
        self.assertEqual([r["scan_id"] for r in rows], ["retry-0", "retry-1"])
        self.assertEqual([r["bin"] for r in rows], ["1R", "1R"])
        self.assertEqual([r["mode_key"] for r in rows], ["mode5", "mode5"])
        self.assertEqual([r["engine"] for r in rows], ["fast", "fast"])
        self.db.sync_legacy_files(force=True)
        stored = self.rows()
        self.assertEqual([r["scan_uid"] for r in stored], ["retry-0", "retry-1"])
        self.assertEqual([r["bin"] for r in stored], ["1R", "1R"])
        self.assertEqual([r["mode_key"] for r in stored], ["mode5", "mode5"])
        self.assertEqual([r["engine"] for r in stored], ["fast", "fast"])
        self.db.sync_legacy_files(force=True)
        self.assertEqual(len(self.rows()), 2)

    def test_legacy_csv_upgrade_and_recovery_under_sqlite_failure(self):
        import csv
        csv_path = self.root / "scan_log.csv"
        legacy = (
            "time,extra_col,bin,via,ocr_conf,ocr_text,scan_uid\n"
            "2026-12-17 00:00:00,keep-me,2R,web,0.9,Sách cũ,legacy-0"
        )
        csv_path.write_bytes(b"\xef\xbb\xbf" + legacy.encode("utf-8"))
        self.app.active_mode = "mode5"
        self.app.ai_engine = "fast"
        with patch.object(log.core, "SCAN_LOG_FILE", str(csv_path)), \
                patch.object(self.db, "record_scan", side_effect=RuntimeError("db down")):
            self.app._append_scan_log(dict(self.scan, scan_uid="retry-0", bin="1R", text="Sách A"))
            self.app._append_scan_log(dict(self.scan, scan_uid="retry-1", bin="1R", text="Sách B"))
        self.assertEqual(self.rows(), [])
        raw = csv_path.read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
        with csv_path.open(encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            self.assertEqual(reader.fieldnames, log.core.CSV_HEADER + ["extra_col"])
            rows = list(reader)
        self.assertEqual([r["scan_id"] for r in rows], ["legacy-0", "retry-0", "retry-1"])
        self.assertEqual(rows[0]["extra_col"], "keep-me")
        self.assertEqual(rows[0]["ocr_text"], "Sách cũ")
        self.assertEqual(rows[0]["bin"], "2R")
        self.assertEqual(rows[0]["via"], "web")
        self.assertEqual(rows[0]["ocr_conf"], "0.9")
        self.assertEqual([r["mode_key"] for r in rows], ["", "mode5", "mode5"])
        self.assertEqual([r["engine"] for r in rows], ["", "fast", "fast"])
        self.assertEqual([r["bin"] for r in rows], ["2R", "1R", "1R"])
        self.assertEqual([r["extra_col"] for r in rows], ["keep-me", "", ""])
        self.db.sync_legacy_files(force=True)
        stored = {r["scan_uid"]: r for r in self.rows()}
        self.assertEqual(set(stored), {"legacy-0", "retry-0", "retry-1"})
        self.assertEqual((stored["legacy-0"]["mode_key"], stored["legacy-0"]["engine"], stored["legacy-0"]["bin"]), ("mode1", "hybrid", "2R"))
        for uid in ("retry-0", "retry-1"):
            self.assertEqual((stored[uid]["mode_key"], stored[uid]["engine"], stored[uid]["bin"]), ("mode5", "fast", "1R"))
        self.db.sync_legacy_files(force=True)
        self.assertEqual(len(self.rows()), 3)

    def test_canonical_append_only_reads_header_and_last_byte(self):
        import builtins
        import csv
        csv_path = self.root / "scan_log.csv"
        header = list(log.core.CSV_HEADER)
        existing = [
            [f"2026-12-17 00:00:{i:02d}", "scan", f"id-{i}", f"text-{i}", "1R"]
            + [""] * (len(header) - 5)
            for i in range(20)
        ]
        csv_path.write_bytes(log._encode_csv_rows(existing, header, bom=True))
        real_open = builtins.open
        read_sizes = []

        class GuardedFile:
            def __init__(self, wrapped):
                self._wrapped = wrapped

            def read(self, size=-1):
                if size is None or size < 0:
                    raise AssertionError("full read on canonical append")
                read_sizes.append(size)
                return self._wrapped.read(size)

            def __getattr__(self, name):
                return getattr(self._wrapped, name)

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                self._wrapped.close()
                return False

        def guarded_open(path, mode="r", *args, **kwargs):
            f = real_open(path, mode, *args, **kwargs)
            return GuardedFile(f) if mode == "rb" else f

        row = {
            "time": "2026-12-17 00:01:00", "event": "scan", "scan_id": "new-id",
            "ocr_text": "Sách mới", "bin": "2R", "mode_key": "mode5", "engine": "fast",
        }
        with patch.object(log, "open", side_effect=guarded_open, create=True), \
                patch.object(log, "_read_existing_csv", side_effect=AssertionError("full reread")):
            log._append_scan_row_to_csv(str(csv_path), row)
        self.assertTrue(read_sizes)
        self.assertTrue(csv_path.read_bytes().endswith(b"\r\n"))
        with csv_path.open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 21)
        self.assertEqual(rows[-1]["scan_id"], "new-id")
        self.assertEqual(rows[-1]["bin"], "2R")

    def test_truncated_quoted_legacy_csv_is_unchanged(self):
        csv_path = self.root / "scan_log.csv"
        original = (
            "bin,scan_id,ocr_text\n"
            "1R,legacy-0,\"unterminated\n"
        ).encode("utf-8")
        csv_path.write_bytes(original)
        row = {
            "time": "2026-12-17 00:00:00", "event": "scan", "scan_id": "new-0",
            "ocr_text": "Sách mới", "bin": "1R", "mode_key": "mode1", "engine": "hybrid",
        }
        with self.assertRaises(ValueError):
            log._append_scan_row_to_csv(str(csv_path), row)
        self.assertEqual(csv_path.read_bytes(), original)

    def test_shorter_legacy_header_upgrades_with_scan_id_bin_ocr_text(self):
        import csv
        csv_path = self.root / "scan_log.csv"
        csv_path.write_bytes("scan_id,bin,ocr_text\nlegacy-9,2R,Sách cũ\n".encode("utf-8"))
        row = {
            "time": "2026-12-17 00:00:00", "event": "scan", "scan_id": "new-0",
            "ocr_text": "Sách mới", "bin": "1R", "via": "web", "ai_note": "",
            "ml_bin": "", "ml_conf": "", "llm_bin": "", "agree": "",
            "ocr_conf": 0.5, "ocr_frames": 1, "ocr_agree": 1.0,
            "t_ocr_ms": 0, "t_cls_ms": 0, "t_cmd_ms": 0, "ocr_bad": 0,
            "image": "", "mode_key": "mode1", "engine": "hybrid",
        }
        log._append_scan_row_to_csv(str(csv_path), row)
        self.assertFalse(csv_path.read_bytes().startswith(b"\xef\xbb\xbf"))
        with csv_path.open(encoding="utf-8", newline="") as f:
            reader = csv.DictReader(f)
            self.assertEqual(reader.fieldnames, log.core.CSV_HEADER)
            rows = list(reader)
        self.assertEqual([r["scan_id"] for r in rows], ["legacy-9", "new-0"])
        self.assertEqual([r["bin"] for r in rows], ["2R", "1R"])
        self.assertEqual([r["ocr_text"] for r in rows], ["Sách cũ", "Sách mới"])
        self.assertEqual(rows[0]["time"], "")
        self.assertEqual(rows[1]["mode_key"], "mode1")

    def _sync_state_present(self):
        return self.db._connect().execute(
            "SELECT 1 FROM sync_state WHERE file_key = 'scan_log.csv'"
        ).fetchone() is not None

    @staticmethod
    def _warning_text(warn):
        return " ".join(
            str(arg) for call in warn.call_args_list
            for arg in (call.args + tuple(call.kwargs.values()))
        )

    def test_sync_imports_uppercase_canonical_header(self):
        import csv
        csv_path = self.root / "scan_log.csv"
        header = [name.upper() for name in log.core.CSV_HEADER]
        values = {name: "" for name in log.core.CSV_HEADER}
        values.update({
            "time": "2026-12-17 01:02:03",
            "event": "scan",
            "scan_id": "new-id",
            "ocr_text": "Sách mới",
            "bin": "2R",
            "mode_key": "mode5",
            "engine": "fast",
        })
        with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(header)
            writer.writerow([values[name] for name in log.core.CSV_HEADER])
        result = self.db.sync_legacy_files(force=True)
        self.assertEqual(result["scans"], 1)
        stored = self.rows()
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0]["scan_uid"], "new-id")
        self.assertEqual(stored[0]["bin"], "2R")
        self.assertEqual(stored[0]["mode_key"], "mode5")
        self.assertEqual(stored[0]["engine"], "fast")

    def test_sync_rejects_truncated_quote_and_retries_after_fix(self):
        csv_path = self.root / "scan_log.csv"
        csv_path.write_bytes(b'bin,scan_id,ocr_text\n1R,legacy-0,"SECRET_SCAN_TEXT\n')
        with patch.object(log.ldb._LOG, "warning") as warn:
            result = self.db.sync_legacy_files()
        self.assertEqual(result["scans"], 0)
        self.assertEqual(self.rows(), [])
        self.assertFalse(self._sync_state_present())
        self.assertTrue(warn.called)
        warning_text = self._warning_text(warn)
        self.assertNotIn("SECRET_SCAN_TEXT", warning_text)
        self.assertNotIn("legacy-0", warning_text)
        csv_path.write_text('bin,scan_id,ocr_text\n1R,legacy-0,"fixed"\n', encoding="utf-8")
        result = self.db.sync_legacy_files()
        self.assertEqual(result["scans"], 1)
        stored = self.rows()
        self.assertEqual([(r["scan_uid"], r["bin"], r["ocr_text"]) for r in stored],
                         [("legacy-0", "1R", "fixed")])
        self.assertTrue(self._sync_state_present())

    def test_sync_rejects_blank_and_duplicate_headers(self):
        csv_path = self.root / "scan_log.csv"
        cases = [
            "bin,scan_id,SCAN_ID,ocr_text\n1R,dup-0,dup-1,Text\n",
            "bin,,scan_id,ocr_text\n1R,,dup-0,Text\n",
            " ,bin,scan_id,ocr_text\nx,1R,dup-0,Text\n",
        ]
        for content in cases:
            with self.subTest(content=content):
                csv_path.write_text(content, encoding="utf-8")
                with patch.object(log.ldb._LOG, "warning") as warn:
                    result = self.db.sync_legacy_files()
                self.assertEqual(result["scans"], 0)
                self.assertEqual(self.rows(), [])
                self.assertFalse(self._sync_state_present())
                self.assertTrue(warn.called)
                self.assertNotIn("dup-0", self._warning_text(warn))

    def test_sync_rejects_incorrect_row_width_and_retries_after_fix(self):
        csv_path = self.root / "scan_log.csv"
        for content in (
            "bin,scan_id,ocr_text\n1R,extra-0,Text,unexpected\n",
            "bin,scan_id,ocr_text\n1R,short-0\n",
        ):
            with self.subTest(content=content):
                csv_path.write_text(content, encoding="utf-8")
                with patch.object(log.ldb._LOG, "warning") as warn:
                    result = self.db.sync_legacy_files()
                self.assertEqual(result["scans"], 0)
                self.assertEqual(self.rows(), [])
                self.assertFalse(self._sync_state_present())
                self.assertTrue(warn.called)
                warning_text = self._warning_text(warn)
                self.assertNotIn("extra-0", warning_text)
                self.assertNotIn("unexpected", warning_text)
        csv_path.write_text("bin,scan_id,ocr_text\n1R,fixed-0,Text\n", encoding="utf-8")
        result = self.db.sync_legacy_files()
        self.assertEqual(result["scans"], 1)
        self.assertEqual([r["scan_uid"] for r in self.rows()], ["fixed-0"])

    def test_sync_allows_missing_uid_and_skips_empty_rows(self):
        csv_path = self.root / "scan_log.csv"
        csv_path.write_text(
            " time , BIN , ocr_text \n"
            "\n"
            "2026-12-17 03:00:00,2R,Sách cũ\n"
            ", ,\n"
            "2026-12-17 03:00:01,1R,Sách hai\n",
            encoding="utf-8",
        )
        result = self.db.sync_legacy_files(force=True)
        self.assertEqual(result["scans"], 2)
        stored = self.rows()
        self.assertEqual(
            [r["scan_uid"] for r in stored],
            ["csv_1_2026-12-17 03:00:00", "csv_2_2026-12-17 03:00:01"],
        )
        self.assertEqual([r["bin"] for r in stored], ["2R", "1R"])

    def test_sync_rejects_unrelated_headers_and_retries_after_fix(self):
        csv_path = self.root / "scan_log.csv"
        cases = [
            ("foo,bar\nabc,def\n", ("abc", "def")),
            ("scan_id;bin;ocr_text\nsemi-0;1R;SECRET_SEMI_TEXT\n", ("semi-0", "SECRET_SEMI_TEXT")),
        ]
        for content, secrets in cases:
            with self.subTest(content=content):
                csv_path.write_text(content, encoding="utf-8")
                with patch.object(log.ldb._LOG, "warning") as warn:
                    result = self.db.sync_legacy_files()
                self.assertEqual(result["scans"], 0)
                self.assertEqual(self.rows(), [])
                self.assertFalse(self._sync_state_present())
                self.assertTrue(warn.called)
                warning_text = self._warning_text(warn)
                for secret in secrets:
                    self.assertNotIn(secret, warning_text)
        csv_path.write_text("bin,scan_id,ocr_text\n1R,fixed-0,Sách đúng\n", encoding="utf-8")
        result = self.db.sync_legacy_files()
        self.assertEqual(result["scans"], 1)
        stored = self.rows()
        self.assertEqual([(r["scan_uid"], r["bin"], r["ocr_text"]) for r in stored],
                         [("fixed-0", "1R", "Sách đúng")])
        self.assertTrue(self._sync_state_present())

    def test_sync_rejects_invalid_utf8_and_retries_after_fix(self):
        csv_path = self.root / "scan_log.csv"
        csv_path.write_text("bin,scan_id,ocr_text\n1R,good-0,Sách tốt\n", encoding="utf-8")
        self.assertEqual(self.db.sync_legacy_files()["scans"], 1)
        conn = self.db._connect()
        marker_before = dict(conn.execute(
            "SELECT mtime, size, synced_at FROM sync_state WHERE file_key = 'scan_log.csv'"
        ).fetchone())
        csv_path.write_bytes(b"bin,scan_id,ocr_text\n1R,bad-0,\xffSECRET_SCAN_TEXT\n")
        with patch.object(log.ldb._LOG, "warning") as warn:
            result = self.db.sync_legacy_files()
        self.assertEqual(result["scans"], 0)
        self.assertEqual([r["scan_uid"] for r in self.rows()], ["good-0"])
        marker_after = dict(conn.execute(
            "SELECT mtime, size, synced_at FROM sync_state WHERE file_key = 'scan_log.csv'"
        ).fetchone())
        self.assertEqual(marker_after, marker_before)
        self.assertTrue(warn.called)
        warning_text = self._warning_text(warn)
        self.assertNotIn("SECRET_SCAN_TEXT", warning_text)
        self.assertNotIn("bad-0", warning_text)
        csv_path.write_text("bin,scan_id,ocr_text\n1R,fixed-1,Sách sửa\n", encoding="utf-8")
        self.assertEqual(self.db.sync_legacy_files()["scans"], 1)
        stored = self.rows()
        self.assertEqual([(r["scan_uid"], r["bin"], r["ocr_text"]) for r in stored],
                         [("good-0", "1R", "Sách tốt"), ("fixed-1", "1R", "Sách sửa")])
        marker_fixed = dict(conn.execute(
            "SELECT mtime, size, synced_at FROM sync_state WHERE file_key = 'scan_log.csv'"
        ).fetchone())
        self.assertNotEqual(marker_fixed, marker_before)

    @staticmethod
    def _csv_rows(path):
        import csv
        with path.open(encoding="utf-8-sig", newline="") as f:
            return list(csv.DictReader(f))

    def test_multiple_rotations_during_outage_preserve_every_scan(self):
        csv_path = self.root / "scan_log.csv"
        rotated_path = self.root / "scan_log.csv.1"
        self.app.active_mode = "mode5"
        self.app.ai_engine = "fast"
        with patch.object(log.core, "SCAN_LOG_FILE", str(csv_path)), \
                patch.object(log, "_SCAN_LOG_ROTATE_BYTES", 100), \
                patch.object(log.ldb, "get_db", side_effect=RuntimeError("db down")):
            for i in range(5):
                self.app._append_scan_log(dict(
                    self.scan, scan_uid=f"outage-{i}", bin="1R",
                    text=f"Sách {i} " + "x" * 150,
                ))
        self.assertEqual(self.rows(), [])
        self.assertTrue(rotated_path.is_file())
        delivered = self._csv_rows(rotated_path) + self._csv_rows(csv_path)
        self.assertEqual([r["scan_id"] for r in delivered],
                         [f"outage-{i}" for i in range(5)])
        self.assertEqual([r["mode_key"] for r in delivered], ["mode5"] * 5)
        self.assertEqual([r["engine"] for r in delivered], ["fast"] * 5)
        result = self.db.sync_legacy_files()
        self.assertEqual(result["scans"], 5)
        self.assertEqual([r["scan_uid"] for r in self.rows()],
                         [f"outage-{i}" for i in range(5)])
        conn = self.db._connect()
        keys = {r["file_key"] for r in conn.execute("SELECT file_key FROM sync_state").fetchall()}
        self.assertTrue({"scan_log.csv.1", "scan_log.csv"} <= keys)
        self.db.sync_legacy_files(force=True)
        self.assertEqual(len(self.rows()), 5)
        with patch.object(log.core, "SCAN_LOG_FILE", str(csv_path)), \
                patch.object(log, "_SCAN_LOG_ROTATE_BYTES", 100):
            self.app._append_scan_log(dict(
                self.scan, scan_uid="recovered-0", bin="1R",
                text="Sách sau phục hồi " + "y" * 150,
            ))
        self.db.sync_legacy_files()
        self.assertEqual([r["scan_uid"] for r in self.rows()],
                         [f"outage-{i}" for i in range(5)] + ["recovered-0"])

    def test_sync_imports_orphan_rotated_file_alone(self):
        rotated_path = self.root / "scan_log.csv.1"
        rotated_path.write_text(
            "bin,scan_id,ocr_text\n1R,old-0,Sách cũ\n", encoding="utf-8"
        )
        result = self.db.sync_legacy_files()
        self.assertEqual(result["scans"], 1)
        stored = self.rows()
        self.assertEqual([(r["scan_uid"], r["ocr_text"]) for r in stored],
                         [("old-0", "Sách cũ")])
        conn = self.db._connect()
        self.assertIsNotNone(conn.execute(
            "SELECT 1 FROM sync_state WHERE file_key = 'scan_log.csv.1'"
        ).fetchone())
        self.assertIsNone(conn.execute(
            "SELECT 1 FROM sync_state WHERE file_key = 'scan_log.csv'"
        ).fetchone())

    def test_malformed_rotated_file_is_isolated_and_retried(self):
        csv_path = self.root / "scan_log.csv"
        rotated_path = self.root / "scan_log.csv.1"
        rotated_path.write_bytes(
            b'bin,scan_id,ocr_text\n1R,bad-0,"unterminated\n'
        )
        csv_path.write_text(
            "bin,scan_id,ocr_text\n1R,good-0,Sách tốt\n", encoding="utf-8"
        )
        with patch.object(log.ldb._LOG, "warning") as warn:
            result = self.db.sync_legacy_files()
        self.assertEqual(result["scans"], 1)
        self.assertEqual([r["scan_uid"] for r in self.rows()], ["good-0"])
        self.assertTrue(warn.called)
        warning_text = self._warning_text(warn)
        self.assertNotIn("unterminated", warning_text)
        conn = self.db._connect()
        self.assertIsNone(conn.execute(
            "SELECT 1 FROM sync_state WHERE file_key = 'scan_log.csv.1'"
        ).fetchone())
        self.assertIsNotNone(conn.execute(
            "SELECT 1 FROM sync_state WHERE file_key = 'scan_log.csv'"
        ).fetchone())
        rotated_path.write_text(
            "bin,scan_id,ocr_text\n1R,old-0,Sách cũ\n", encoding="utf-8"
        )
        result = self.db.sync_legacy_files()
        self.assertEqual(result["scans"], 1)
        self.assertEqual([r["scan_uid"] for r in self.rows()],
                         ["good-0", "old-0"])
        self.db.sync_legacy_files(force=True)
        self.assertEqual(len(self.rows()), 2)

    def test_scan_sync_tombstones_and_idempotent_retries_both_files(self):
        rotated_path = self.root / "scan_log.csv.1"
        csv_path = self.root / "scan_log.csv"
        rotated_path.write_text(
            "bin,scan_id,ocr_text\n"
            "1R,dead-0,Sách xóa\n"
            "1R,keep-0,Sách giữ\n",
            encoding="utf-8",
        )
        csv_path.write_text(
            "bin,scan_id,ocr_text\n"
            "1R,dead-1,Sách xóa hai\n"
            "1R,keep-1,Sách giữ hai\n",
            encoding="utf-8",
        )
        with self.db.transaction() as conn:
            conn.execute(
                "INSERT INTO scan_tombstones(scan_uid, deleted_at) VALUES (?, ?)",
                ("dead-0", "2026-12-17 00:00:00"),
            )
            conn.execute(
                "INSERT INTO scan_tombstones(scan_uid, deleted_at) VALUES (?, ?)",
                ("dead-1", "2026-12-17 00:00:00"),
            )
        result = self.db.sync_legacy_files()
        self.assertEqual(result["scans"], 2)
        self.assertEqual([r["scan_uid"] for r in self.rows()],
                         ["keep-0", "keep-1"])
        result = self.db.sync_legacy_files()
        self.assertEqual(result["scans"], 0)
        self.db.sync_legacy_files(force=True)
        self.assertEqual([r["scan_uid"] for r in self.rows()],
                         ["keep-0", "keep-1"])

    def test_previously_imported_legacy_rows_without_ids_not_duplicated(self):
        csv_path = self.root / "scan_log.csv"
        rotated_path = self.root / "scan_log.csv.1"
        csv_path.write_text(
            "time,bin,ocr_text\n"
            "2026-12-17 03:00:00,2R,Sách cũ\n",
            encoding="utf-8",
        )
        self.assertEqual(self.db.sync_legacy_files()["scans"], 1)
        stored = self.rows()
        self.assertEqual(stored[0]["scan_uid"], "csv_1_2026-12-17 03:00:00")
        csv_path.replace(rotated_path)
        csv_path.write_text(
            "time,bin,ocr_text\n"
            "2026-12-17 03:00:00,1R,Sách mới hoàn toàn khác\n",
            encoding="utf-8",
        )
        result = self.db.sync_legacy_files()
        self.assertEqual(result["scans"], 1)
        stored = self.rows()
        self.assertEqual(len(stored), 2)
        self.assertEqual(len({r["scan_uid"] for r in stored}), 2)
        self.assertEqual([(r["ocr_text"], r["bin"]) for r in stored],
                         [("Sách cũ", "2R"), ("Sách mới hoàn toàn khác", "1R")])
        result = self.db.sync_legacy_files()
        self.assertEqual(result["scans"], 0)
        self.db.sync_legacy_files(force=True)
        self.assertEqual(len(self.rows()), 2)

    def test_timestamp_free_repeated_force_sync_keeps_one_record(self):
        csv_path = self.root / "scan_log.csv"
        csv_path.write_text("bin,ocr_text\n1R,alpha\n", encoding="utf-8")
        for ts in ("2026-12-17 01:00:00", "2026-12-17 02:00:00", "2026-12-17 03:00:00"):
            with patch.object(log.ldb, "now_str", return_value=ts):
                self.db.sync_legacy_files(force=True)
        stored = self.rows()
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0]["scan_uid"], "csv_1_")
        self.assertEqual(stored[0]["scanned_at"], "2026-12-17 01:00:00")

    def test_force_replay_preserves_corrected_bin_and_deletion(self):
        csv_path = self.root / "scan_log.csv"
        csv_path.write_text("bin,ocr_text\n1R,alpha\n", encoding="utf-8")
        self.assertEqual(self.db.sync_legacy_files()["scans"], 1)
        with self.db.transaction() as conn:
            conn.execute("UPDATE scans SET bin = '2R' WHERE scan_uid = 'csv_1_'")
        self.db.sync_legacy_files(force=True)
        stored = self.rows()
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0]["bin"], "2R")
        self.assertTrue(self.db.delete_scan(stored[0]["id"]))
        self.db.sync_legacy_files(force=True)
        self.assertEqual(self.rows(), [])

    def test_rotated_collision_rows_keep_deterministic_uids(self):
        csv_path = self.root / "scan_log.csv"
        rotated_path = self.root / "scan_log.csv.1"
        rotated_path.write_text("bin,ocr_text\n1R,old\n", encoding="utf-8")
        csv_path.write_text("bin,ocr_text\n2R,new\n", encoding="utf-8")
        self.assertEqual(self.db.sync_legacy_files()["scans"], 2)
        first = {r["ocr_text"]: r["scan_uid"] for r in self.rows()}
        self.assertEqual(set(first), {"old", "new"})
        csv_path.replace(rotated_path)
        csv_path.write_text("bin,ocr_text\nPASS,newer\n", encoding="utf-8")
        self.assertEqual(self.db.sync_legacy_files()["scans"], 1)
        second = {r["ocr_text"]: r["scan_uid"] for r in self.rows()}
        self.assertEqual(set(second), {"old", "new", "newer"})
        self.assertEqual(second["old"], first["old"])
        self.assertEqual(second["new"], first["new"])
        self.db.sync_legacy_files(force=True)
        self.assertEqual(len(self.rows()), 3)

    def test_failed_rotation_rename_still_appends_to_active_csv(self):
        csv_path = self.root / "scan_log.csv"
        header = list(log.core.CSV_HEADER)
        existing = [
            ["2026-12-17 00:00:00", "scan", "keep-0", "text", "1R"] + [""] * (len(header) - 5),
        ]
        csv_path.write_bytes(log._encode_csv_rows(existing, header, bom=True))
        with patch.object(log.core, "SCAN_LOG_FILE", str(csv_path)), \
                patch.object(log, "_SCAN_LOG_ROTATE_BYTES", 10), \
                patch.object(log.ldb, "get_db", side_effect=RuntimeError("db down")), \
                patch.object(log.os, "replace", side_effect=PermissionError("locked")):
            self.app._write_scan_log_sync(dict(self.scan, scan_uid="after-fail", bin="2R", text="Sách mới"))
        self.assertFalse((self.root / "scan_log.csv.1").exists())
        stored = self._csv_rows(csv_path)
        self.assertEqual([r["scan_id"] for r in stored], ["keep-0", "after-fail"])

    def test_healthy_repeated_rotations_without_sync(self):
        csv_path = self.root / "scan_log.csv"
        rotated_path = self.root / "scan_log.csv.1"
        real_replace = log.os.replace
        rotations = []

        def tracking_replace(src, dst, *args, **kwargs):
            if str(dst) == str(rotated_path):
                rotations.append(src)
            return real_replace(src, dst, *args, **kwargs)

        with patch.object(log.core, "SCAN_LOG_FILE", str(csv_path)), \
                patch.object(log, "_SCAN_LOG_ROTATE_BYTES", 512), \
                patch.object(log.os, "replace", side_effect=tracking_replace):
            for i in range(60):
                self.app._append_scan_log(dict(
                    self.scan, scan_uid=f"healthy-{i}", bin="1R",
                    text=f"Sách khỏe {i} " + "x" * 60,
                ))
        self.assertEqual(len(self.rows()), 60)
        self.assertGreaterEqual(len(rotations), 2)
        self.assertTrue(rotated_path.is_file())
        self.assertLess(csv_path.stat().st_size, 512 + 700)
        stored = {r["scan_uid"] for r in self.rows()}
        delivered = self._csv_rows(rotated_path) + self._csv_rows(csv_path)
        self.assertTrue(delivered)
        for row in delivered:
            self.assertIn(row["scan_id"], stored)
        conn = self.db._connect()
        self.assertIsNone(conn.execute(
            "SELECT 1 FROM sync_state WHERE file_key = 'scan_log.csv.1'"
        ).fetchone())

    def test_partial_unsynced_archive_never_overwritten_by_later_success(self):
        header = list(log.core.CSV_HEADER)
        for case in ("missing_record", "missing_uid", "malformed", "unrelated_header"):
            with self.subTest(case=case):
                case_dir = self.root / case
                case_dir.mkdir()
                csv_path = case_dir / "scan_log.csv"
                rotated_path = case_dir / "scan_log.csv.1"
                present_uid = f"arch-present-{case}"
                active_uid = f"active-{case}"
                self.db.record_scan(dict(scan_uid=present_uid, text="Archive", bin="1R"))
                active_rows = [
                    ["2026-12-17 00:00:00", "scan", active_uid, "Active", "1R"]
                    + [""] * (len(header) - 5)
                ]
                csv_path.write_bytes(log._encode_csv_rows(active_rows, header, bom=True))
                if case == "missing_record":
                    archive_rows = [
                        ["2026-12-17 00:00:00", "scan", present_uid, "Archive", "1R"]
                        + [""] * (len(header) - 5),
                        ["2026-12-17 00:00:01", "scan", f"arch-unsynced-{case}", "Unsynced", "1R"]
                        + [""] * (len(header) - 5),
                    ]
                    rotated_path.write_bytes(log._encode_csv_rows(archive_rows, header, bom=True))
                elif case == "missing_uid":
                    archive_rows = [
                        ["2026-12-17 00:00:00", "scan", "", "No UID", "1R"]
                        + [""] * (len(header) - 5),
                    ]
                    rotated_path.write_bytes(log._encode_csv_rows(archive_rows, header, bom=True))
                elif case == "malformed":
                    rotated_path.write_bytes(b'bin,scan_id,ocr_text\n1R,bad-0,"unterminated\n')
                else:
                    rotated_path.write_text("foo,bar\nabc,def\n", encoding="utf-8")
                original_archive = rotated_path.read_bytes()
                later_uid = f"later-{case}"
                with patch.object(log.core, "SCAN_LOG_FILE", str(csv_path)), \
                        patch.object(log, "_SCAN_LOG_ROTATE_BYTES", 50):
                    self.app._append_scan_log(dict(
                        self.scan, scan_uid=later_uid, bin="1R", text="Later success",
                    ))
                self.assertEqual(rotated_path.read_bytes(), original_archive)
                active_ids = [r["scan_id"] for r in self._csv_rows(csv_path)]
                self.assertEqual(active_ids, [active_uid, later_uid])
                stored_ids = {r["scan_uid"] for r in self.rows()}
                self.assertIn(later_uid, stored_ids)

    def test_rotated_archive_uses_per_row_scan_uid_precedence(self):
        csv_path = self.root / "scan_log.csv"
        rotated_path = self.root / "scan_log.csv.1"
        self.db.record_scan(dict(scan_uid="known", text="Known", bin="1R"))
        rotated_path.write_text(
            "scan_uid,scan_id,bin\n"
            "missing,known,1R\n",
            encoding="utf-8",
        )
        original_archive = rotated_path.read_bytes()
        self.assertEqual(log._rotated_archive_uids(str(rotated_path)), ["missing"])
        header = list(log.core.CSV_HEADER)
        active_rows = [
            ["2026-12-17 00:00:00", "scan", "active-mixed", "Active", "1R"]
            + [""] * (len(header) - 5)
        ]
        csv_path.write_bytes(log._encode_csv_rows(active_rows, header, bom=True))
        later_uid = "later-mixed"
        with patch.object(log.core, "SCAN_LOG_FILE", str(csv_path)), \
                patch.object(log, "_SCAN_LOG_ROTATE_BYTES", 50):
            self.app._append_scan_log(dict(
                self.scan, scan_uid=later_uid, bin="1R", text="Later success",
            ))
        self.assertEqual(rotated_path.read_bytes(), original_archive)
        active_ids = [r["scan_id"] for r in self._csv_rows(csv_path)]
        self.assertEqual(active_ids, ["active-mixed", later_uid])
        self.assertIn(later_uid, {r["scan_uid"] for r in self.rows()})
        self.db.sync_legacy_files(force=True)
        self.assertIn("missing", {r["scan_uid"] for r in self.rows()})

    def test_stale_sync_state_does_not_overwrite_unrecorded_archive_ids(self):
        csv_path = self.root / "scan_log.csv"
        rotated_path = self.root / "scan_log.csv.1"
        archive_header = "bin,scan_id,ocr_text\n"
        recorded = "1R,seen-000000,OldBook\n"
        rotated_path.write_text(archive_header + recorded, encoding="utf-8")
        self.assertEqual(self.db.sync_legacy_files()["scans"], 1)
        synced_stat = rotated_path.stat()
        replacement = "1R,lost-000000,NewBook\n"
        self.assertEqual(len(recorded.encode("utf-8")), len(replacement.encode("utf-8")))
        rotated_path.write_text(archive_header + replacement, encoding="utf-8")
        os.utime(rotated_path, ns=(synced_stat.st_atime_ns, synced_stat.st_mtime_ns))
        self.assertTrue(log._rotated_log_is_synced(str(rotated_path)))
        self.assertEqual(rotated_path.stat().st_size, synced_stat.st_size)
        header = list(log.core.CSV_HEADER)
        active_rows = [
            ["2026-12-17 00:00:00", "scan", "active-stale", "Active", "1R"]
            + [""] * (len(header) - 5)
        ]
        csv_path.write_bytes(log._encode_csv_rows(active_rows, header, bom=True))
        original_archive = rotated_path.read_bytes()
        later_uid = "later-stale"
        with patch.object(log.core, "SCAN_LOG_FILE", str(csv_path)), \
                patch.object(log, "_SCAN_LOG_ROTATE_BYTES", 50):
            self.app._append_scan_log(dict(
                self.scan, scan_uid=later_uid, bin="1R", text="Later success",
            ))
        self.assertEqual(rotated_path.read_bytes(), original_archive)
        self.assertEqual([r["scan_id"] for r in self._csv_rows(csv_path)],
                         ["active-stale", later_uid])
        self.db.record_scan(dict(scan_uid="lost-000000", text="NewBook", bin="1R"))
        after_uid = "after-stale"
        with patch.object(log.core, "SCAN_LOG_FILE", str(csv_path)), \
                patch.object(log, "_SCAN_LOG_ROTATE_BYTES", 50):
            self.app._append_scan_log(dict(
                self.scan, scan_uid=after_uid, bin="1R", text="After record",
            ))
        self.assertEqual([r["scan_id"] for r in self._csv_rows(rotated_path)],
                         ["active-stale", later_uid])
        self.assertEqual([r["scan_id"] for r in self._csv_rows(csv_path)],
                         [after_uid])


    def test_label_last_saves_cover_bank_after_reject_without_duplicates(self):
        crop = np.full((120, 120, 3), 180, dtype=np.uint8)
        scan = dict(id=9, bin="1R", text="Toán 10 Kết Nối", mode_key="mode1", review_crop=crop)
        self.app.stats_lock = threading.Lock()
        self.app.stats = {"ok": 0, "fix": 0}
        self.app.store = Mock()
        self.app.cover_bank = Mock()
        self.app.log_ai = Mock()
        self.app._refresh_stats = Mock()
        self.app._retrain_ml = Mock()
        with patch.object(log.core.VisualCoverBank, "extract_tight_book_crop", return_value=crop):
            self.assertTrue(self.app.label_last("REJECT", scan=scan))
            self.app.cover_bank.add_cover.assert_not_called()
            self.assertTrue(self.app.label_last("1R", scan=scan))
            self.app.cover_bank.add_cover.assert_called_once()
            self.assertTrue(self.app.label_last("2R", scan=scan))
            self.app.cover_bank.add_cover.assert_called_once()

    def test_rotated_log_negative_cache_stores_two_tuple(self):
        rotated_path = self.root / "scan_log.csv.1"
        rotated_path.write_text("bin,scan_id,ocr_text\n1R,missing-0,Sách A\n", encoding="utf-8")
        cache = {}
        self.assertFalse(log._rotated_log_can_replace(str(rotated_path), 1, cache))
        entry = cache[str(rotated_path)]
        self.assertEqual(len(entry), 2)
        self.assertIsInstance(entry[0], tuple)
        self.assertIsInstance(entry[1], float)
        with patch.object(log, "_rotated_log_is_synced", return_value=True):
            self.assertFalse(log._rotated_log_can_replace(str(rotated_path), 1, cache))
        self.assertEqual(len(cache[str(rotated_path)]), 2)

    def test_learn_store_retract_user_pattern_normalizes_mode_key(self):
        from booksort.ocr.core import LearnStore
        store = LearnStore(str(self.root / "learned_books.json"))
        store.add("Toán 10", "1R", src="user", mode_key="mode1")
        self.assertIsNotNone(store.lookup("Toán 10", mode_key="mode1"))
        store.retract_user_pattern("Toán 10", "1R", " MODE1 ")
        self.assertIsNone(store.lookup("Toán 10", mode_key="mode1"))

    def test_legacy_tombstone_skips_deleted_row_and_allows_different_row_at_same_slot(self):
        import sqlite3
        csv_path = self.root / "scan_log.csv"
        csv_path.write_text(
            "time,bin,ocr_text\n"
            "2026-12-17 03:00:00,2R,Sách cũ đã xóa\n",
            encoding="utf-8",
        )
        self.assertEqual(self.db.sync_legacy_files(force=True)["scans"], 1)
        deleted_id = self.rows()[0]["id"]
        self.assertTrue(self.db.delete_scan(deleted_id))
        self.assertEqual(self.db.sync_legacy_files(force=True)["scans"], 0)
        self.assertEqual(self.rows(), [])
        csv_path.write_text(
            "time,bin,ocr_text\n"
            "2026-12-17 03:00:00,1R,Sách mới hoàn toàn khác\n",
            encoding="utf-8",
        )
        self.assertEqual(self.db.sync_legacy_files(force=True)["scans"], 1)
        stored = self.rows()
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0]["ocr_text"], "Sách mới hoàn toàn khác")
        self.assertTrue(stored[0]["scan_uid"].startswith("csv_1_2026-12-17 03:00:00_"))
        legacy_db_path = self.root / "legacy_tomb.db"
        raw_conn = sqlite3.connect(str(legacy_db_path))
        raw_conn.execute("CREATE TABLE scan_tombstones (scan_uid TEXT PRIMARY KEY, deleted_at TEXT NOT NULL)")
        raw_conn.execute("INSERT INTO scan_tombstones(scan_uid, deleted_at) VALUES ('csv_1_2026-12-17 03:00:00', '2026-12-17 00:00:00')")
        raw_conn.commit()
        raw_conn.close()
        migrated_db = log.ldb.LibraryDB(str(legacy_db_path), str(self.root))
        try:
            cols = {r["name"] for r in migrated_db._connect().execute("PRAGMA table_info(scan_tombstones)").fetchall()}
            self.assertIn("row_fingerprint", cols)
            csv_path.write_text(
                "time,bin,ocr_text\n"
                "2026-12-17 03:00:00,1R,Bất kỳ nội dung nào\n",
                encoding="utf-8",
            )
            self.assertEqual(migrated_db.sync_legacy_files(force=True)["scans"], 0)
        finally:
            migrated_db.close()
