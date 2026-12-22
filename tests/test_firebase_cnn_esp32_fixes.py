# -*- coding: utf-8 -*-
"""Kiểm thử hồi quy cho Firebase Admin Export, CoverCNN Split và ESP32 Close-Spacing."""

import json
import os
import re
import sys
import tempfile
import unittest
import warnings

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from booksort.data import firebase_sync as fbsync
from booksort.library import db as ldb
from training_easyocr.archive import train_cover_cnn as tcnn


class TestFirebaseAdminExport(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.td.name, "test_admin_export.db")
        self.db = ldb.LibraryDB(db_path=self.db_path, base_dir=self.td.name)

    def tearDown(self):
        self.db.close()
        self.td.cleanup()

    def test_export_hosting_bundle_include_admin_exports_all_loans_books_scans_and_masks_pii(self):
        # Tạo 205 đầu sách (vượt ngưỡng 200 của 1 trang)
        first_book = None
        for idx in range(205):
            b = self.db.create_book({
                "title": f"Sách Giáo Khoa Kiểm Thử {idx:03d}",
                "subject": "Toán",
                "grade": "10",
                "default_bin": "1R",
                "total_copies": 250 if idx == 0 else 2,
                "available_copies": 250 if idx == 0 else 2,
            })
            if first_book is None:
                first_book = b

        # Tạo 205 phiếu mượn để kiểm chứng không bị cắt ở 200
        for idx in range(205):
            self.db.create_loan({
                "book_id": first_book["id"],
                "borrower_name": f"Nguyễn Văn HọcSinh{idx:03d}",
                "borrower_code": f"HS{idx:03d}",
                "borrower_class": "10A1",
                "borrower_rfid_uid": f"AABB{idx:04X}",
                "notes": f"Ghi chú mật {idx}",
            })

        # Tạo 205 lượt quét để kiểm chứng phân trang scans
        for idx in range(205):
            self.db.record_scan({
                "ocr_text": f"Quét bìa {idx:03d}",
                "bin": "1R",
                "via": "LocalRule",
                "ocr_conf": 0.95,
                "latency_ms": 120,
            })

        out_dir = os.path.join(self.td.name, "hosting_out")
        res = fbsync.export_hosting_bundle(self.db, out_dir=out_dir, include_admin=True)
        self.assertTrue(res["ok"])
        self.assertEqual(res["scans_exported"], 205)

        snap_path = os.path.join(out_dir, "admin_snapshot.json")
        self.assertTrue(os.path.isfile(snap_path))
        with open(snap_path, "r", encoding="utf-8") as fh:
            snap_raw = fh.read()
        snap = json.loads(snap_raw)

        self.assertEqual(len(snap["loans"]), 205)
        self.assertEqual(len(snap["books"]), 205)
        self.assertEqual(len(snap["scans"]), 205)

        # Kiểm tra che PII trong toàn bộ loans
        for loan in snap["loans"]:
            self.assertNotIn("HọcSinh", loan["borrower_name"])
            self.assertTrue(loan["borrower_name"].endswith("***"))
            self.assertEqual(loan["borrower_code"], "***")
            self.assertEqual(loan["borrower_class"], "***")
            self.assertEqual(loan["borrower_rfid_uid"], "***")
            self.assertEqual(loan["notes"], "")

        # Kiểm tra che tên người mượn trong events (LOAN_CREATED)
        loan_events = [ev for ev in snap["events"] if ev.get("code") == "LOAN_CREATED"]
        self.assertGreater(len(loan_events), 0)
        for ev in loan_events:
            self.assertNotIn("HọcSinh", ev["message"])
            self.assertIn("***", ev["message"])

        # Kiểm tra không còn chuỗi PII gốc trong JSON xuất ra
        self.assertNotIn("Nguyễn Văn HọcSinh", snap_raw)
        self.assertNotIn("HS001", snap_raw)
        self.assertNotIn("AABB0001", snap_raw)

        # Kiểm tra admin/index.html đã inline _csrf_fetch.html
        admin_html_path = os.path.join(out_dir, "admin", "index.html")
        self.assertTrue(os.path.isfile(admin_html_path))
        with open(admin_html_path, "r", encoding="utf-8") as fh:
            admin_html = fh.read()
        self.assertNotIn("{% include", admin_html)
        self.assertIn("/admin_snapshot.json", admin_html)


class TestCoverCnnSplit(unittest.TestCase):
    def test_split_train_val_items_no_group_or_path_leakage_and_reproducible(self):
        items = [
            # Nhóm trùng đầu sách (chụp lại cùng bìa) trong lớp (0, 0)
            {"title": "Toán 10 - Tập một", "path": "covers/toan10_t1_a.png", "grade_idx": 0, "group_idx": 0},
            {"title": "Toán 10   Tập một", "path": "covers/toan10_t1_b.png", "grade_idx": 0, "group_idx": 0},
            {"title": "Vật lí 10", "path": "covers/vatli10.png", "grade_idx": 0, "group_idx": 0},
            {"title": "Hóa học 10", "path": "covers/hoahoc10.png", "grade_idx": 0, "group_idx": 0},
            {"title": "Sinh học 10", "path": "covers/sinhhoc10.png", "grade_idx": 0, "group_idx": 0},
            # Lớp (1, 1) có 3 nhóm (có nhóm 2 ảnh)
            {"title": "Ngữ văn 11 - Tập một", "path": "covers/van11_a.png", "grade_idx": 1, "group_idx": 1},
            {"title": "Ngữ văn 11 - Tập một", "path": "covers/van11_b.png", "grade_idx": 1, "group_idx": 1},
            {"title": "Lịch sử 11", "path": "covers/su11.png", "grade_idx": 1, "group_idx": 1},
            {"title": "Địa lí 11", "path": "covers/dia11.png", "grade_idx": 1, "group_idx": 1},
            # Lớp (2, 1) chỉ có 1 nhóm duy nhất -> phải giữ ở train và cảnh báo
            {"title": "Giáo dục công dân 12", "path": "covers/gdcd12.png", "grade_idx": 2, "group_idx": 1},
        ]

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            tr1, va1 = tcnn.split_train_val_items(items, val_ratio=0.2, seed=42)
            tr2, va2 = tcnn.split_train_val_items(items, val_ratio=0.2, seed=42)

        self.assertEqual(tr1, tr2)
        self.assertEqual(va1, va2)
        self.assertTrue(any("chỉ có 1 nhóm" in str(w.message) for w in caught))

        tr_paths = {it["path"] for it in tr1}
        va_paths = {it["path"] for it in va1}
        self.assertTrue(tr_paths.isdisjoint(va_paths))
        self.assertEqual(len(tr1) + len(va1), len(items))

        tr_groups = {tcnn._normalize_cover_group_key(it) for it in tr1}
        va_groups = {tcnn._normalize_cover_group_key(it) for it in va1}
        self.assertTrue(tr_groups.isdisjoint(va_groups))

        # Lớp (2, 1) chỉ có 1 nhóm -> nằm ở train
        self.assertIn("covers/gdcd12.png", tr_paths)
        self.assertNotIn("covers/gdcd12.png", va_paths)

        # Lớp có >=2 nhóm phải hiện diện ở cả train và val
        for label in ((0, 0), (1, 1)):
            self.assertTrue(any((it["grade_idx"], it["group_idx"]) == label for it in tr1))
            self.assertTrue(any((it["grade_idx"], it["group_idx"]) == label for it in va1))

    def test_split_on_real_manifest_disjoint(self):
        manifest_path = os.path.join(ROOT, "seed_covers", "manifest.json")
        with open(manifest_path, "r", encoding="utf-8") as fh:
            items = json.load(fh)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tr, va = tcnn.split_train_val_items(items, val_ratio=0.2, seed=42)
        self.assertGreater(len(tr), 0)
        self.assertGreater(len(va), 0)
        tr_paths = {os.path.normcase(os.path.normpath(x["path"])) for x in tr}
        va_paths = {os.path.normcase(os.path.normpath(x["path"])) for x in va}
        self.assertTrue(tr_paths.isdisjoint(va_paths))
        tr_groups = {tcnn._normalize_cover_group_key(x) for x in tr}
        va_groups = {tcnn._normalize_cover_group_key(x) for x in va}
        self.assertTrue(tr_groups.isdisjoint(va_groups))


U32_MASK = 0xFFFFFFFF


def _u32(val: int) -> int:
    return val & U32_MASK


def _u32_sub(a: int, b: int) -> int:
    return (a - b) & U32_MASK


class _SimStationQueue:
    def __init__(self, max_queue: int = 12):
        self.max_queue = max_queue
        self.items = []  # list of (target, age_ms)

    @property
    def count(self) -> int:
        return len(self.items)

    @property
    def head_target(self):
        return self.items[0][0] if self.items else None

    def push(self, target: str) -> bool:
        if len(self.items) >= self.max_queue:
            return False
        self.items.append([target, 0])
        return True

    def pop(self):
        if not self.items:
            return None
        return self.items.pop(0)[0]

    def tick(self, dt_ms: int, running: bool):
        if not running or not self.items:
            return
        for item in self.items:
            item[1] = _u32(item[1] + dt_ms)

    def peek_age(self) -> int:
        return self.items[0][1] if self.items else 0


class _Esp32FirmwareSim:
    """Mô phỏng hành vi state machine 32-bit unsigned khớp logic esp32_firmware.ino."""

    def __init__(self, constants: dict):
        self.MAX_QUEUE = constants["MAX_QUEUE"]
        self.TR1_REARM_CLEAR_MS = constants["TR1_REARM_CLEAR_MS"]
        self.TR1_MIN_GAP_MS = constants["TR1_MIN_GAP_MS"]
        self.SWEEP_REARM_COOL_MS = constants["SWEEP_REARM_COOL_MS"]
        self.PASS_REARM_COOL_MS = constants["PASS_REARM_COOL_MS"]
        self.S_REARM_MIN_EDGE_MS = constants["S_REARM_MIN_EDGE_MS"]
        self.S_LATCH_TIMEOUT_MS = constants["S_LATCH_TIMEOUT_MS"]

        self.sensorFilterMs = 25
        self.sweepHoldMs = 380
        self.s1DelayMs = 0
        self.s2DelayMs = 0
        self.fifoTimeout1Ms = 30000
        self.fifoTimeout2Ms = 35000
        self.conveyorSpeed = 68

        self.station1Queue = _SimStationQueue(self.MAX_QUEUE)
        self.station2Queue = _SimStationQueue(self.MAX_QUEUE)

        self.s1Sweeping = False
        self.s1SweepStart = 0
        self.s1LastDoneMs = 0
        self.s1LastPassMs = 0
        self.s1DelayPending = False
        self.s1DelayStart = 0

        self.s2Sweeping = False
        self.s2SweepStart = 0
        self.s2LastDoneMs = 0
        self.s2LastPassMs = 0
        self.s2DelayPending = False
        self.s2DelayStart = 0

        self.s1LatchedQueueMs = []
        self.s1LastTriggerEdgeMs = 0
        self.s2LatchedQueueMs = []
        self.s2LastTriggerEdgeMs = 0

        self.lastTr1TriggerTime = 0
        self.hasTr1TriggerTime = False
        self.tr1ArmedForNext = True
        self.tr1ClearSinceMs = 0

        self.s1UnmatchedPasses = 0
        self.s1EarlyPassMs = 0
        self.s2EarlyPassMs = 0
        self.hasS2EarlyPass = False
        self.aiPendingCount = 0

        self.conveyorRunning = True
        self.conveyorForward = True
        self.conveyorPaused = False
        self.conveyorPausedAt = 0
        self.rejectLocked = False
        self.rejectWaitTr1Clear = False

        self.events = []

    def getEffectiveTr1RearmClearMs(self) -> int:
        return max(self.TR1_REARM_CLEAR_MS, self.sensorFilterMs * 2)

    def getEffectiveTr1MinGapMs(self) -> int:
        return max(self.TR1_MIN_GAP_MS, self.sensorFilterMs * 3 + 80)

    def getEffectiveEdgeMinGuardMs(self) -> int:
        return max(self.S_REARM_MIN_EDGE_MS, self.sensorFilterMs + 55)

    def getS2LatchCap(self) -> int:
        if self.station2Queue.count > 0:
            return min(self.station2Queue.count, self.MAX_QUEUE)
        if self.station1Queue.count > 0 and self.station1Queue.head_target == "2R":
            return 1
        return 0

    @staticmethod
    def pushEdgeLatch(queue_ms: list, max_cap: int, now: int):
        if max_cap <= 0 or len(queue_ms) >= max_cap:
            return
        queue_ms.append(_u32(now))

    @staticmethod
    def popEdgeLatch(queue_ms: list):
        if queue_ms:
            queue_ms.pop(0)

    @staticmethod
    def clampEdgeLatches(queue_ms: list, max_cap: int):
        while len(queue_ms) > max(0, max_cap):
            queue_ms.pop(0)

    def expireEdgeLatches(self, queue_ms: list, now: int):
        while queue_ms and _u32_sub(now, queue_ms[0]) >= self.S_LATCH_TIMEOUT_MS:
            queue_ms.pop(0)

    def pause(self, now: int):
        if not self.conveyorPaused:
            self.conveyorPaused = True
            self.conveyorPausedAt = _u32(now)
            self.conveyorRunning = False

    def resume(self, now: int):
        now = _u32(now)
        if self.conveyorPaused:
            paused_for = _u32_sub(now, self.conveyorPausedAt)
            if self.s1DelayPending:
                self.s1DelayStart = _u32(self.s1DelayStart + paused_for)
            if self.s2DelayPending:
                self.s2DelayStart = _u32(self.s2DelayStart + paused_for)
            if self.s1Sweeping:
                self.s1SweepStart = _u32(self.s1SweepStart + paused_for)
            if self.s2Sweeping:
                self.s2SweepStart = _u32(self.s2SweepStart + paused_for)
            if self.s1LastTriggerEdgeMs > 0:
                age = _u32_sub(self.conveyorPausedAt, self.s1LastTriggerEdgeMs)
                self.s1LastTriggerEdgeMs = _u32_sub(now, age) if age < 60000 else 0
            if self.s2LastTriggerEdgeMs > 0:
                age = _u32_sub(self.conveyorPausedAt, self.s2LastTriggerEdgeMs)
                self.s2LastTriggerEdgeMs = _u32_sub(now, age) if age < 60000 else 0
            for i in range(len(self.s1LatchedQueueMs)):
                self.s1LatchedQueueMs[i] = _u32(self.s1LatchedQueueMs[i] + paused_for)
            for i in range(len(self.s2LatchedQueueMs)):
                self.s2LatchedQueueMs[i] = _u32(self.s2LatchedQueueMs[i] + paused_for)
            self.conveyorPaused = False
            self.conveyorPausedAt = 0
        self.conveyorRunning = True

    def clear_queues(self):
        self.station1Queue.items.clear()
        self.station2Queue.items.clear()
        self.s1LatchedQueueMs.clear()
        self.s2LatchedQueueMs.clear()
        self.s1LastTriggerEdgeMs = 0
        self.s2LastTriggerEdgeMs = 0
        self.s1DelayPending = False
        self.s2DelayPending = False
        self.s1LastPassMs = 0
        self.s2LastPassMs = 0

    def compute_rescue_window_ms(self):
        spd = self.conveyorSpeed if self.conveyorSpeed > 30 else 130
        expected = max(1500, min(9000, (3000 * 130) // spd))
        min_ms = max(1200, (expected * 65) // 100)
        max_ms = min(self.fifoTimeout1Ms, (expected * 145) // 100 + 800)
        if max_ms < min_ms + 500:
            max_ms = min_ms + 500
        return min_ms, max_ms

    def reject_reverse_check(self, now: int):
        now = _u32(now)
        has_queued = (
            self.station1Queue.count > 0
            or self.station2Queue.count > 0
            or self.s1DelayPending
            or self.s2DelayPending
            or self.s1Sweeping
            or self.s2Sweeping
        )
        too_far_near_end = (
            self.hasS2EarlyPass
            and self.hasTr1TriggerTime
            and (_u32_sub(self.s2EarlyPassMs, self.lastTr1TriggerTime) <= _u32_sub(now, self.lastTr1TriggerTime))
            and (_u32_sub(now, self.s2EarlyPassMs) <= 4500)
        )
        tr1_elapsed = _u32_sub(now, self.lastTr1TriggerTime) if self.hasTr1TriggerTime else 0
        fwd_ms = tr1_elapsed if (self.hasTr1TriggerTime and tr1_elapsed <= 10000) else 1500
        return {"has_queued": has_queued, "too_far_near_end": too_far_near_end, "fwd_ms": fwd_ms}

    def step(self, now: int, dt_ms: int, tr1_state: bool = False, tr1_rising: bool = False,
             s1_rising: bool = False, s2_rising: bool = False):
        now = _u32(now)
        forward_running = self.conveyorRunning and self.conveyorForward and not self.rejectLocked
        self.station1Queue.tick(dt_ms, forward_running)
        self.station2Queue.tick(dt_ms, forward_running)

        eff_tr1_clear = self.getEffectiveTr1RearmClearMs()
        eff_tr1_gap = self.getEffectiveTr1MinGapMs()
        eff_edge_guard = self.getEffectiveEdgeMinGuardMs()

        # Station TR1
        if not tr1_state:
            if not self.tr1ArmedForNext:
                if self.tr1ClearSinceMs == 0:
                    self.tr1ClearSinceMs = now
                elif _u32_sub(now, self.tr1ClearSinceMs) >= eff_tr1_clear:
                    self.tr1ArmedForNext = True
                    self.tr1ClearSinceMs = 0
        else:
            self.tr1ClearSinceMs = 0

        if tr1_rising and self.tr1ArmedForNext and not self.rejectLocked and not self.rejectWaitTr1Clear and forward_running:
            if not self.hasTr1TriggerTime or _u32_sub(now, self.lastTr1TriggerTime) >= eff_tr1_gap:
                self.lastTr1TriggerTime = now
                self.hasTr1TriggerTime = True
                self.tr1ArmedForNext = False
                self.tr1ClearSinceMs = 0
                self.aiPendingCount = min(8, self.aiPendingCount + 1)
                self.events.append(("S", now))

        # Station 1 (CB17)
        if not self.conveyorPaused:
            self.expireEdgeLatches(self.s1LatchedQueueMs, now)

        s1_armed = (
            (not self.rejectLocked)
            and (self.s1LastDoneMs == 0 or _u32_sub(now, self.s1LastDoneMs) >= self.SWEEP_REARM_COOL_MS)
            and (self.s1LastPassMs == 0 or _u32_sub(now, self.s1LastPassMs) >= self.PASS_REARM_COOL_MS)
        )
        if (s1_rising and not self.rejectLocked and not self.rejectWaitTr1Clear
                and (forward_running or self.conveyorPaused) and self.station1Queue.count > 0
                and (self.conveyorPaused or self.s1Sweeping or self.s1DelayPending or not s1_armed)):
            if ((self.s1LastDoneMs == 0 or _u32_sub(now, self.s1LastDoneMs) >= eff_edge_guard)
                    and (self.s1LastPassMs == 0 or _u32_sub(now, self.s1LastPassMs) >= eff_edge_guard)
                    and (self.s1LastTriggerEdgeMs == 0 or _u32_sub(now, self.s1LastTriggerEdgeMs) >= eff_edge_guard)
                    and len(self.s1LatchedQueueMs) < self.station1Queue.count):
                self.pushEdgeLatch(self.s1LatchedQueueMs, self.station1Queue.count, now)
                self.s1LastTriggerEdgeMs = now

        if self.s1DelayPending and not self.conveyorPaused:
            if _u32_sub(now, self.s1DelayStart) >= self.s1DelayMs:
                self.s1DelayPending = False
                self.s1Sweeping = True
                self.s1SweepStart = now
                self.events.append(("SWEEP_1R", now))
        elif self.s1Sweeping and not self.conveyorPaused:
            if _u32_sub(now, self.s1SweepStart) >= self.sweepHoldMs:
                self.s1Sweeping = False
                self.s1LastDoneMs = now
                self.events.append(("DONE_1R", now))
        elif forward_running and self.station1Queue.count > 0:
            if s1_armed and (s1_rising or len(self.s1LatchedQueueMs) > 0):
                had_latch = len(self.s1LatchedQueueMs) > 0
                if had_latch:
                    self.popEdgeLatch(self.s1LatchedQueueMs)
                t = self.station1Queue.pop()
                if (had_latch and s1_rising and len(self.s1LatchedQueueMs) < self.station1Queue.count
                        and (self.s1LastDoneMs == 0 or _u32_sub(now, self.s1LastDoneMs) >= eff_edge_guard)
                        and (self.s1LastPassMs == 0 or _u32_sub(now, self.s1LastPassMs) >= eff_edge_guard)
                        and (self.s1LastTriggerEdgeMs == 0 or _u32_sub(now, self.s1LastTriggerEdgeMs) >= eff_edge_guard)):
                    self.pushEdgeLatch(self.s1LatchedQueueMs, self.station1Queue.count, now)
                    self.s1LastTriggerEdgeMs = now
                elif not had_latch and s1_rising:
                    self.s1LastTriggerEdgeMs = now

                if t == "1R":
                    if self.s1DelayMs > 0:
                        self.s1DelayPending = True
                        self.s1DelayStart = now
                    else:
                        self.s1Sweeping = True
                        self.s1SweepStart = now
                        self.events.append(("SWEEP_1R", now))
                else:
                    self.s1LastPassMs = now
                    self.station2Queue.push(t)
                    self.events.append((f"PASS_S1:{t}", now))
            elif self.station1Queue.peek_age() > self.fifoTimeout1Ms:
                t = self.station1Queue.pop()
                self.clampEdgeLatches(self.s1LatchedQueueMs, self.station1Queue.count)
                self.clampEdgeLatches(self.s2LatchedQueueMs, self.getS2LatchCap())
                self.events.append((f"WARN:FIFO_TIMEOUT_{t}", now))
        elif forward_running and (s1_rising or len(self.s1LatchedQueueMs) > 0) and s1_armed:
            if self.s1LatchedQueueMs:
                self.popEdgeLatch(self.s1LatchedQueueMs)
            if s1_rising:
                self.s1LastTriggerEdgeMs = now
            self.s1LastPassMs = now
            if self.aiPendingCount > 0:
                self.s1UnmatchedPasses = min(4, self.s1UnmatchedPasses + 1)
                self.s1EarlyPassMs = now
                self.events.append(("WARN:S1_EARLY_PASS", now))
            else:
                self.events.append(("INFO:S1_STRAY_PASS", now))

        # Station 2 (CB15)
        if not self.conveyorPaused:
            self.expireEdgeLatches(self.s2LatchedQueueMs, now)

        s2_armed = (
            (not self.rejectLocked)
            and (self.s2LastDoneMs == 0 or _u32_sub(now, self.s2LastDoneMs) >= self.SWEEP_REARM_COOL_MS)
            and (self.s2LastPassMs == 0 or _u32_sub(now, self.s2LastPassMs) >= self.PASS_REARM_COOL_MS)
        )
        s2_latch_cap = self.getS2LatchCap()
        if (s2_rising and not self.rejectLocked and not self.rejectWaitTr1Clear
                and (forward_running or self.conveyorPaused) and s2_latch_cap > 0
                and (self.conveyorPaused or self.s2Sweeping or self.s2DelayPending or not s2_armed)):
            if ((self.s2LastDoneMs == 0 or _u32_sub(now, self.s2LastDoneMs) >= eff_edge_guard)
                    and (self.s2LastPassMs == 0 or _u32_sub(now, self.s2LastPassMs) >= eff_edge_guard)
                    and (self.s2LastTriggerEdgeMs == 0 or _u32_sub(now, self.s2LastTriggerEdgeMs) >= eff_edge_guard)
                    and len(self.s2LatchedQueueMs) < s2_latch_cap):
                self.pushEdgeLatch(self.s2LatchedQueueMs, s2_latch_cap, now)
                self.s2LastTriggerEdgeMs = now

        if self.s2DelayPending and not self.conveyorPaused:
            if _u32_sub(now, self.s2DelayStart) >= self.s2DelayMs:
                self.s2DelayPending = False
                self.s2Sweeping = True
                self.s2SweepStart = now
                self.events.append(("SWEEP_2R", now))
        elif self.s2Sweeping and not self.conveyorPaused:
            if _u32_sub(now, self.s2SweepStart) >= self.sweepHoldMs:
                self.s2Sweeping = False
                self.s2LastDoneMs = now
                self.events.append(("DONE_2R", now))
        elif forward_running and self.station2Queue.count > 0:
            if s2_armed and (s2_rising or len(self.s2LatchedQueueMs) > 0):
                had_latch = len(self.s2LatchedQueueMs) > 0
                if had_latch:
                    self.popEdgeLatch(self.s2LatchedQueueMs)
                t = self.station2Queue.pop()
                next_cap = self.getS2LatchCap()
                if (had_latch and s2_rising and len(self.s2LatchedQueueMs) < next_cap
                        and (self.s2LastDoneMs == 0 or _u32_sub(now, self.s2LastDoneMs) >= eff_edge_guard)
                        and (self.s2LastPassMs == 0 or _u32_sub(now, self.s2LastPassMs) >= eff_edge_guard)
                        and (self.s2LastTriggerEdgeMs == 0 or _u32_sub(now, self.s2LastTriggerEdgeMs) >= eff_edge_guard)):
                    self.pushEdgeLatch(self.s2LatchedQueueMs, next_cap, now)
                    self.s2LastTriggerEdgeMs = now
                elif not had_latch and s2_rising:
                    self.s2LastTriggerEdgeMs = now

                if t == "2R":
                    if self.s2DelayMs > 0:
                        self.s2DelayPending = True
                        self.s2DelayStart = now
                    else:
                        self.s2Sweeping = True
                        self.s2SweepStart = now
                        self.events.append(("SWEEP_2R", now))
                else:
                    self.s2LastPassMs = now
                    self.events.append(("DONE_PASS", now))
            elif self.station2Queue.peek_age() > self.fifoTimeout2Ms:
                t = self.station2Queue.pop()
                self.clampEdgeLatches(self.s2LatchedQueueMs, self.getS2LatchCap())
                self.events.append((f"WARN:FIFO_TIMEOUT_{t}", now))
        elif (forward_running and not self.conveyorPaused and self.station2Queue.count == 0
              and self.station1Queue.count > 0 and s2_armed and (s2_rising or len(self.s2LatchedQueueMs) > 0)):
            age_s1 = self.station1Queue.peek_age()
            rescue_min, rescue_max = self.compute_rescue_window_ms()
            if self.station1Queue.head_target == "2R" and rescue_min <= age_s1 <= rescue_max:
                had_latch = len(self.s2LatchedQueueMs) > 0
                if had_latch:
                    self.popEdgeLatch(self.s2LatchedQueueMs)
                self.station1Queue.pop()
                next_cap = self.getS2LatchCap()
                if (had_latch and s2_rising and len(self.s2LatchedQueueMs) < next_cap
                        and (self.s2LastDoneMs == 0 or _u32_sub(now, self.s2LastDoneMs) >= eff_edge_guard)
                        and (self.s2LastPassMs == 0 or _u32_sub(now, self.s2LastPassMs) >= eff_edge_guard)
                        and (self.s2LastTriggerEdgeMs == 0 or _u32_sub(now, self.s2LastTriggerEdgeMs) >= eff_edge_guard)):
                    self.pushEdgeLatch(self.s2LatchedQueueMs, next_cap, now)
                    self.s2LastTriggerEdgeMs = now
                elif not had_latch and s2_rising:
                    self.s2LastTriggerEdgeMs = now
                self.events.append(("RESCUE_S2_FROM_S1", now))
                if self.s2DelayMs > 0:
                    self.s2DelayPending = True
                    self.s2DelayStart = now
                else:
                    self.s2Sweeping = True
                    self.s2SweepStart = now
                    self.events.append(("SWEEP_2R", now))
            elif self.s2LatchedQueueMs:
                self.clampEdgeLatches(self.s2LatchedQueueMs, 0)
        elif forward_running and self.station1Queue.count == 0 and self.station2Queue.count == 0 and s2_rising and s2_armed:
            self.s2EarlyPassMs = now
            self.hasS2EarlyPass = True
            self.s2LastTriggerEdgeMs = now


def _load_ino_constants(src: str) -> dict:
    def _extract_int(name: str) -> int:
        m = re.search(rf"{name}\s*=\s*(\d+)", src)
        if not m:
            raise AssertionError(f"Không tìm thấy hằng số {name} trong esp32_firmware.ino")
        return int(m.group(1))

    return {
        "MAX_QUEUE": _extract_int("MAX_QUEUE"),
        "TR1_REARM_CLEAR_MS": _extract_int("TR1_REARM_CLEAR_MS"),
        "TR1_MIN_GAP_MS": _extract_int("TR1_MIN_GAP_MS"),
        "SWEEP_REARM_COOL_MS": _extract_int("SWEEP_REARM_COOL_MS"),
        "PASS_REARM_COOL_MS": _extract_int("PASS_REARM_COOL_MS"),
        "S_REARM_MIN_EDGE_MS": _extract_int("S_REARM_MIN_EDGE_MS"),
        "S_LATCH_TIMEOUT_MS": _extract_int("S_LATCH_TIMEOUT_MS"),
    }


class TestEsp32CloseSpacingFirmware(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        ino_path = os.path.join(ROOT, "esp32_firmware", "esp32_firmware.ino")
        with open(ino_path, "rb") as fh:
            cls.ino_raw = fh.read()
        cls.ino_src = cls.ino_raw.decode("utf-8")
        cls.constants = _load_ino_constants(cls.ino_src)

    def test_ino_real_invariants_no_bom_and_no_dead_vars(self):
        self.assertFalse(self.ino_raw.startswith(b"\xef\xbb\xbf"), "esp32_firmware.ino không được chứa UTF-8 BOM")
        self.assertNotIn("\ufeff", self.ino_src)

        # Không còn biến chết cũ
        for dead in ("s1LatchedAtMs", "s2LatchedAtMs", "s1EdgeLatched", "s2EdgeLatched"):
            self.assertNotIn(dead, self.ino_src)

        # Không còn phép so sánh millis() wraparound-unsafe
        self.assertNotIn("now >= lastTr1TriggerTime", self.ino_src)
        self.assertNotIn("s2EarlyPassMs >= lastTr1TriggerTime", self.ino_src)

        # Các primitive gia cố bắt buộc phải hiện diện
        for tok in (
            "s1LastTriggerEdgeMs",
            "s2LastTriggerEdgeMs",
            "clampEdgeLatches",
            "getS2LatchCap",
            "hasTr1TriggerTime",
            "getEffectiveTr1RearmClearMs",
            "getEffectiveTr1MinGapMs",
            "getEffectiveEdgeMinGuardMs",
        ):
            self.assertIn(tok, self.ino_src)

    def test_two_close_spaced_books_at_cb17_both_served(self):
        sim = _Esp32FirmwareSim(self.constants)
        sim.station1Queue.push("1R")
        sim.station1Queue.push("1R")

        # Cuốn #1 chạm CB17 tại t=1000ms -> gạt ngay
        sim.step(1000, 10, s1_rising=True)
        self.assertTrue(sim.s1Sweeping)

        # Cuốn #2 đi sát, chạm CB17 sau 95ms (>= 80ms) khi đang sweeping -> phải được chốt latch
        sim.step(1095, 95, s1_rising=True)
        self.assertEqual(len(sim.s1LatchedQueueMs), 1)

        # Kết thúc gạt cuốn #1 tại t=1380ms -> s1LastDoneMs=1380
        sim.step(1380, 285)
        self.assertFalse(sim.s1Sweeping)

        # Hết khóa mù 300ms tại t=1680ms -> latch tự kích gạt cuốn #2
        sim.step(1680, 300)
        self.assertEqual(len(sim.s1LatchedQueueMs), 0)
        self.assertEqual(sim.station1Queue.count, 0)
        sweeps = [ev for ev in sim.events if ev[0] == "SWEEP_1R"]
        self.assertEqual(len(sweeps), 2)

    def test_glossy_bounce_35ms_during_delay_pending_and_sweeping_ignored(self):
        # Trường hợp A: bounce trong lúc s1DelayPending = true
        sim_a = _Esp32FirmwareSim(self.constants)
        sim_a.s1DelayMs = 150
        sim_a.station1Queue.push("1R")
        sim_a.station1Queue.push("1R")

        sim_a.step(1000, 10, s1_rising=True)
        self.assertTrue(sim_a.s1DelayPending)
        self.assertEqual(sim_a.s1LastTriggerEdgeMs, 1000)

        # Nhiễu bìa bóng cuốn #1 sau 35ms -> TUYỆT ĐỐI KHÔNG được chốt thành sách #2
        sim_a.step(1035, 35, s1_rising=True)
        self.assertEqual(len(sim_a.s1LatchedQueueMs), 0)

        # Cuốn #2 thật chạm sau 200ms -> phải chốt thành công
        sim_a.step(1200, 165, s1_rising=True)
        self.assertEqual(len(sim_a.s1LatchedQueueMs), 1)

        # Trường hợp B: bounce trong lúc s1Sweeping = true (s1DelayMs = 0)
        sim_b = _Esp32FirmwareSim(self.constants)
        sim_b.station1Queue.push("1R")
        sim_b.station1Queue.push("1R")
        sim_b.step(1000, 10, s1_rising=True)
        self.assertTrue(sim_b.s1Sweeping)
        sim_b.step(1035, 35, s1_rising=True)
        self.assertEqual(len(sim_b.s1LatchedQueueMs), 0)

        # Trường hợp C: pause giữa chừng rồi resume -> bounce sau 35ms active vẫn bị chặn
        sim_c = _Esp32FirmwareSim(self.constants)
        sim_c.s1DelayMs = 150
        sim_c.station1Queue.push("1R")
        sim_c.station1Queue.push("1R")
        sim_c.step(1000, 10, s1_rising=True)
        sim_c.pause(1015)
        sim_c.resume(3015)
        sim_c.step(3035, 20, s1_rising=True)  # Chỉ 35ms active từ s1LastTriggerEdgeMs
        self.assertEqual(len(sim_c.s1LatchedQueueMs), 0)

    def test_fifo_timeout_clamps_latches_and_prevents_stray_pass(self):
        sim = _Esp32FirmwareSim(self.constants)
        sim.fifoTimeout1Ms = 5000
        sim.station1Queue.push("1R")

        # Giả lập đang khóa mù PASS vừa xong tại t=1000ms nên s1Armed=False
        sim.s1LastPassMs = 1000
        # Một cạnh đến ở t=1100ms (100ms >= 80ms) bị chốt thành 1 latch
        sim.step(1100, 100, s1_rising=True)
        self.assertEqual(len(sim.s1LatchedQueueMs), 1)

        # Giữ s1Armed=False bằng cách mô phỏng vừa xong PASS ở 4700ms khi item đã quá hạn 5000ms
        sim.s1LastPassMs = 4700
        sim.step(5100, 5010)
        self.assertEqual(sim.station1Queue.count, 0)
        # Sau FIFO_TIMEOUT pop, clampEdgeLatches phải ép s1LatchedCount về 0
        self.assertEqual(len(sim.s1LatchedQueueMs), 0)
        self.assertTrue(any(ev[0] == "WARN:FIFO_TIMEOUT_1R" for ev in sim.events))

        # Khi s1Armed mở lại ở t=5500ms, tuyệt đối không bắn INFO:S1_STRAY_PASS oan
        sim.step(5500, 400)
        self.assertFalse(any(ev[0] == "INFO:S1_STRAY_PASS" for ev in sim.events))

    def test_rescue_s2_from_s1_drops_too_early_latch(self):
        sim = _Esp32FirmwareSim(self.constants)
        sim.station1Queue.push("2R")
        # S2 vừa xong gạt trước đó tại t=1000 -> đang khóa mù 300ms
        sim.s2LastDoneMs = 1000
        # Cuốn 2R mới vào S1Q (age=100ms < rescueMinMs=1200ms) mà có cạnh nhiễu sớm ở CB15 tại t=1100ms
        sim.step(1100, 100, s2_rising=True)
        self.assertEqual(sim.getS2LatchCap(), 1)
        self.assertEqual(len(sim.s2LatchedQueueMs), 1)

        # Tại t=1400ms, s2Armed=True nhưng ageS1=400ms < rescueMinMs -> phải xả latch sớm, không treo kích muộn
        sim.step(1400, 300)
        self.assertEqual(len(sim.s2LatchedQueueMs), 0)

        # Khi ageS1 đạt 4000ms (trong cửa sổ cứu hộ), không tự kích cứu hộ giả khi không có s2Rising mới
        sim.step(5000, 3600)
        self.assertFalse(any(ev[0] == "RESCUE_S2_FROM_S1" for ev in sim.events))

        # Khi s2Rising thật đến ở t=5100ms (ageS1=4100ms trong cửa sổ cứu hộ), cứu hộ thành công và đặt s2LastTriggerEdgeMs
        sim.step(5100, 100, s2_rising=True)
        self.assertTrue(any(ev[0] == "RESCUE_S2_FROM_S1" for ev in sim.events))
        self.assertEqual(sim.s2LastTriggerEdgeMs, 5100)

    def test_millis_wraparound_49_7_days_and_debounce_scaling(self):
        sim = _Esp32FirmwareSim(self.constants)

        # Vượt mốc tràn 0xFFFFFFFF -> 0x00000030
        sim.step(0xFFFFFFF0, 10, tr1_state=True, tr1_rising=True)
        self.assertTrue(sim.hasTr1TriggerTime)
        self.assertEqual(sim.lastTr1TriggerTime, 0xFFFFFFF0)

        # Tại 0x00000020: vật đi qua CB15 (s2EarlyPassMs nằm SAU lastTr1TriggerTime qua mốc tràn)
        sim.step(0x00000020, 48, tr1_state=False, s2_rising=True)
        self.assertTrue(sim.hasS2EarlyPass)
        rej = sim.reject_reverse_check(0x00000030)
        self.assertTrue(rej["too_far_near_end"])
        self.assertEqual(rej["fwd_ms"], 64)

        # Nếu s2EarlyPassMs xảy ra TRƯỚC lastTr1TriggerTime qua mốc tràn -> không đánh dấu quá cuối
        sim.s2EarlyPassMs = 0xFFFFFFE0
        rej_before = sim.reject_reverse_check(0x00000030)
        self.assertFalse(rej_before["too_far_near_end"])

        # Kiểm tra expireEdgeLatches qua mốc tràn
        sim.station1Queue.push("1R")
        sim.s1LastDoneMs = 0xFFFFFFF0
        sim.step(0x00000050, 32, s1_rising=True)
        self.assertEqual(len(sim.s1LatchedQueueMs), 1)
        sim.step(0x00000690, 1600)  # +1600ms >= S_LATCH_TIMEOUT_MS
        self.assertEqual(len(sim.s1LatchedQueueMs), 0)

        # Kiểm tra nới biên chống dội theo DEBOUNCE=200ms
        sim.sensorFilterMs = 200
        self.assertEqual(sim.getEffectiveTr1RearmClearMs(), 400)
        self.assertEqual(sim.getEffectiveTr1MinGapMs(), 680)
        self.assertEqual(sim.getEffectiveEdgeMinGuardMs(), 255)

        sim_deb = _Esp32FirmwareSim(self.constants)
        sim_deb.sensorFilterMs = 200
        sim_deb.station1Queue.push("1R")
        sim_deb.station1Queue.push("1R")
        sim_deb.step(1000, 10, s1_rising=True)
        # 150ms < 255ms -> bị chặn khi DEBOUNCE=200ms
        sim_deb.step(1150, 150, s1_rising=True)
        self.assertEqual(len(sim_deb.s1LatchedQueueMs), 0)
        # 260ms >= 255ms -> được chốt
        sim_deb.step(1260, 110, s1_rising=True)
        self.assertEqual(len(sim_deb.s1LatchedQueueMs), 1)


if __name__ == "__main__":
    unittest.main()
