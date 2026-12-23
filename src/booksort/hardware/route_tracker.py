# -*- coding: utf-8 -*-
"""Theo dõi trạng thái chờ xác nhận từ ESP32 cho Mode 4 (tồn kho) và Mode 6 (chỉ tiêu lớp)."""

import logging
import sqlite3
import threading
import time
import uuid

from booksort.library import db as ldb

_LOG = logging.getLogger(__name__)
_TRACKER_INIT_LOCK = threading.Lock()

DEFAULT_FIFO_TIMEOUT1_MS = 30000
DEFAULT_FIFO_TIMEOUT2_MS = 35000
DEFAULT_ROUTE_TTL_MARGIN_S = 15.0


def compute_ttl_s(
    fifo_to1_ms: float = DEFAULT_FIFO_TIMEOUT1_MS,
    fifo_to2_ms: float = DEFAULT_FIFO_TIMEOUT2_MS,
    margin_s: float = DEFAULT_ROUTE_TTL_MARGIN_S,
) -> float:
    """Tính TTL chờ pending động theo tổng thời gian FIFO Trạm 1 + Trạm 2 và khoảng dự phòng."""
    t1 = DEFAULT_FIFO_TIMEOUT1_MS if fifo_to1_ms is None else max(0.0, float(fifo_to1_ms))
    t2 = DEFAULT_FIFO_TIMEOUT2_MS if fifo_to2_ms is None else max(0.0, float(fifo_to2_ms))
    margin = DEFAULT_ROUTE_TTL_MARGIN_S if margin_s is None else max(0.0, float(margin_s))
    return (t1 + t2) / 1000.0 + margin


DEFAULT_ROUTE_PENDING_TTL_S = compute_ttl_s()


class RouteTracker:
    """Một nguồn sự thật duy nhất cho hàng đợi xác nhận OP_DONE/OP_FAIL của Mode 4 và Mode 6."""

    def __init__(self, ttl_s: float = DEFAULT_ROUTE_PENDING_TTL_S, clock=None):
        self.lock = threading.RLock()
        self.ttl_s = float(ttl_s or DEFAULT_ROUTE_PENDING_TTL_S)
        self._clock = clock or time.monotonic
        self.quota_pending: dict[str, tuple] = {}
        self.inventory_pending: dict[str, tuple] = {}
        self.last_op_fail_at: dict[str, float] = {}

    def prune_expired(self, now: float = None, ttl_s: float = None) -> tuple[list, list]:
        """Xóa các mục pending quá hạn TTL; trả về (expired_quota, expired_inventory)."""
        now_ts = self._clock() if now is None else float(now)
        eff_ttl = self.ttl_s if ttl_s is None else float(ttl_s or self.ttl_s)
        expired_q: list[tuple[str, tuple]] = []
        expired_inv: list[tuple[str, tuple]] = []
        with self.lock:
            for op, entry in list(self.quota_pending.items()):
                ts = entry[2] if (isinstance(entry, (tuple, list)) and len(entry) >= 3) else None
                if ts is not None and (now_ts - float(ts)) >= eff_ttl:
                    self.quota_pending.pop(op, None)
                    expired_q.append((op, entry))
            for op, entry in list(self.inventory_pending.items()):
                ts = entry[2] if (isinstance(entry, (tuple, list)) and len(entry) >= 3) else None
                if ts is not None and (now_ts - float(ts)) >= eff_ttl:
                    self.inventory_pending.pop(op, None)
                    expired_inv.append((op, entry))
        return expired_q, expired_inv

    def reserve_quota(
        self,
        class_name: str,
        subject: str,
        bin_name: str,
        op_id: str = None,
        now: float = None,
        ttl_s: float = None,
    ) -> str:
        """Giữ chỗ chỉ tiêu Mode 6 chờ OP_DONE cho một cuốn sách đã gán ngăn."""
        now_ts = self._clock() if now is None else float(now)
        with self.lock:
            if ttl_s is not None:
                self.prune_expired(now=now_ts, ttl_s=ttl_s)
            op = op_id or uuid.uuid4().hex
            self.quota_pending[op] = (class_name, subject, now_ts, bin_name)
            return op

    def reserve_inventory(
        self,
        subject: str,
        grade: str,
        bin_name: str,
        op_id: str = None,
        now: float = None,
        ttl_s: float = None,
    ) -> str:
        """Giữ chỗ cộng tồn kho Mode 4 chờ OP_DONE từ ESP32."""
        now_ts = self._clock() if now is None else float(now)
        with self.lock:
            if ttl_s is not None:
                self.prune_expired(now=now_ts, ttl_s=ttl_s)
            op = op_id or uuid.uuid4().hex
            self.inventory_pending[op] = (subject, grade, now_ts, bin_name)
            return op

    def finish(
        self,
        op_id: str,
        completed: bool,
        reason: str = "",
        now: float = None,
    ) -> tuple:
        """Hoàn tất hoặc hủy pending cho op_id; trả về (quota_item, inv_item)."""
        now_ts = self._clock() if now is None else float(now)
        with self.lock:
            q_item = self.quota_pending.pop(op_id, None)
            inv_item = self.inventory_pending.pop(op_id, None)
            if not completed and reason == "OP_FAIL":
                route_bin = ""
                if isinstance(q_item, (tuple, list)) and len(q_item) >= 4:
                    route_bin = q_item[3]
                elif isinstance(inv_item, (tuple, list)) and len(inv_item) >= 4:
                    route_bin = inv_item[3]
                if route_bin:
                    self.last_op_fail_at[route_bin] = now_ts
            return q_item, inv_item

    def cancel_oldest_for_bin(self, bin_name: str, reason: str = "") -> list[tuple[str, object, object]]:
        """Hủy mục pending lâu nhất của một ngăn (1R/2R/PASS) khi firmware báo timeout."""
        cancelled: list[tuple[str, object, object]] = []
        with self.lock:
            target_ops: list[str] = []
            for pending_map in (self.quota_pending, self.inventory_pending):
                if not pending_map:
                    continue
                oldest_op = None
                oldest_ts = None
                for op, entry in pending_map.items():
                    if not (isinstance(entry, (tuple, list)) and len(entry) >= 4):
                        continue
                    if entry[3] != bin_name:
                        continue
                    ts = float(entry[2])
                    if oldest_ts is None or ts < oldest_ts:
                        oldest_ts = ts
                        oldest_op = op
                if oldest_op is not None and oldest_op not in target_ops:
                    target_ops.append(oldest_op)
            for op in target_ops:
                q_item, inv_item = self.finish(op, False, reason=reason)
                cancelled.append((op, q_item, inv_item))
        return cancelled

    def reset(self, reason: str = "") -> tuple[int, int]:
        """Xóa toàn bộ pending của cả Mode 6 và Mode 4 (giữ nguyên dict gốc để alias đồng bộ)."""
        del reason
        with self.lock:
            n_q = len(self.quota_pending)
            n_inv = len(self.inventory_pending)
            self.quota_pending.clear()
            self.inventory_pending.clear()
            return n_q, n_inv

    def active_quota_counts(self, now: float = None, ttl_s: float = None) -> dict[str, dict[str, int]]:
        """Tổng hợp số sách đang chờ gạt theo {class_name: {subject: count}} sau khi dọn TTL."""
        with self.lock:
            self.prune_expired(now=now, ttl_s=ttl_s)
            counts: dict[str, dict[str, int]] = {}
            for entry in self.quota_pending.values():
                if not (isinstance(entry, (tuple, list)) and len(entry) >= 2):
                    continue
                name, subject = entry[0], entry[1]
                cls_counts = counts.setdefault(name, {})
                cls_counts[subject] = cls_counts.get(subject, 0) + 1
            return counts

    def recent_op_fail(self, bin_name: str = None, within_s: float = 1.5, now: float = None) -> bool:
        """Kiểm tra có OP_FAIL gần đây trong khoảng within_s giây hay không."""
        if isinstance(bin_name, (int, float)):
            within_s = float(bin_name)
            bin_name = None
        now_ts = self._clock() if now is None else float(now)
        with self.lock:
            if bin_name is None:
                return any(
                    bool(ts) and (now_ts - float(ts)) <= float(within_s)
                    for ts in self.last_op_fail_at.values()
                )
            last_fail = float(self.last_op_fail_at.get(bin_name, 0.0) or 0.0)
            return bool(last_fail) and (now_ts - last_fail) <= float(within_s)


def resolve_app_route_ttl_s(app) -> float:
    """Lấy TTL pending hiệu lực trên app (ưu tiên override test/cấu hình, mặc định từ FIFO timeouts)."""
    override = getattr(app, "route_pending_ttl_s", None)
    if override is not None:
        try:
            val = float(override)
            if val > 0:
                return val
        except (TypeError, ValueError):
            pass
    cfg = getattr(app, "config", None)
    cfg_dict = cfg if isinstance(cfg, dict) else {}
    t1 = getattr(app, "fifo_to1_ms", getattr(app, "fifo_timeout1_ms", cfg_dict.get("fifoTimeout1", cfg_dict.get("fifo_to1_ms"))))
    t2 = getattr(app, "fifo_to2_ms", getattr(app, "fifo_timeout2_ms", cfg_dict.get("fifoTimeout2", cfg_dict.get("fifo_to2_ms"))))
    if t1 is not None or t2 is not None:
        try:
            return compute_ttl_s(t1, t2)
        except (TypeError, ValueError):
            pass
    return DEFAULT_ROUTE_PENDING_TTL_S


def get_route_tracker(app) -> RouteTracker:
    """Lấy hoặc khởi tạo RouteTracker gắn trên app và đồng bộ các alias tương thích ngược."""
    d = app.__dict__
    tracker = d.get("_route_tracker")
    if isinstance(tracker, RouteTracker):
        return tracker
    with _TRACKER_INIT_LOCK:
        tracker = d.get("_route_tracker")
        if isinstance(tracker, RouteTracker):
            return tracker
        tracker = RouteTracker(ttl_s=resolve_app_route_ttl_s(app))
        old_lock = d.get("_quota_lock")
        if isinstance(old_lock, type(threading.RLock())):
            tracker.lock = old_lock
        old_qp = d.get("_quota_pending")
        if isinstance(old_qp, dict):
            tracker.quota_pending = old_qp
        old_ip = d.get("_inventory_pending")
        if isinstance(old_ip, dict):
            tracker.inventory_pending = old_ip
        old_fail = d.get("_last_op_fail_at")
        if isinstance(old_fail, dict):
            tracker.last_op_fail_at = old_fail
        d["_route_tracker"] = tracker
        d["_quota_lock"] = tracker.lock
        d["_quota_pending"] = tracker.quota_pending
        d["_inventory_pending"] = tracker.inventory_pending
        d["_last_op_fail_at"] = tracker.last_op_fail_at
        return tracker


def _emit_route_log(app, msg: str):
    if hasattr(app, "_log_route_event"):
        try:
            app._log_route_event(msg)
            return
        except (AttributeError, RuntimeError, TypeError, ValueError):
            pass
    if hasattr(app, "log_esp"):
        try:
            app.log_esp(msg)
            return
        except (AttributeError, RuntimeError, TypeError, ValueError):
            pass
    if hasattr(app, "log_ai"):
        try:
            app.log_ai(msg)
        except (AttributeError, RuntimeError, TypeError, ValueError):
            pass


def prune_app_route_pending(app, now: float = None) -> int:
    """Dọn các mục pending quá hạn trên RouteTracker của app và ghi log sự kiện."""
    tracker = get_route_tracker(app)
    ttl = resolve_app_route_ttl_s(app)
    expired_q, expired_inv = tracker.prune_expired(now=now, ttl_s=ttl)
    for op, entry in expired_q:
        name = entry[0] if len(entry) >= 1 else ""
        subj = entry[1] if len(entry) >= 2 else ""
        _emit_route_log(
            app,
            f"[Mode 6] Giải phóng chỉ tiêu chờ quá hạn TTL ({ttl:.0f}s): op={str(op)[:8]} lớp={name} môn={subj}",
        )
    for op, entry in expired_inv:
        subj = entry[0] if len(entry) >= 1 else ""
        gr = entry[1] if len(entry) >= 2 else ""
        _emit_route_log(
            app,
            f"[Mode 4] Hủy cộng tồn kho quá hạn TTL ({ttl:.0f}s): op={str(op)[:8]} môn={subj} lớp={gr}",
        )
    return len(expired_q) + len(expired_inv)


def commit_mode4_inventory(app, subj: str, gr: str):
    """Cộng tồn kho Mode 4 vào InventoryManager, SQLite (chỉ khi bật đồng bộ Mode Phân loại) và làm mới UI."""
    inv = getattr(app, "inventory", None)
    cfg = getattr(app, "config", None)
    sync_on = bool(
        getattr(app, "classification_sync_enabled", False)
        or (isinstance(cfg, dict) and cfg.get("classification_sync_enabled", False))
    )
    if inv is not None:
        if hasattr(inv, "reload_if_changed"):
            inv.reload_if_changed()
        inv.add(subj, gr)
    if sync_on:
        try:
            ldb.get_db().set_inventory(subj, gr, delta=1)
        except (sqlite3.Error, OSError, ValueError, TypeError, RuntimeError, AttributeError):
            _LOG.debug("Bỏ qua lỗi (%s:commit_mode4_inventory)", __name__, exc_info=True)
    ui_q = getattr(app, "ui_q", None)
    if ui_q is not None:
        ui_q.put(("refresh_inv", None))
