# -*- coding: utf-8 -*-
"""Kiểm thử kiến trúc Giai đoạn 1 (P0): package booksort/, I/O nguyên tử, config, circuit breaker, ESP32 protocol & prune log."""

import json
import os
import tempfile
import unittest

from booksort.ocr import core as core
from booksort.vision import gemini_vision as gv
from booksort.library import db as ldb
from booksort.ui import desktop_app as uim
from booksort.core.circuit_breaker import CloudCircuitBreaker
from booksort.core.config import collect_app_config
from booksort.core.io_utils import atomic_write_json
from booksort.hardware.esp32_protocol import (
    classify_esp_line_event,
    is_critical_serial_cmd,
    parse_esp_status_line,
)


class TestArchitectureP0(unittest.TestCase):
    def test_atomic_write_json_creates_parent_and_cleans_tmp(self):
        with tempfile.TemporaryDirectory() as td:
            target = os.path.join(td, "nested", "dir", "data.json")
            payload = {"title": "Toán 10 - Kết nối tri thức", "ok": True}
            wrote = atomic_write_json(target, payload, ensure_ascii=False, create_parent=True)
            self.assertTrue(wrote)
            self.assertTrue(os.path.isfile(target))
            with open(target, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            self.assertEqual(loaded, payload)
            leftovers = [fn for fn in os.listdir(os.path.dirname(target)) if fn.endswith(".tmp")]
            self.assertEqual(leftovers, [])

    def test_atomic_write_json_skips_missing_parent_when_create_parent_false(self):
        with tempfile.TemporaryDirectory() as td:
            missing_dir = os.path.join(td, "deleted_temp")
            target = os.path.join(missing_dir, "cache.json")
            wrote = atomic_write_json(target, {"a": 1}, create_parent=False)
            self.assertFalse(wrote)
            self.assertFalse(os.path.exists(missing_dir))

    def test_collect_app_config_and_save_config_on_minimal_app(self):
        app = uim.ModernBookSortApp.__new__(uim.ModernBookSortApp)
        app.config = {}
        app.stop_settle_ms = 9999  # kiểm tra clamping [40, 800]
        app.sensor1_delay_ms = 5000  # kiểm tra clamping [0, 2000]

        collected = collect_app_config(app, core, gv, uim.cam_utils, uim.dsync)
        self.assertEqual(collected["roi_mode"], "auto")
        self.assertEqual(collected["active_mode"], "mode1")
        self.assertEqual(collected["stop_settle_ms"], 800)
        self.assertEqual(collected["sensor1_delay_ms"], 2000)

        with tempfile.TemporaryDirectory() as td:
            old_cfg_file = core.CONFIG_FILE
            core.CONFIG_FILE = os.path.join(td, "config.json")
            try:
                app._save_config()
                self.assertTrue(os.path.isfile(core.CONFIG_FILE))
                self.assertEqual(app.config["roi_mode"], "auto")
            finally:
                core.CONFIG_FILE = old_cfg_file

    def test_cloud_circuit_breaker_lifecycle(self):
        now = [100.0]
        cb = CloudCircuitBreaker(failure_threshold=2, cooldown_sec=60.0, clock=lambda: now[0])

        self.assertTrue(cb.allow_request())
        self.assertFalse(cb.record_failure("timeout-1"))
        self.assertEqual(cb.snapshot()["state"], "CLOSED")
        self.assertTrue(cb.record_failure("timeout-2"))
        self.assertEqual(cb.snapshot()["state"], "OPEN")
        self.assertFalse(cb.allow_request())

        now[0] += 30.0
        self.assertFalse(cb.allow_request())
        self.assertAlmostEqual(cb.remaining_cooldown(), 30.0, places=2)

        now[0] += 31.0
        self.assertTrue(cb.allow_request())
        self.assertEqual(cb.snapshot()["state"], "HALF_OPEN")
        # Chỉ 1 probe trong HALF_OPEN
        self.assertFalse(cb.allow_request())

        cb.record_success()
        self.assertEqual(cb.snapshot()["state"], "CLOSED")
        self.assertTrue(cb.allow_request())

    def test_esp32_protocol_parsing_and_critical_cmds(self):
        self.assertTrue(is_critical_serial_cmd("CONV_PAUSE"))
        self.assertTrue(is_critical_serial_cmd("S1_DELAY:250"))
        self.assertFalse(is_critical_serial_cmd("STATUS"))
        self.assertTrue(uim._is_critical_serial_cmd("1R"))

        parsed = parse_esp_status_line("SENSORS:0,1,0|POL:HIGH|CONV:OFF|SPD:68|SWEEP:380")
        self.assertEqual(parsed["sensors"], ["0", "1", "0"])
        self.assertEqual(parsed["pol"], "HIGH")
        self.assertEqual(parsed["conv"], "OFF")
        self.assertEqual(parsed["spd"], 68)
        self.assertEqual(parsed["sweep"], 380)

        self.assertEqual(classify_esp_line_event("S")[0], "trigger")
        self.assertEqual(classify_esp_line_event("SWEEP_1R"), ("sweep", {"bin": "1R"}))
        self.assertEqual(classify_esp_line_event("PASS_S1:2R"), ("pass_s1", {"next": "2R"}))
        self.assertEqual(classify_esp_line_event("DONE_PASS"), ("done", {"bin": "PASS"}))
        self.assertEqual(classify_esp_line_event("REJECT_START")[0], "reject_start")
        self.assertEqual(classify_esp_line_event("WARN:SENSOR_STUCK_2R"), ("warn", {"code": "SENSOR_STUCK_2R"}))
        ev_type, ev_data = classify_esp_line_event("SENSORS:0,0,0|POL:HIGH|CONV:OFF|SPD:68")
        self.assertEqual(ev_type, "status")
        self.assertEqual(ev_data["spd"], 68)

    def test_ocr2_rfid_and_omron_protocol(self):
        import queue
        from booksort.hardware.serial_mixin import SerialHardwareMixin

        for cmd in ("RFID:ON", "RFID:OFF", "RFID_REINIT", "SENSOR_PRESET:OMRON", "SENSOR_PRESET:IR", "DEBOUNCE:15", "RFID_COOLDOWN:1500", "DOOR_OPEN", "DOOR_CLOSE", "DOOR_OPEN:3000"):
            self.assertTrue(is_critical_serial_cmd(cmd), f"Expected critical cmd: {cmd}")

        parsed = parse_esp_status_line("SENSORS:0,1,0|POL:LOW|CONV:OFF|SPD:68|SWEEP:380|FLT:15|RFID:1,1|DOOR:OPEN,0,90")
        self.assertEqual(parsed["flt"], 15)
        self.assertEqual(parsed["rfid"], {"ready": True, "enabled": True})
        self.assertEqual(parsed["door"], {"state": "OPEN", "close": 0, "open": 90})

        self.assertEqual(classify_esp_line_event("DOOR:OPEN"), ("door", {"state": "OPEN"}))
        self.assertEqual(classify_esp_line_event("DOOR:CLOSED"), ("door", {"state": "CLOSED"}))

        self.assertEqual(classify_esp_line_event("RFID:A1B2C3D4"), ("rfid", {"uid": "A1B2C3D4"}))
        ev_type, ev_data = classify_esp_line_event("RFID_STATUS:READY=1|EN=1")
        self.assertEqual(ev_type, "rfid_status")
        self.assertIsInstance(ev_data, dict)

        class _DummySerialApp(SerialHardwareMixin):
            def __init__(self):
                self.ui_q = queue.Queue()
                self.logs = []

            def log_esp(self, msg):
                self.logs.append(msg)

        app = _DummySerialApp()
        app._on_esp_line("RFID:a1b2c3d4")
        self.assertEqual(app._last_rfid_uid, "A1B2C3D4")
        q_items = []
        while not app.ui_q.empty():
            q_items.append(app.ui_q.get_nowait())
        self.assertTrue(any(k == "rfid_scan" and p.get("uid") == "A1B2C3D4" for k, p in q_items))

        app._on_esp_line("SENSORS:0,0,0|POL:LOW|CONV:OFF|SPD:68|FLT:15|RFID:1,1")
        hw_items = [p for k, p in iter(lambda: app.ui_q.get_nowait() if not app.ui_q.empty() else None, None) if k == "hw_status"]
        self.assertTrue(hw_items)
        self.assertEqual(hw_items[-1]["flt"], 15)
        self.assertEqual(hw_items[-1]["rfid"], {"ready": True, "enabled": True})

    def test_rfid_tags_db_and_rest_api(self):
        from booksort.web import server_app as dash

        with tempfile.TemporaryDirectory() as td:
            db_path = os.path.join(td, "test_rfid.db")
            db = ldb.LibraryDB(db_path=db_path, base_dir=td)
            try:
                tag = db.upsert_rfid_tag(
                    uid="a1:b2:c3:d4",
                    tag_type="book",
                    book_title="Vật lí 10",
                    author="Vũ Văn Hùng",
                    dkcb_code="GK00015",
                    shelf_location="Kệ A2 - Tầng 3 - Ô 4",
                )
                self.assertEqual(tag["uid"], "A1B2C3D4")
                self.assertEqual(tag["shelf_location"], "Kệ A2 - Tầng 3 - Ô 4")

                got = db.get_rfid_tag("A1B2C3D4")
                self.assertIsNotNone(got)
                self.assertEqual(got["book_title"], "Vật lí 10")

                db.log_event("INFO", "RFID", "RFID_TAP", "Quét thẻ RFID UID=A1B2C3D4", {"uid": "A1B2C3D4"})
                client = dash.create_app(db).test_client()

                r_latest = client.get("/api/rfid/latest").get_json()
                self.assertTrue(r_latest["ok"])
                self.assertEqual(r_latest["uid"], "A1B2C3D4")
                self.assertEqual(r_latest["tag"]["shelf_location"], "Kệ A2 - Tầng 3 - Ô 4")

                r_post = client.post(
                    "/api/rfid/tags",
                    json={"uid": "11223344", "tag_type": "borrower", "borrower_name": "Nguyễn An", "borrower_class": "10/1"},
                ).get_json()
                self.assertTrue(r_post["ok"])
                self.assertEqual(r_post["tag"]["borrower_name"], "Nguyễn An")

                r_list = client.get("/api/rfid/tags?q=10/1").get_json()
                self.assertEqual(len(r_list["items"]), 1)

                r_del = client.delete("/api/rfid/tags/11223344").get_json()
                self.assertTrue(r_del["deleted"])
            finally:
                db.close()

    def test_library_db_sync_legacy_prunes_events_to_1000(self):
        with tempfile.TemporaryDirectory() as td:
            db_path = os.path.join(td, "test_lib.db")
            db = ldb.LibraryDB(db_path=db_path, base_dir=td)
            try:
                with db.transaction() as conn:
                    conn.executemany(
                        "INSERT INTO system_events(created_at, level, category, code, message, details_json) VALUES (?, ?, ?, ?, ?, '{}')",
                        [("2026-12-08 09:00:00", "INFO", "SYSTEM", "ERR_OLD", f"old-msg-{i}") for i in range(1100)],
                    )

                dbg_path = os.path.join(td, "debug_errors.log")
                with open(dbg_path, "w", encoding="utf-8") as f:
                    for i in range(1250):
                        f.write(f"2026-12-08 10:00:00 | WARNING | [ERR_AI_OCR_LOW_CONF] Dong log {i}\n")

                res = db.sync_legacy_files()
                self.assertGreater(res["events"], 0)
                with db.transaction() as conn:
                    total = conn.execute("SELECT COUNT(*) AS c FROM system_events").fetchone()["c"]
                self.assertLessEqual(total, 1000)
            finally:
                db.close()


if __name__ == "__main__":
    unittest.main()
