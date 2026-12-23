# -*- coding: utf-8 -*-
"""Mixin điều phối nhận diện AI 3 tầng (pHash -> Local OCR/Rules -> Cloud Vision) cho ModernBookSortApp."""

import copy
import os
import queue
from contextlib import nullcontext
import re
import threading
import time
import uuid

import cv2
import numpy as np

from booksort.ocr import core as core
from booksort.library import condition_compare as bcc
from booksort.data import book_lookup as blookup
from booksort.vision import gemini_vision as gv
from booksort.vision.local_models import reader_for_mode
from booksort.hardware.route_tracker import (
    commit_mode4_inventory,
    get_route_tracker,
    prune_app_route_pending,
    resolve_app_route_ttl_s,
)
from booksort.ui.theme import (
    C_AMBER,
    C_EMERALD,
    C_ROSE,
    C_SKY,
    MAX_HISTORY_ITEMS,
    STALE_FRAME_SEC,
)
import logging

_LOG = logging.getLogger(__name__)
_JOB_MODE_LOCAL = threading.local()


class _ModeSnapshot:
    """Bản sao bất biến theo lượt quét của chế độ và bộ quy tắc phân loại."""

    __slots__ = ("active_mode", "custom_rules", "subject_rules", "class_rules", "bins")

    def __init__(self, active_mode: str, custom_rules: dict, subject_rules: dict, class_rules: dict):
        self.active_mode = str(active_mode or "mode1")
        self.custom_rules = copy.deepcopy(custom_rules) if isinstance(custom_rules, dict) else {}
        self.subject_rules = copy.deepcopy(subject_rules) if isinstance(subject_rules, dict) else {}
        self.class_rules = copy.deepcopy(class_rules) if isinstance(class_rules, dict) else {}
        bins = core.MODES.get(self.active_mode, {}).get("bins", {})
        if self.active_mode == "mode5":
            bins = core.build_mode5_bins(self.subject_rules)
        elif self.active_mode == "mode6":
            bins = core.build_mode6_bins(self.class_rules)
        self.bins = copy.deepcopy(bins)


def _capture_mode_snapshot(app, mode: str = None) -> _ModeSnapshot:
    mk = mode if mode is not None else getattr(app, "active_mode", "mode1")
    rules = getattr(app, "custom_rules", None)
    if rules is None:
        rules = dict(getattr(core, "DEFAULT_CUSTOM_RULES", {}))
    subj_rules = getattr(app, "subject_rules", None)
    if subj_rules is None:
        subj_rules = dict(getattr(core, "DEFAULT_SUBJECT_RULES", {"bin1_subject": "Vật Lí", "bin2_subject": "Hóa Học"}))
    cls_rules = getattr(app, "class_rules", None)
    if cls_rules is None:
        cls_rules = dict(getattr(core, "DEFAULT_CLASS_QUOTA_RULES", {}))
    return _ModeSnapshot(mk, rules, subj_rules, cls_rules)


def _push_job_ctx(app, snap: _ModeSnapshot, book_deadline: float = None) -> list:
    stack = getattr(_JOB_MODE_LOCAL, "stack", None)
    if stack is None:
        stack = []
        _JOB_MODE_LOCAL.stack = stack
    entry = [id(app), snap, book_deadline, False, 0.0]
    stack.append(entry)
    return entry


def _pop_job_ctx(entry: list):
    stack = getattr(_JOB_MODE_LOCAL, "stack", None)
    if not stack:
        return
    if stack[-1] is entry:
        stack.pop()
    else:
        for i in range(len(stack) - 1, -1, -1):
            if stack[i] is entry:
                stack.pop(i)
                break


def _get_active_job_entry(app):
    stack = getattr(_JOB_MODE_LOCAL, "stack", None)
    if not stack:
        return None
    app_id = id(app)
    for entry in reversed(stack):
        if entry[0] == app_id:
            return entry
    return None


def _get_active_job_snap(app):
    entry = _get_active_job_entry(app)
    return entry[1] if entry is not None else None


def _get_active_job_deadline(app):
    entry = _get_active_job_entry(app)
    return entry[2] if entry is not None else None


def _resolve_job_ctx(app, mode: str = None):
    snap = _get_active_job_snap(app)
    if mode is not None:
        mk = mode
    elif snap is not None:
        mk = snap.active_mode
    else:
        mk = getattr(app, "active_mode", "mode1")

    if snap is not None and (mode is None or mode == snap.active_mode):
        rules = snap.custom_rules
        subj_rules = snap.subject_rules
        cls_rules_base = snap.class_rules
    else:
        rules = getattr(app, "custom_rules", None) or {}
        subj_rules = getattr(app, "subject_rules", None) or dict(
            getattr(core, "DEFAULT_SUBJECT_RULES", {"bin1_subject": "Vật Lí", "bin2_subject": "Hóa Học"})
        )
        cls_rules_base = getattr(app, "class_rules", None) or dict(getattr(core, "DEFAULT_CLASS_QUOTA_RULES", {}))
    return mk, rules, subj_rules, cls_rules_base


def _merge_live_quota_done(app, base_rules: dict) -> dict:
    rules = copy.deepcopy(base_rules or getattr(core, "DEFAULT_CLASS_QUOTA_RULES", {}))
    live = getattr(app, "class_rules", None)
    if isinstance(live, dict) and isinstance(live.get("done"), dict):
        classes = rules.get("classes") or {}
        live_done = live.get("done") or {}
        done_out = rules.setdefault("done", {})
        for cname in classes:
            if cname in live_done and isinstance(live_done[cname], dict):
                done_out[cname] = dict(live_done[cname])
    return rules


def _effective_class_rules(app, base_rules: dict = None):
    prune_app_route_pending(app)
    tracker = get_route_tracker(app)
    with tracker.lock:
        if base_rules is None:
            snap = _get_active_job_snap(app)
            base_rules = snap.class_rules if snap is not None else None
        if base_rules is not None:
            rules = _merge_live_quota_done(app, base_rules)
        else:
            rules = copy.deepcopy(getattr(app, "class_rules", getattr(core, "DEFAULT_CLASS_QUOTA_RULES", {})))
        pending_counts = tracker.active_quota_counts(ttl_s=resolve_app_route_ttl_s(app))
        for name, subj_counts in pending_counts.items():
            counts = rules.setdefault("done", {}).setdefault(name, {})
            for subject, cnt in subj_counts.items():
                counts[subject] = counts.get(subject, 0) + cnt
        return rules


def _reserve_quota(app, route, subject):
    prune_app_route_pending(app)
    tracker = get_route_tracker(app)
    with tracker.lock:
        current = core.normalize_class_quota_rules(_effective_class_rules(app))
        updated = core.increment_mode6_done(copy.deepcopy(current), route, subject=subject)
        for name, counts in updated["done"].items():
            for key, count in counts.items():
                if count > current["done"].get(name, {}).get(key, 0):
                    return tracker.reserve_quota(name, key, route)
    return None


def _reserve_inventory(app, route, subj, gr):
    prune_app_route_pending(app)
    return get_route_tracker(app).reserve_inventory(subj, gr, route)


def _capture_worker(app):
    while True:
        job = app._capture_q.get()
        try:
            if job is None:
                return
            cancel, deadline, capture, from_esp = job
            if not cancel.wait(max(0.0, deadline - time.monotonic())):
                try:
                    capture()
                except (RuntimeError, OSError, ValueError, TypeError, cv2.error, AttributeError, KeyError):
                    _LOG.exception("Lỗi chụp ảnh")
                    if from_esp and not cancel.is_set():
                        app.send_cmd("CANCEL")
        finally:
            if job is not None:
                with app._pending_timers_lock:
                    app._pending_captures.pop(cancel, None)
            app._capture_q.task_done()
            job = capture = None


def _timed_read(app, reader_fn, *args, **kwargs):
    entry = _get_active_job_entry(app)
    started = time.perf_counter()
    try:
        return reader_fn(*args, **kwargs)
    finally:
        if entry is not None:
            entry[4] += (time.perf_counter() - started) * 1000


def _publish_scan(app, scan, crop):
    # Images travel only with their own UI event. Never put them in the 500-row history.
    preview = None
    if scan["bin"] != "EMPTY" and crop is not None and getattr(crop, "size", 0):
        try:
            h, w = crop.shape[:2]
            ratio = min(1.0, 720 / max(w, h))
            preview = cv2.resize(crop, (max(1, round(w * ratio)), max(1, round(h * ratio))), interpolation=cv2.INTER_AREA)
        except (ValueError, TypeError, cv2.error):
            _LOG.warning("Không tạo được ảnh lượt quét %s", scan.get("id"), exc_info=True)
    app.ui_q.put(("result", dict(scan, review_crop=preview)))


class ClassificationPipelineMixin:
    """Chứa toàn bộ luồng Trigger, pHash Cache, Local OCR/Rules, Cloud Vision và điều phối gửi lệnh ESP32."""

    def _effective_openrouter_model(self, mode_key: str = None) -> str:
        """Trả về model OpenRouter thực tế theo chế độ: Mode 3 luôn tránh decision-1 và dùng Gemma 4 A4B."""
        if mode_key is not None:
            mk = mode_key
        else:
            snap = _get_active_job_snap(self)
            mk = snap.active_mode if snap is not None else getattr(self, "active_mode", "mode1")
        raw_m = str(getattr(self, "openrouter_model", gv.DEFAULT_OPENROUTER_MODEL) or gv.DEFAULT_OPENROUTER_MODEL).strip()
        if mk == "mode3" and gv._is_decision_model(raw_m):
            return str(getattr(gv, "DEFAULT_MODE3_OPENROUTER_MODEL", "google/gemma-4-26b-a4b-it"))
        return raw_m

    # ============================ AI OCR & PHÂN LOẠI ============================
    def _load_models(self):
        if os.environ.get("BOOKSORT_DISABLE_REAL_DB_LOG") != "1" and getattr(self, "root", None) is not None:
            cb = getattr(self, "cover_bank", None)
            if cb is not None:
                def _load_cb_bg():
                    try:
                        db_p = os.path.join(core.BASE_DIR, "booksort_library.db")
                        n_cb = cb.load_from_sqlite(db_p, base_dir=core.BASE_DIR)
                        n_seed = cb.load_from_seed_manifest(os.path.join(core.BASE_DIR, "seed_covers", "manifest.json"), base_dir=core.BASE_DIR)
                        if (n_cb + n_seed) > 0 and not getattr(self, "_closing", False):
                            self.log_ai(f"[Local AI] Đã nạp {n_cb} mẫu lịch sử + {n_seed} bìa SGK chuẩn vào Bộ nhớ Thị giác")
                    except (OSError, ValueError, TypeError, RuntimeError, AttributeError, KeyError):
                        _LOG.debug("Bỏ qua lỗi (%s:60)", __name__, exc_info=True)
                threading.Thread(target=_load_cb_bg, daemon=True).start()
            if getattr(self, "enable_local_llm", False) and os.environ.get("BOOKSORT_DISABLE_LOCAL_LLM") != "1":
                def _prewarm_llm_bg():
                    try:
                        m_name = getattr(self, "local_llm_model", getattr(core, "DEFAULT_LOCAL_LLM_MODEL", "qwen2.5:0.5b"))
                        if hasattr(core, "prewarm_local_llm") and core.prewarm_local_llm(model=m_name):
                            if not getattr(self, "_closing", False):
                                self.log_ai(f"[Local AI] Đã kết nối mô hình ngữ nghĩa cục bộ {m_name}")
                    except (OSError, ValueError, TypeError, RuntimeError, AttributeError):
                        _LOG.debug("Bỏ qua lỗi (%s:70)", __name__, exc_info=True)
                threading.Thread(target=_prewarm_llm_bg, daemon=True).start()
        if self.gemini_api_key:
            threading.Thread(target=gv.prewarm_gemini_connection, daemon=True).start()
        if getattr(self, "openrouter_api_key", ""):
            eff_or = ClassificationPipelineMixin._effective_openrouter_model(self)
            threading.Thread(
                target=gv.prewarm_openrouter_connection,
                args=(self.openrouter_api_key, eff_or),
                daemon=True,
            ).start()
            m3_or = str(getattr(gv, "DEFAULT_MODE3_OPENROUTER_MODEL", "google/gemma-4-26b-a4b-it"))
            if "decision" in eff_or.lower() and m3_or != eff_or:
                threading.Thread(
                    target=gv.prewarm_openrouter_connection,
                    args=(self.openrouter_api_key, m3_or),
                    daemon=True,
                ).start()
        has_ck = self._has_cloud_key()
        if getattr(self, "ai_engine", "hybrid") == "gemini" and has_ck:
            lbl = self._active_cloud_label()
            short_lbl = self._short_cloud_label(lbl) if hasattr(self, "_short_cloud_label") else lbl
            self.ui_q.put(("ai_pill", (f"Cloud: {short_lbl}", C_SKY)))
            self.log_ai(f"[Cloud] Sẵn sàng chế độ 100% Cloud ({lbl}) — nạp sẵn EasyOCR trong nền sau 2.5s")
            if (
                getattr(self, "root", None) is not None
                and os.environ.get("BOOKSORT_SKIP_BG_OCR_PRELOAD") != "1"
                and os.environ.get("BOOKSORT_DISABLE_REAL_DB_LOG") != "1"
            ):
                def _bg_preload():
                    if getattr(self, "_closing", False) or self.models_ready.is_set():
                        return
                    self._ensure_ocr_loaded_async(silent_pill=True)

                tm = threading.Timer(2.5, _bg_preload)
                tm.daemon = True
                with self._pending_timers_lock:
                    if not self._closing:
                        self._preload_timer = tm
                        tm.start()
            return
        self._load_ocr_models_sync()

    def _ensure_ocr_loaded_async(self, silent_pill: bool = False):
        if self.models_ready.is_set():
            return
        lock = getattr(self, "_ocr_load_lock", None)
        if lock is None:
            lock = threading.Lock()
            self._ocr_load_lock = lock
        with lock:
            if self.models_ready.is_set() or getattr(self, "_ocr_loading", False):
                return
            self._ocr_loading = True
        if not silent_pill and getattr(self, "ai_engine", "hybrid") != "gemini":
            self.ui_q.put(("ai_pill", ("AI: Đang nạp OCR...", C_AMBER)))
        threading.Thread(target=self._load_ocr_models_sync, daemon=True).start()

    def _load_ocr_models_sync(self):
        try:
            try:
                import torch
                self.gpu_active = torch.cuda.is_available()
                if self.gpu_active:
                    torch.backends.cudnn.benchmark = True
            except (ImportError, OSError, RuntimeError, AttributeError):
                self.gpu_active = False
            self.log_ai(f"Đang nạp EasyOCR ({'GPU CUDA' if self.gpu_active else 'CPU'})...")
            self.ui_q.put(("ocr_device", ("EasyOCR · Đang nạp mô hình", C_AMBER)))
            from booksort.vision.local_models import load_reader
            self.reader, weights = load_reader(core.BASE_DIR, self.gpu_active, self.log_ai)
            try:
                _warm = np.zeros((128, 128, 3), dtype=np.uint8)
                self.reader.readtext(_warm, detail=0, paragraph=False, canvas_size=448)
            except (RuntimeError, ValueError, TypeError, OSError, cv2.error, AttributeError):
                _LOG.debug("Bỏ qua lỗi (%s:155)", __name__, exc_info=True)
            try:
                _cnn = getattr(self, "cover_cnn", None)
                if _cnn is not None and hasattr(_cnn, "warmup"):
                    _cnn.warmup()
            except (RuntimeError, ValueError, TypeError, OSError, AttributeError):
                _LOG.debug("Bỏ qua lỗi (%s:161)", __name__, exc_info=True)
            self.models_ready.set()
            eng = "GPU CUDA" if self.gpu_active else "CPU"
            has_ck = self._has_cloud_key()
            full_lbl = self._active_cloud_label()
            short_lbl = self._short_cloud_label(full_lbl) if hasattr(self, "_short_cloud_label") else full_lbl
            if self.ai_engine == "hybrid":
                self.ui_q.put(("ai_pill", (f"Hybrid ({short_lbl})", C_EMERALD if has_ck else C_AMBER)))
            elif self.ai_engine == "gemini":
                self.ui_q.put(("ai_pill", (f"Cloud: {short_lbl}", C_SKY if has_ck else C_AMBER)))
            else:
                self.ui_q.put(("ai_pill", (f"AI: Sẵn sàng ({eng})", C_EMERALD)))
            self.ui_q.put(("ocr_device", (f"EasyOCR · {eng} · Trọng số {weights}", C_EMERALD)))
            self.log_ai(f"[OK] EasyOCR sẵn sàng ({eng})")
        except (ImportError, OSError, RuntimeError, ValueError, TypeError, AttributeError, KeyError) as e:
            self.ui_q.put(("ocr_device", ("EasyOCR · Nạp lỗi, xem nhật ký AI", C_AMBER)))
            self.log_ai(f"[CẢNH BÁO] Lỗi nạp EasyOCR: {e}")
        finally:
            self._ocr_loading = False

    def _retrain_ml(self):
        ml = getattr(self, "ml", None)
        store = getattr(self, "store", None)
        if ml is None or store is None:
            return
        lock = getattr(self, "train_lock", None)
        if lock is not None:
            with lock:
                ml.train(store.samples(mode_key=getattr(self, "active_mode", "mode1")))
        else:
            ml.train(store.samples(mode_key=getattr(self, "active_mode", "mode1")))

    def manual_scan(self):
        self._enqueue_trigger()

    def _frame_sharpness_score(self, frame) -> float:
        """Tính nhanh độ nét Laplacian trên vùng Trạm 1 (< 1ms) để chọn khung ít rung/out nét nhất."""
        if frame is None or getattr(frame, "size", 0) == 0:
            return 0.0
        try:
            sz = getattr(self, "scan_zone", "full")
            zf = float(getattr(self, "scan_zone_frac", 0.52))
            zx, zy, zw, zh = core.get_scan_zone_rect(frame, sz, zf)
            roi = frame[zy:zy + zh, zx:zx + zw] if zw > 0 and zh > 0 else frame
            h, w = roi.shape[:2]
            if w > 320:
                sc = 320.0 / float(w)
                roi = cv2.resize(roi, (320, max(16, int(round(h * sc)))), interpolation=cv2.INTER_AREA)
            gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY) if roi.ndim == 3 else roi
            return float(cv2.Laplacian(gray, cv2.CV_64F).var())
        except (cv2.error, ValueError, TypeError, AttributeError):
            return 0.0

    def _capture_sharpest_frame_with_ts(self, max_frames: int = 3, step_wait_s: float = 0.035):
        """Lấy cụm nhanh tối đa 3 khung hình kèm cổng kiểm tra sách vào trọn vùng Trạm 1 (gia hạn tối đa 3 khung nếu mới nhô mép)."""
        def sample(previous=None):
            if getattr(self, "cam_lock", None) is not None and hasattr(self, "latest_frame"):
                return self._camera_sample(previous, 0.0 if previous is None else step_wait_s)
            frame, fid = self._get_frame() if previous is None else self._get_frame_after(previous, step_wait_s)
            return frame, fid, float(getattr(self, "latest_frame_ts", 0.0) or 0.0)

        session = getattr(self, "_cam_open_seq", 0)
        best_f, best_id, best_ts = sample()
        if best_f is None or not getattr(self, "cam_run", False) or max_frames <= 1:
            return best_f, best_id, best_ts

        sz = str(getattr(self, "scan_zone", "full") or "full").strip().lower()
        zf = float(getattr(self, "scan_zone_frac", 0.52) or 0.52)
        zoned = sz in ("bottom", "top", "left", "right")
        best_s = self._frame_sharpness_score(best_f)
        if zoned and hasattr(core, "check_entry_completeness"):
            best_comp, best_prog = core.check_entry_completeness(best_f, sz, zf)
        else:
            best_comp, best_prog = True, 1.0

        def _is_better(sc: float, comp: bool, prog: float) -> bool:
            if comp != best_comp:
                return bool(comp and (best_s <= 0.0 or sc >= best_s * 0.35))
            if not comp:
                return (prog > best_prog + 0.05) or (abs(prog - best_prog) <= 0.05 and sc >= best_s)
            return sc >= best_s

        cur_id = best_id
        # Allow extra frames only until a complete book enters the selected zone.
        for index in range(max_frames - 1 + (3 if zoned else 0)):
            if index >= max_frames - 1 and best_comp:
                break
            nf, nid, nts = sample(cur_id)
            if session != getattr(self, "_cam_open_seq", 0):
                return None, 0, 0.0
            if nf is None or nid <= cur_id:
                break
            cur_id = nid
            sc = self._frame_sharpness_score(nf)
            comp, prog = core.check_entry_completeness(nf, sz, zf) if (zoned and hasattr(core, "check_entry_completeness")) else (True, 1.0)
            if _is_better(sc, comp, prog):
                best_f, best_id, best_ts, best_s, best_comp, best_prog = nf, nid, nts, sc, comp, prog
        return best_f, best_id, best_ts

    def _capture_sharpest_frame(self, max_frames: int = 3, step_wait_s: float = 0.035):
        """Lấy cụm nhanh 3 khung hình liên tiếp và chọn khung nét nhất để chống out nét khi sách mới vào."""
        f, fid, _ = self._capture_sharpest_frame_with_ts(max_frames=max_frames, step_wait_s=step_wait_s)
        return f, fid

    def _handle_stale_camera(self, age_sec: float, from_esp: bool = False):
        """Dừng băng tải an toàn khi Phone Cam/Webcam bị mất kết nối (không đọc lại khung hình cũ)."""
        self.send_cmd("CONV_OFF")
        self._turn_cmd_sent = True
        if from_esp:
            self.send_cmd("CANCEL")
        n_cleared = ClassificationPipelineMixin._clear_pending_triggers(self, send_cancel=True, reason="Mất camera")
        self._reject_block_until = time.monotonic() + 1.5
        self.conveyor_running = False
        if hasattr(self, "_play_pc_alarm"):
            self._play_pc_alarm("siren")
        ui_q = getattr(self, "ui_q", None)
        if ui_q is not None:
            ui_q.put(("conv", False))
            cam_badge = f"MẤT CAMERA — {n_cleared} cuốn cần đặt lại!" if n_cleared > 0 else "MẤT CAMERA — DỪNG!"
            ui_q.put(("badge", (cam_badge, C_ROSE)))
        rep = core.dbglog.report_hardware_error(
            "ERR_HW_CAM_STALE",
            detail=f"Khung hình đã cũ {age_sec:.1f}s (nghi Phone Cam tắt màn hình hoặc rớt Wi-Fi) -> Đã DỪNG BĂNG TẢI!",
        )
        self.log_ai(rep["formatted"])

    def _maybe_submit_parallel_cloud(self, frame, frame_ts: float, captured_at: float = 0.0, mode_snap: _ModeSnapshot = None):
        """Gửi trước request Cloud Vision trên ThreadPool (tối đa 6 song song) nhưng vẫn xả lệnh FIFO đúng thứ tự."""
        pool = getattr(self, "_cloud_pool", None)
        if pool is None or frame is None:
            return None
        if getattr(self, "ai_engine", "") != "gemini":
            return None
        if ClassificationPipelineMixin._is_gemini_circuit_open(self):
            return None
        full_snap = mode_snap if isinstance(mode_snap, _ModeSnapshot) else _capture_mode_snapshot(self)
        mode_k = full_snap.active_mode
        if getattr(self, "enable_phash_cache", False) and hasattr(self, "_lookup_vision_cache"):
            try:
                _p_entry = _push_job_ctx(self, full_snap)
                try:
                    if self._lookup_vision_cache(frame) is not None:
                        return None
                finally:
                    _pop_job_ctx(_p_entry)
            except (cv2.error, ValueError, TypeError, RuntimeError, AttributeError, KeyError):
                _LOG.debug("Bỏ qua lỗi (%s:317)", __name__, exc_info=True)
        ref_ts = float(captured_at) if float(captured_at or 0.0) > 0.0 else time.monotonic()
        if getattr(self, "cam_run", False) and frame_ts > 0.0 and max(0.0, ref_ts - frame_ts) > STALE_FRAME_SEC:
            return None
        if not (hasattr(self, "_classify_cloud_vision") and hasattr(self, "active_mode") and hasattr(self, "custom_rules")):
            return None
        if mode_k == "mode5":
            rules_snap = dict(full_snap.subject_rules)
        elif mode_k == "mode6":
            rules_snap = copy.deepcopy(_effective_class_rules(self, base_rules=full_snap.class_rules))
        else:
            rules_snap = dict(full_snap.custom_rules)
        subj_rules_snap = dict(full_snap.subject_rules)
        cls_rules_snap = copy.deepcopy(_effective_class_rules(self, base_rules=full_snap.class_rules))
        sz = getattr(self, "scan_zone", "full")
        zf = float(getattr(self, "scan_zone_frac", 0.52))
        to_cap = min(float(getattr(self, "gemini_timeout", 10.0) or 10.0), 4.5)
        frame_copy = frame.copy()
        t_sub = time.monotonic()

        def _call_cloud():
            _c_entry = _push_job_ctx(self, full_snap)
            try:
                provider = str(getattr(self, "cloud_provider", "gemini") or "gemini").strip().lower()
                or_key = str(getattr(self, "openrouter_api_key", "") or "").strip()
                gem_key = str(getattr(self, "gemini_api_key", "") or "").strip()
                or_model = ClassificationPipelineMixin._effective_openrouter_model(self, mode_k)
                if provider == "openrouter" and or_key:
                    or_timeout = min(float(getattr(self, "gemini_timeout", 10.0)), max(float(to_cap), 6.5))
                    res = gv.classify_image_with_openrouter(
                        frame_copy,
                        api_key=or_key,
                        mode_key=mode_k,
                        custom_rules=rules_snap,
                        model_name=or_model,
                        timeout=or_timeout,
                        roi_mode="full",
                        custom_roi=None,
                        default_bin=self.default_bin,
                        scan_zone=sz,
                        zone_frac=zf,
                        subject_rules=subj_rules_snap,
                        class_rules=cls_rules_snap,
                    )
                    if not res.get("ok") and gem_key:
                        res = gv.classify_image_with_gemini(
                            frame_copy,
                            api_key=gem_key,
                            mode_key=mode_k,
                            custom_rules=rules_snap,
                            model_name=self.gemini_model,
                            timeout=min(float(to_cap), 4.5),
                            roi_mode="full",
                            custom_roi=None,
                            default_bin=self.default_bin,
                            scan_zone=sz,
                            zone_frac=zf,
                            subject_rules=subj_rules_snap,
                            class_rules=cls_rules_snap,
                        )
                    return res
                try:
                    return self._classify_cloud_vision(
                        frame_copy,
                        timeout=to_cap,
                        roi_mode="full",
                        custom_roi=None,
                        scan_zone=sz,
                        zone_frac=zf,
                        mode=mode_k,
                        rules_snap=rules_snap,
                        subj_rules_snap=subj_rules_snap,
                        cls_rules_snap=cls_rules_snap,
                    )
                except TypeError:
                    return self._classify_cloud_vision(
                        frame_copy,
                        timeout=to_cap,
                        roi_mode="full",
                        custom_roi=None,
                        scan_zone=sz,
                        zone_frac=zf,
                    )
            finally:
                _pop_job_ctx(_c_entry)

        try:
            fut = pool.submit(_call_cloud)
            return (fut, mode_k, rules_snap, t_sub, full_snap)
        except (RuntimeError, ValueError, TypeError, OSError):
            return None

    def _enqueue_trigger(self, t_trig: float = None, from_esp: bool = False):
        """Ghi nhận kích quét Trạm 1, kiểm tra camera tươi, và tiền-gửi Cloud song song theo thứ tự FIFO."""
        now = time.monotonic() if t_trig is None else float(t_trig)
        if (now - float(getattr(self, "_last_trigger_ts", 0.0) or 0.0)) < 0.30:
            if from_esp:
                self.send_cmd("CANCEL")
            return
        self._last_trigger_ts = now
        session_id = int(getattr(self, "_capture_session_id", 0) or 0)
        delay_ms = int(getattr(self, "capture_delay_ms", 0) or 0)
        do_stop_capture = (
            bool(getattr(self, "stop_to_capture", False))
            and bool(from_esp)
            and bool(getattr(self, "conveyor_running", False))
        )
        if not hasattr(self, "_pending_timers_lock"):
            self._pending_timers_lock = threading.Lock()
            self._pending_timers = set()
        lock = self._pending_timers_lock
        cancel = threading.Event()
        deadline = time.monotonic() + max(0, delay_ms) / 1000.0

        def valid():
            return (not cancel.is_set()
                    and session_id == getattr(self, "_capture_session_id", 0)
                    and not getattr(self, "_closing", False)
                    and not (from_esp and getattr(self, "_conveyor_user_stopped", False))
                    and time.monotonic() >= getattr(self, "_reject_block_until", 0.0))

        camera_session = getattr(self, "_cam_open_seq", 0)
        # Keep rules paired with the sensor event even during capture delay.
        cap_snap = _capture_mode_snapshot(self)

        def _capture_and_push():
            if not valid():
                return
            if do_stop_capture:
                m_lock = getattr(self, "_micro_stop_lock", None)
                ctx = m_lock if m_lock is not None else None
                if ctx is not None:
                    ctx.acquire()
                resume = False
                resume_failed = False
                try:
                    self._micro_stop_active = True
                    pause_id = uuid.uuid4().hex
                    paused = threading.Event()
                    with lock:
                        if not valid():
                            return
                        self._pause_wait = (pause_id, paused)
                        sent = self.send_cmd("CONV_PAUSE:" + pause_id)
                    if sent is False or not paused.wait(timeout=0.8):
                        if valid():
                            self._ui_conv_off()
                            self.ui_q.put(("badge", ("ESP32 chưa xác nhận dừng chụp", C_ROSE)))
                            self.log_ai("Không nhận được xác nhận dừng. Kiểm tra firmware, đặt lại sách trước khi chạy.")
                        return
                    if not valid():
                        return
                    t_stop = time.monotonic()
                    settle_s = max(0.04, min(0.80, int(getattr(self, "stop_settle_ms", 140) or 140) / 1000.0))
                    if cancel.wait(settle_s):
                        return
                    fresh_after = t_stop + settle_s * 0.5
                    if getattr(self, "cam_lock", None) is not None and hasattr(self, "latest_frame"):
                        _, _, stamp = self._camera_sample(timeout=0.08, not_before=fresh_after, timestamp_only=True)
                        if stamp < fresh_after:
                            if valid():
                                self._ui_conv_off()
                                self.ui_q.put(("badge", ("Không có ảnh mới sau khi dừng", C_ROSE)))
                            return
                    if hasattr(self, "_capture_sharpest_frame_with_ts"):
                        frame, fid, fts = self._capture_sharpest_frame_with_ts()
                    else:
                        frame, fid = self._get_frame()
                        fts = float(getattr(self, "latest_frame_ts", 0.0) or 0.0)
                    if not valid():
                        return
                    if (frame is None or not (fresh_after <= fts <= time.monotonic())
                            or camera_session != getattr(self, "_cam_open_seq", 0)):
                        self._ui_conv_off()
                        self.ui_q.put(("badge", ("Ảnh chụp không hợp lệ, kiểm tra camera", C_ROSE)))
                        return
                    resume = True
                except (RuntimeError, OSError, ValueError, TypeError, cv2.error, AttributeError, KeyError):
                    _LOG.exception("Lỗi chụp ảnh")
                    if valid():
                        self._ui_conv_off()
                        self.ui_q.put(("badge", ("Lỗi chụp ảnh, kiểm tra camera", C_ROSE)))
                    return
                finally:
                    try:
                        with lock:
                            self._pause_wait = None
                            if resume and valid():
                                try:
                                    resume_failed = self.send_cmd("CONV_ON") is False
                                except (RuntimeError, OSError, ValueError, TypeError, AttributeError):
                                    _LOG.exception("Lỗi gửi lệnh chạy lại")
                                    resume_failed = True
                    finally:
                        self._micro_stop_active = False
                        if ctx is not None:
                            ctx.release()
                if resume_failed:
                    if valid():
                        self._ui_conv_off()
                        self.ui_q.put(("badge", ("Không gửi được lệnh chạy lại, kiểm tra ESP32", C_ROSE)))
                    return
            else:
                try:
                    if hasattr(self, "_capture_sharpest_frame_with_ts"):
                        frame, fid, fts = self._capture_sharpest_frame_with_ts()
                    else:
                        frame, fid = self._get_frame()
                        fts = float(getattr(self, "latest_frame_ts", 0.0) or 0.0)
                except (RuntimeError, OSError, ValueError, TypeError, cv2.error, AttributeError, KeyError):
                    _LOG.exception("Lỗi chụp ảnh")
                    if from_esp and valid():
                        self._ui_conv_off()
                        self.ui_q.put(("badge", ("Lỗi chụp ảnh, kiểm tra camera", C_ROSE)))
                    return
            t_cap = time.monotonic()
            if valid() and from_esp and (frame is None or camera_session != getattr(self, "_cam_open_seq", 0)):
                self._ui_conv_off()
                self.ui_q.put(("badge", ("Camera đã ngắt hoặc đổi nguồn, đặt lại sách", C_ROSE)))
                return
            with lock:
                if not valid():
                    return
                cb = ClassificationPipelineMixin._maybe_submit_parallel_cloud(self, frame, fts, captured_at=t_cap, mode_snap=cap_snap)
                snaps_map = self.__dict__.setdefault("_trigger_mode_snaps", {})
                snaps_map[(float(now or 0.0), float(t_cap or 0.0), int(fid or 0))] = cap_snap
                if len(snaps_map) > 64:
                    oldest_k = next(iter(snaps_map))
                    snaps_map.pop(oldest_k, None)
                self.trigger_q.put((now, frame, fid, fts, from_esp, cb, t_cap))
                self._pending_captures.pop(cancel, None)

        with lock:
            if not valid():
                return
            if not hasattr(self, "_capture_q"):
                self._capture_q = queue.Queue()
                self._pending_captures = {}
                self._capture_thread = threading.Thread(target=_capture_worker, args=(self,),
                                                        name="BookSortCapture", daemon=True)
                self._capture_thread.start()
            self._pending_captures[cancel] = from_esp
            self._capture_q.put((cancel, deadline, _capture_and_push, from_esp))

    def _ai_worker(self):
        while not getattr(self, "_closing", False):
            item = self.trigger_q.get()
            if item is None:
                break
            from_esp = False
            cloud_bundle = None
            pre_fts = 0.0
            pre_captured_at = 0.0
            trigger_ts = 0.0
            cap_snap = None
            if isinstance(item, tuple) and len(item) >= 7:
                trigger_ts, pre_frame, pre_fid, pre_fts, from_esp, cloud_bundle, pre_captured_at = item[:7]
                trigger_ts = float(trigger_ts or 0.0)
                pre_fid = int(pre_fid or 0)
                pre_fts = float(pre_fts or 0.0)
                pre_captured_at = float(pre_captured_at or 0.0)
                snaps_map = getattr(self, "_trigger_mode_snaps", None)
                if isinstance(snaps_map, dict):
                    t_lock = getattr(self, "_pending_timers_lock", None)
                    with t_lock if t_lock is not None else nullcontext():
                        cap_snap = snaps_map.pop((trigger_ts, pre_captured_at, pre_fid), None)
            elif isinstance(item, tuple) and len(item) >= 6:
                trigger_ts, pre_frame, pre_fid, pre_fts, from_esp, cloud_bundle = item[:6]
                trigger_ts = float(trigger_ts or 0.0)
                pre_fid = int(pre_fid or 0)
                pre_fts = float(pre_fts or 0.0)
            elif isinstance(item, tuple) and len(item) >= 3:
                trigger_ts = float(item[0] or 0.0)
                _, pre_frame, pre_fid = item[0], item[1], int(item[2] or 0)
            else:
                t_trig = float(item)
                trigger_ts = t_trig
                # Hỗ trợ tương thích ngược khi đẩy timestamp thô vào trigger_q
                while not self.trigger_q.empty():
                    raw_nxt = self.trigger_q.get_nowait()
                    if raw_nxt is None or isinstance(raw_nxt, tuple):
                        self.trigger_q.put(raw_nxt)
                        break
                    nxt = float(raw_nxt)
                    if (nxt - t_trig) < 0.30:
                        t_trig = nxt
                    else:
                        self.trigger_q.put(nxt)
                        break
                if self.capture_delay_ms > 0:
                    rem_delay = (self.capture_delay_ms / 1000.0) - max(0.0, time.monotonic() - t_trig)
                    if rem_delay > 0:
                        time.sleep(rem_delay)
                pre_frame, pre_fid = None, 0
            self._active_ai_session = getattr(self, "_capture_session_id", 0)
            if trigger_ts and trigger_ts <= getattr(self, "_discard_before", 0.0):
                self._active_ai_session = None
                if isinstance(cloud_bundle, tuple) and cloud_bundle and hasattr(cloud_bundle[0], "cancel"):
                    cloud_bundle[0].cancel()
                continue
            self._turn_cmd_sent = False
            try:
                if cap_snap is not None:
                    self._process_book(
                        pre_frame=pre_frame,
                        pre_fid=pre_fid,
                        pre_frame_ts=pre_fts,
                        from_esp=from_esp,
                        cloud_bundle=cloud_bundle,
                        pre_captured_at=pre_captured_at,
                        trigger_ts=trigger_ts,
                        mode_snap=cap_snap,
                    )
                else:
                    self._process_book(
                        pre_frame=pre_frame,
                        pre_fid=pre_fid,
                        pre_frame_ts=pre_fts,
                        from_esp=from_esp,
                        cloud_bundle=cloud_bundle,
                        pre_captured_at=pre_captured_at,
                        trigger_ts=trigger_ts,
                    )
            except (RuntimeError, OSError, ValueError, TypeError, cv2.error, AttributeError, KeyError, LookupError) as e:
                self.log_ai(f"Lỗi xử lý: {e}")
                if not getattr(self, "_turn_cmd_sent", False):
                    self.send_cmd(self.default_bin)
                    self._turn_cmd_sent = True

            finally:
                self._active_ai_session = None

    def _extract_roi_crop(self, frame, custom_roi=None):
        """Cắt vùng ROI thống nhất (khóa chặt trong Vùng Quét Trạm 1 nếu bật) cho cả OCR lẫn Cache."""
        if frame is None or getattr(frame, "size", 0) == 0:
            return None, None
        sz = getattr(self, "scan_zone", "full")
        zf = float(getattr(self, "scan_zone_frac", 0.52))
        zx, zy, zw, zh = core.get_scan_zone_rect(frame, sz, zf)
        if custom_roi and len(custom_roi) == 4 and custom_roi[2] >= 80 and custom_roi[3] >= 80:
            rx, ry, rw, rh = [int(v) for v in custom_roi]
            ix0, iy0 = max(zx, rx), max(zy, ry)
            ix1, iy1 = min(zx + zw, rx + rw), min(zy + zh, ry + rh)
            iw, ih = ix1 - ix0, iy1 - iy0
            # Bỏ qua tracked box cũ bị lệch vùng Trạm 1, quá nhỏ hoặc quá dẹt -> cho locate_book tự bắt lại trên khung vừa chụp
            valid_roi = (
                iw >= max(80, int(zw * 0.16))
                and ih >= max(80, int(zh * 0.16))
                and (iw * ih) >= 0.03 * (zw * zh)
                and max(iw / max(1, ih), ih / max(1, iw)) <= 4.2
            )
            if valid_roi:
                # Mở rộng biên ROI (+12% ngang, +18% dọc) nhưng luôn khóa chặt trong Vùng Quét Trạm 1
                pad_x = max(core.ROI_PAD, int(rw * 0.12))
                pad_y = max(core.ROI_PAD, int(rh * 0.18))
                x0, y0 = max(zx, rx - pad_x), max(zy, ry - pad_y)
                x1, y1 = min(zx + zw, rx + rw + pad_x), min(zy + zh, ry + rh + pad_y)
                if x1 > x0 and y1 > y0:
                    crop = frame[y0:y1, x0:x1]
                    return custom_roi, crop
        box, _, crop = core.locate_book(
            frame,
            roi_mode=getattr(self, "roi_mode", "auto"),
            scan_zone=sz,
            zone_frac=zf,
            bg_ref=getattr(self, "_bg_ref_frame", None),
        )
        return box, crop

    def _ocr_one(self, frame, custom_roi=None, fast_single_pass=None, budget_override=None, skip_angles=None, mode: str = None):
        mk_now, rules_snap, _, _ = _resolve_job_ctx(self, mode=mode)
        ocr_reader = reader_for_mode(self.reader, mk_now, getattr(self, "ai_engine", None))
        H, W = frame.shape[:2]
        sz = getattr(self, "scan_zone", "full")
        zf = float(getattr(self, "scan_zone_frac", 0.52))
        zx, zy, zw, zh = core.get_scan_zone_rect(frame, sz, zf)
        zone_frame = frame[zy:zy + zh, zx:zx + zw] if sz in ("bottom", "top", "left", "right") else frame
        box, crop = self._extract_roi_crop(frame, custom_roi=custom_roi)
        if crop is None or crop.size == 0:
            rep = core.dbglog.report_ai_error("ERR_AI_OCR_ROI_EMPTY", detail=f"Khung {W}x{H}", frame=f"{W}x{H}")
            self.log_ai(rep["formatted"])
            return {"text": "", "conf": 0.0, "crop": None, "box": box}

        is_hybrid = (getattr(self, "ai_engine", "hybrid") == "hybrid")
        if is_hybrid:
            try:
                gray_z = cv2.cvtColor(zone_frame, cv2.COLOR_BGR2GRAY) if zone_frame.ndim == 3 else zone_frame
                lap_var = float(cv2.Laplacian(gray_z, cv2.CV_64F).var())
                if 0.5 < lap_var < 62.0:
                    return {"text": "", "conf": 0.0, "crop": zone_frame, "box": box, "debug_code": "SKIP_BLUR_HYBRID"}
            except (cv2.error, ValueError, TypeError, AttributeError):
                _LOG.debug("Bỏ qua lỗi (%s:604)", __name__, exc_info=True)

        use_sp = is_hybrid if fast_single_pass is None else bool(fast_single_pass)
        budget_sec = float(budget_override) if budget_override is not None else (0.48 if use_sp else 2.0)
        job_dl = _get_active_job_deadline(self)
        if job_dl is not None:
            rem_dl = job_dl - time.perf_counter()
            if rem_dl <= 0.05:
                return {"text": "", "layout_title": "", "conf": 0.0, "crop": crop, "box": box, "debug_code": "SKIP_BOOK_BUDGET", "angle_used": 0, "angles_tried": []}
            budget_sec = min(budget_sec, max(0.15, rem_dl))
        pref_angle = int(getattr(self, "_preferred_ocr_angle", 0) or 0)
        ocr_kwargs = {
            "mode_key": mk_now,
            "full_frame": zone_frame,
            "max_sec": budget_sec,
            "preferred_angle": pref_angle,
            "custom_rules": rules_snap,
            "single_pass_only": use_sp,
        }
        if skip_angles:
            ocr_kwargs["skip_angles"] = skip_angles
        try:
            ocr_res = _timed_read(self, core.ocr_book_crop, ocr_reader, crop, **ocr_kwargs)
        except TypeError:
            try:
                ocr_res = _timed_read(self, core.ocr_book_crop,
                    ocr_reader, crop, mode_key=mk_now, full_frame=zone_frame,
                    max_sec=budget_sec, preferred_angle=pref_angle,
                    custom_rules=rules_snap, single_pass_only=use_sp,
                )
            except TypeError:
                ocr_res = _timed_read(self, core.ocr_book_crop,
                    ocr_reader, crop, mode_key=mk_now, full_frame=zone_frame,
                    max_sec=budget_sec, preferred_angle=pref_angle,
                )
        used_ang = ocr_res.get("angle_used")
        used_txt = str(ocr_res.get("text") or "").strip()
        if used_ang in (0, 90, 180, 270) and used_txt:
            if core.fast_rule_2servo(used_txt, mk_now, custom_rules=rules_snap) is not None or (
                float(ocr_res.get("conf", 0.0)) >= 0.60 and core.count_alpha_chars(used_txt) >= 5
            ):
                new_ang = int(used_ang)
                if new_ang != pref_angle:
                    self._preferred_ocr_angle = new_ang
                    try:
                        cfg_lock = getattr(self, "_config_lock", None)
                        with cfg_lock if cfg_lock is not None else nullcontext():
                            if isinstance(getattr(self, "config", None), dict):
                                self.config["preferred_ocr_angle"] = new_ang
                            gv.save_app_config(core.CONFIG_FILE, {"preferred_ocr_angle": new_ang})
                            if hasattr(self, "_read_config_mtime"):
                                self._config_mtime = self._read_config_mtime()
                    except (OSError, ValueError, TypeError, RuntimeError, AttributeError) as e:
                        core.dbglog.log_debug_error("ERR_CFG_SAVE", "Lưu góc OCR ưa thích thất bại", level="WARNING", err=e)
        if ocr_res.get("used_full_fallback"):
            self.log_ai("[ROI Fallback] Vùng cắt ROI yếu/rỗng -> Đã tự động quét lại vùng Trạm 1")
        if ocr_res.get("debug_msg"):
            self.log_ai(ocr_res["debug_msg"])
        used_crop = zone_frame if ocr_res.get("used_full_fallback") else crop
        return {
            "text": ocr_res["text"],
            "layout_title": (ocr_res.get("layout") or {}).get("title", ""),
            "conf": ocr_res["conf"],
            "crop": used_crop,
            "box": box,
            "debug_code": ocr_res.get("debug_code", "OK"),
            "angle_used": ocr_res.get("angle_used", 0),
            "angles_tried": list(ocr_res.get("angles_tried") or []),
        }

    def _store_lookup(self, text: str, mode: str = None):
        store = getattr(self, "store", None)
        if store is None or not hasattr(store, "lookup"):
            return None
        mk, _, _, _ = _resolve_job_ctx(self, mode=mode)
        try:
            return store.lookup(text, mode_key=mk)
        except TypeError:
            return store.lookup(text)

    def _classify(self, text, layout_title: str = "", mode: str = None):
        if not text:
            return self.default_bin, "Không có chữ", ""
        mk, rules, subj_rules, cls_rules_base = _resolve_job_ctx(self, mode=mode)
        cls_rules = _effective_class_rules(self, base_rules=cls_rules_base) or copy.deepcopy(
            getattr(core, "DEFAULT_CLASS_QUOTA_RULES", {})
        )
        if mk == "mode5":
            rule_m5 = core.fast_rule_2servo(text, "mode5", subject_rules=subj_rules)
            if rule_m5:
                return rule_m5[0], "Fast-Rule", rule_m5[1]
        elif mk == "mode6":
            rule_m6 = core.fast_rule_2servo(text, "mode6", class_rules=cls_rules)
            if rule_m6:
                return rule_m6[0], "Fast-Rule", rule_m6[1]

        hit = ClassificationPipelineMixin._store_lookup(self, text, mode=mk)
        if not hit and layout_title and layout_title != text:
            hit = ClassificationPipelineMixin._store_lookup(self, layout_title, mode=mk)
        if hit:
            return hit[0], f"Bộ nhớ ({hit[1]:.0%})", ""

        # Mode 3: ưu tiên kiểm tra luật giá tiền in trực tiếp trên bìa (0ms offline) và luật chạy ngược / đi lùi nếu có
        if mk == "mode3":
            price_hit = blookup.evaluate_mode3_with_metadata(text, None, rules)
            if price_hit and price_hit[1].startswith("Giá "):
                return price_hit[0], "Luật giá bìa", price_hit[1]
            wants_rev, rev_kws = ClassificationPipelineMixin._mode3_extra_reject_intent(self, mode=mk)
            if wants_rev and rev_kws and ClassificationPipelineMixin._match_mode3_reject_targets(text, rev_kws):
                return "REJECT", "Mode 3 Reject", "Đi lùi / chạy ngược theo quy tắc Mode 3"

        rule = core.fast_rule_2servo(
            text, mk,
            custom_rules=rules if mk == "mode3" else None,
            subject_rules=subj_rules if mk == "mode5" else None,
            class_rules=cls_rules if mk == "mode6" else None,
        )
        if rule:
            return rule[0], "Fast-Rule", rule[1]

        # Mode 3 nâng cao: Chỉ tra cứu web đồng bộ khi quy tắc cần siêu dữ liệu NXB/giá/tác giả/thể loại
        if mk == "mode3" and self.config.get("web_lookup", True):
            _, needs_web = ClassificationPipelineMixin._mode3_needs_web_meta(self, mode=mk)
            if needs_web:
                meta = blookup.lookup_book_metadata(
                    text,
                    google_books_api_key=self.google_books_api_key,
                    cache=self.book_cache,
                    timeout=1.2,
                )
                if meta.get("found"):
                    badge = "PPDVN" if meta.get("ppdvn_verified") else "Google Books"
                    pub_s = f" | {meta['publisher']}" if meta.get("publisher") else ""
                    isbn_s = f" | ISBN {meta['isbn']}" if meta.get("isbn") else ""
                    self.log_ai(f"[{badge}] {meta.get('title', '')[:55]}{pub_s}{isbn_s}")
                    m3_hit = blookup.evaluate_mode3_with_metadata(text, meta, rules)
                    if m3_hit:
                        return m3_hit[0], f"Tra cứu ({badge})", m3_hit[1]

        if hasattr(blookup, "lookup_offline_catalog"):
            off_meta = blookup.lookup_offline_catalog(text, cache=getattr(self, "book_cache", None))
            if off_meta.get("found"):
                if mk == "mode3":
                    m3_off = blookup.evaluate_mode3_with_metadata(text, off_meta, rules)
                    if m3_off:
                        return m3_off[0], "Tra cứu offline", m3_off[1]
                else:
                    enriched_txt = " ".join(
                        p for p in (
                            text,
                            off_meta.get("title", ""),
                            " ".join(off_meta.get("categories") or []),
                            off_meta.get("publisher", ""),
                        )
                        if p
                    )
                    r_off = core.fast_rule_2servo(
                        enriched_txt, mk,
                        subject_rules=subj_rules if mk == "mode5" else None,
                        class_rules=cls_rules if mk == "mode6" else None,
                    )
                    if r_off:
                        return r_off[0], "Danh mục offline", str(off_meta.get("title") or r_off[1])

        ml = self.ml.predict(text)
        if ml and ml[1] >= 0.65:
            return ml[0], f"ML ({ml[1]:.0%})", ""

        has_cloud = self._has_cloud_key() if hasattr(self, "_has_cloud_key") else bool(getattr(self, "gemini_api_key", "") or getattr(self, "openrouter_api_key", ""))
        cloud_ready = has_cloud and not (hasattr(self, "_is_gemini_circuit_open") and self._is_gemini_circuit_open())
        if (
            getattr(self, "enable_local_llm", False)
            and hasattr(core, "classify_with_local_llm")
            and mk in ("mode2", "mode3", "mode5", "mode6")
            and (getattr(self, "ai_engine", "hybrid") == "fast" or not cloud_ready)
        ):
            m_name = getattr(self, "local_llm_model", getattr(core, "DEFAULT_LOCAL_LLM_MODEL", "qwen2.5:0.5b"))
            llm_cr = cls_rules if mk == "mode6" else (subj_rules if mk == "mode5" else rules)
            llm_hit = core.classify_with_local_llm(text, mk, custom_rules=llm_cr, model=m_name)
            if llm_hit:
                if mk == "mode6" and hasattr(core, "evaluate_mode6_decision"):
                    chk_m6 = core.evaluate_mode6_decision(subject="", grade="", raw_text=text, class_rules=cls_rules)
                    if chk_m6:
                        return chk_m6[0], f"Local LLM ({m_name}) + Mode 6", chk_m6[1]
                return llm_hit[0], f"Local LLM ({m_name})", llm_hit[1]
        if mk == "mode3" and ClassificationPipelineMixin._should_mode3_reject_other(self, self.default_bin, text, text, mode=mk):
            return "REJECT", "Mode 3 Reject", "Ngoài 3 ngăn → Đi lùi"
        return self.default_bin, "Mặc định", ""

    def _is_gemini_circuit_open(self) -> bool:
        lock = getattr(self, "_state_lock", None)
        if lock is not None:
            with lock:
                until = float(getattr(self, "_gemini_cooldown_until", 0.0))
        else:
            until = float(getattr(self, "_gemini_cooldown_until", 0.0))
        return time.monotonic() < until

    def _record_gemini_outcome(self, ok: bool, err: str = ""):
        lock = getattr(self, "_state_lock", None)
        if ok:
            if lock is not None:
                with lock:
                    was_bad = getattr(self, "_gemini_fail_streak", 0) > 0
                    self._gemini_fail_streak = 0
                    self._gemini_cooldown_until = 0.0
            else:
                was_bad = getattr(self, "_gemini_fail_streak", 0) > 0
                self._gemini_fail_streak = 0
                self._gemini_cooldown_until = 0.0
            if was_bad:
                self.log_ai("[OK] Kết nối Gemini Cloud đã phục hồi ổn định")
            return
        if lock is not None:
            with lock:
                streak = int(getattr(self, "_gemini_fail_streak", 0)) + 1
                self._gemini_fail_streak = streak
                thresh = int(getattr(self, "_gemini_fail_threshold", 2))
                cool = float(getattr(self, "_gemini_cooldown_sec", 60.0))
                tripped = streak >= thresh
                if tripped:
                    self._gemini_cooldown_until = time.monotonic() + cool
        else:
            streak = int(getattr(self, "_gemini_fail_streak", 0)) + 1
            self._gemini_fail_streak = streak
            thresh = int(getattr(self, "_gemini_fail_threshold", 2))
            cool = float(getattr(self, "_gemini_cooldown_sec", 60.0))
            tripped = streak >= thresh
            if tripped:
                self._gemini_cooldown_until = time.monotonic() + cool
        if tripped:
            dbg = core.dbglog.log_debug_error(
                "ERR_NET_OFFLINE_FALLBACK",
                f"Gemini lỗi {streak} lần liên tiếp -> Tự chuyển Offline EasyOCR trong {int(cool)}s để băng tải không bị khựng",
                level="WARNING",
                last_err=str(err)[:60],
            )
            self.log_ai(dbg)
            if hasattr(self, "ui_q"):
                self.ui_q.put(("ai_pill", (f"Offline tạm ({int(cool)}s)", C_AMBER)))

    def _rules_signature(self, mode: str = None) -> str:
        mk, rules, sr, _ = _resolve_job_ctx(self, mode=mode)
        if mk == "mode5":
            return "|".join(f"{k}={sr.get(k, '')}" for k in sorted(sr.keys())) if isinstance(sr, dict) else ""
        if not isinstance(rules, dict):
            return ""
        return "|".join(f"{k}={rules.get(k, '')}" for k in sorted(rules.keys()))

    def _get_vision_cache_lock(self):
        lk = getattr(self, "_vision_cache_lock", None)
        if lk is None:
            lk = threading.Lock()
            self._vision_cache_lock = lk
        return lk

    def _lookup_vision_cache(self, frame, custom_roi=None, mode: str = None):
        """Kiểm tra bộ nhớ đệm pHash theo phiên (<10ms) để nhận diện tức thì sách trùng lặp trên băng tải."""
        if not getattr(self, "enable_phash_cache", False):
            return None
        if frame is None or getattr(frame, "size", 0) == 0:
            return None
        try:
            _, crop = self._extract_roi_crop(frame, custom_roi=custom_roi)
            if crop is None or getattr(crop, "size", 0) == 0 or float(np.std(crop)) < 12.0:
                return None
            ph = bcc.compute_cover_phash_from_array(crop)
            if not ph:
                return None
            mk, _, _, _ = _resolve_job_ctx(self, mode=mode)
            now = time.time()
            ttl = float(getattr(self, "_vision_cache_ttl", 3600.0))
            rsig = ClassificationPipelineMixin._rules_signature(self, mode=mk) if mk in ("mode3", "mode5") else ""
            with ClassificationPipelineMixin._get_vision_cache_lock(self):
                cache = getattr(self, "_vision_cache", None)
                if not cache:
                    return None
                for idx in range(len(cache) - 1, -1, -1):
                    entry = cache[idx]
                    if now - entry.get("ts", 0.0) > ttl:
                        cache.pop(idx)
                        continue
                    if entry.get("mode_key") != mk or entry.get("rules_sig", "") != rsig:
                        continue
                    if bcc.phash_distance(ph, entry.get("phash", "")) <= 6:
                        # Đưa mục vừa trúng lên cuối danh sách (LRU)
                        cache.append(cache.pop(idx))
                        return dict(entry), crop
        except (cv2.error, ValueError, TypeError, AttributeError, KeyError):
            return None
        return None

    def _store_vision_cache(self, crop, route: str, text: str, note: str, conf: float, mode: str = None):
        """Lưu kết quả nhận diện tin cậy vào bộ nhớ đệm pHash theo phiên."""
        if not getattr(self, "enable_phash_cache", False):
            return
        if crop is None or getattr(crop, "size", 0) == 0 or gv.is_generic_book_label(text):
            return
        try:
            if float(np.std(crop)) < 12.0:
                return
            ph = bcc.compute_cover_phash_from_array(crop)
            if not ph:
                return
            mk, _, _, _ = _resolve_job_ctx(self, mode=mode)
            rsig = ClassificationPipelineMixin._rules_signature(self, mode=mk) if mk in ("mode3", "mode5") else ""
            with ClassificationPipelineMixin._get_vision_cache_lock(self):
                cache = getattr(self, "_vision_cache", None)
                if cache is None:
                    cache = []
                    self._vision_cache = cache
                # Cập nhật nếu đã tồn tại phash rất gần
                for idx, entry in enumerate(cache):
                    if entry.get("mode_key") == mk and entry.get("rules_sig", "") == rsig:
                        if bcc.phash_distance(ph, entry.get("phash", "")) <= 4:
                            cache.pop(idx)
                            break
                cache.append({
                    "phash": ph,
                    "mode_key": mk,
                    "rules_sig": rsig,
                    "route": route,
                    "text": text,
                    "note": note,
                    "conf": float(conf or 0.0),
                    "ts": time.time(),
                })
                max_items = int(getattr(self, "_vision_cache_max", 128))
                while len(cache) > max_items:
                    cache.pop(0)
        except (cv2.error, ValueError, TypeError, AttributeError, KeyError):
            _LOG.debug("Bỏ qua lỗi (%s:925)", __name__, exc_info=True)

    def _mode3_extra_stop_intent(self, mode: str = None) -> tuple[bool, bool]:
        """Phân tích ghi chú thêm Mode 3 để biết có yêu cầu DỪNG BĂNG TẢI cho sách ngoài 3 ngăn / vật lạ hay không."""
        mk, rules, _, _ = _resolve_job_ctx(self, mode=mode)
        if mk != "mode3":
            return False, False
        ep = core.normalize(str((rules or {}).get("extra_prompt") or ""))
        wants_stop = any(k in ep for k in ("dung bang tai", "cho dung", "dung lai", "stop", "conv_off"))
        if not wants_stop:
            return False, False
        stop_other = any(k in ep for k in ("cuon khac", "sach khac", "loai khac", "ngoai", "con lai", "khong thuoc"))
        stop_non_book = any(k in ep for k in ("khong phai", "vat la", "vat khong", "do vat", "khong la sach"))
        return stop_other, stop_non_book

    _MODE3_REV_VERBS = (
        "di lui", "chay lui", "lui lai", "lui ve", "cho lui",
        "chay nguoc", "dao nguoc", "nguoc ve", "day nguoc", "quay nguoc", "tra ve", "loai bo", "day ra", "reject",
    )

    def _mode3_extra_reject_intent(self, mode: str = None) -> tuple[bool, list[str]]:
        """Phân tích ghi chú thêm Mode 3 để biết có yêu cầu ĐI LÙI / CHẠY NGƯỢC (REJECT) cho loại sách hoặc lớp cụ thể không."""
        mk, rules, _, _ = _resolve_job_ctx(self, mode=mode)
        if mk != "mode3":
            return False, []
        ep = core.normalize(str((rules or {}).get("extra_prompt") or ""))
        if not any(k in ep for k in ClassificationPipelineMixin._MODE3_REV_VERBS):
            return False, []
        clauses = [c.strip() for c in re.split(r"[;.\n]+", ep) if c.strip()] or [ep]
        targets = set()
        generic_skip = {"ngoai 3 ngan", "ngoai ba ngan", "cac cuon khac", "cuon khac", "sach khac", "lop khac", "loai khac", "con lai", "khong thuoc", "vat la", "vat khong phai sach", "khong phai sach", "bang tai"}
        for seg in clauses:
            if not any(v in seg for v in ClassificationPipelineMixin._MODE3_REV_VERBS):
                continue
            m_before = re.split(r"\b(?:thi|se|hay|cho bang tai|bang tai|cho|de|bi)\b", seg)
            head = m_before[0].strip() if m_before else ""
            if head and not any(v in head for v in ClassificationPipelineMixin._MODE3_REV_VERBS):
                obj_part = head
            else:
                m_after = re.search(r"\b(?:neu la|neu gap|neu|gap|voi|doi voi|la)\b(.*)$", seg)
                obj_part = m_after.group(1).strip() if m_after else seg
                for rv in ClassificationPipelineMixin._MODE3_REV_VERBS:
                    obj_part = obj_part.replace(rv, " ")
            for part in re.split(r"[,;•()\n/&+|–-]|\bva\b|\bhoac\b", obj_part):
                cl = re.sub(r"^(?:neu|la|gap|cac|nhung|loai|cuon|sach|voi|doi voi)\s+", "", part.strip()).strip()
                cl = re.sub(r"^(?:neu|la|gap|cac|nhung|loai|cuon|sach|voi|doi voi)\s+", "", cl).strip()
                if not cl or len(cl) < 3 or cl in generic_skip:
                    continue
                targets.add(cl)
                for syn_k, syn_list in core.SEMANTIC_SYNONYMS.items():
                    if syn_k in cl:
                        targets.add(syn_k)
                        targets.update(syn_list)
        return True, list(targets)

    @staticmethod
    def _match_mode3_reject_targets(text: str, rev_kws: list[str]) -> bool:
        if not text or not rev_kws:
            return False
        fixed = core.fix_ocr_typos(text)
        nt = core.normalize(fixed)
        ct = core.text_compact(nt)
        if any(core._has_kw(nt, ct, kw) for kw in rev_kws):
            return True
        book_gr = core._extract_grade(nt, ct) or (core._extract_other_grade(nt, ct) if hasattr(core, "_extract_other_grade") else None)
        if book_gr:
            for kw in rev_kws:
                m_rng = re.match(r"^(?:lop|khoi)\s*(\d{1,2})\s*(?:-|den|toi)\s*(\d{1,2})$", kw)
                if m_rng and int(m_rng.group(1)) <= int(book_gr) <= int(m_rng.group(2)):
                    return True
                m_single = re.match(r"^(?:lop|khoi)\s*(\d{1,2})$", kw)
                if m_single and m_single.group(1) == book_gr:
                    return True
        return False

    def _mode3_reject_other_intent(self, mode: str = None) -> bool:
        mk, rules, _, _ = _resolve_job_ctx(self, mode=mode)
        if mk != "mode3":
            return False
        ep = core.normalize(str((rules or {}).get("extra_prompt") or ""))
        wants_rev = any(k in ep for k in ClassificationPipelineMixin._MODE3_REV_VERBS)
        if not wants_rev:
            return False
        return any(k in ep for k in ("cuon khac", "sach khac", "lop khac", "loai khac", "ngoai", "con lai", "khong thuoc", "duoi lop 10"))

    def _mode3_needs_web_meta(self, mode: str = None) -> tuple[bool, bool]:
        """Kiểm tra quy tắc Mode 3 có cần tra cứu web (giá bìa, NXB, tác giả, thể loại ẩn) hay chỉ phân loại cục bộ 0ms."""
        _, rules, _, _ = _resolve_job_ctx(self, mode=mode)
        rules = rules or {}
        rules_blob = blookup._norm(
            " ".join(
                str(rules.get(k, ""))
                for k in ("bin1_name", "bin1_desc", "bin2_name", "bin2_desc", "bin3_name", "bin3_desc")
            )
        )
        has_price_rule = bool(re.search(r"(<|>|duoi|tren|nho hon|lon hon|cao hon|it hon|tro len|tro xuong|\d+\s*k\b|\d+[.,]\d{3})", rules_blob))
        meta_rule_kws = (
            "nxb", "nha xuat ban", "kim dong", "nha nam", "giao duc", "phu nu", "lao dong",
            "tac gia", "van hoc", "ky nang", "thieu nhi", "kinh doanh", "tam ly", "trinh tham", "manga",
            "isbn", "vnd",
        )
        short_meta_kws = ("tre", "gia", "dong", "tien")
        needs_web_meta = (
            has_price_rule
            or any(k in rules_blob for k in meta_rule_kws)
            or any(re.search(rf"\b{k}\b", rules_blob) for k in short_meta_kws)
        )
        return has_price_rule, needs_web_meta

    def _clear_pending_triggers(self, send_cancel: bool = True, reason: str = "") -> int:
        cleared_total = 0
        cleared_esp = 0
        lock = getattr(self, "_pending_timers_lock", None)
        timers = getattr(self, "_pending_timers", None)
        if lock is not None and timers is not None:
            with lock:
                pending = getattr(self, "_pending_captures", {})
                for event, is_esp in pending.items():
                    event.set()
                    cleared_total += 1
                    cleared_esp += int(is_esp)
                pending.clear()
                for tm in list(timers):
                    try:
                        tm.cancel()
                    except (AttributeError, RuntimeError):
                        _LOG.debug("Bỏ qua lỗi (%s:1036)", __name__, exc_info=True)
                    cleared_total += 1
                    if getattr(tm, "_from_esp", False):
                        cleared_esp += 1
                timers.clear()
                snaps_map = getattr(self, "_trigger_mode_snaps", None)
                if isinstance(snaps_map, dict):
                    snaps_map.clear()
        tq = getattr(self, "trigger_q", None)
        if tq is not None:
            while not tq.empty():
                try:
                    item = tq.get_nowait()
                except (queue.Empty, RuntimeError, AttributeError):
                    break
                if item is None:
                    tq.put(None)
                    break
                if isinstance(item, tuple) and len(item) >= 6 and item[5] is not None:
                    fut = item[5][0] if isinstance(item[5], tuple) else None
                    if fut is not None and hasattr(fut, "cancel"):
                        fut.cancel()
                cleared_total += 1
                if isinstance(item, tuple) and len(item) >= 5 and bool(item[4]):
                    cleared_esp += 1
        if send_cancel and cleared_esp > 0 and hasattr(self, "send_cmd"):
            for _ in range(cleared_esp):
                self.send_cmd("CANCEL")
        if cleared_total > 0:
            why = f" ({reason})" if reason else ""
            msg = f"[CẢNH BÁO] Đã hủy {cleared_total} cuốn đang chờ xử lý{why} — {cleared_total} cuốn cần đặt lại lên băng tải!"
            if hasattr(self, "log_ai"):
                self.log_ai(msg)
            ui_q = getattr(self, "ui_q", None)
            if ui_q is not None:
                ui_q.put(("badge", (f"CẢNH BÁO: {cleared_total} cuốn cần đặt lại lên băng tải", C_AMBER)))
        return cleared_total

    def _record_scan_history(self, scan: dict):
        """Ghi nhận kết quả quét với bộ đệm lịch sử giới hạn <= MAX_HISTORY_ITEMS và tổng O(1)."""
        job = _get_active_job_entry(self)
        mode = scan.get("mode_key", "mode1")
        bins = job[1].bins if job else core.MODES.get(mode, {}).get("bins", {})
        route = scan.get("bin", "")
        scan["bin_name"] = bins.get(route, (route,))[0]
        scan.setdefault("from_esp", bool(job and job[3]))
        scan["ocr_ms"] = round(job[4]) if job and job[4] else None
        lock = getattr(self, "scans_lock", None)
        max_h = int(getattr(self, "_history_max", MAX_HISTORY_ITEMS) or MAX_HISTORY_ITEMS)
        t_val = int(scan.get("t_cmd", 0) or 0)
        if lock is not None:
            with lock:
                self.last_scan = scan
                hist = getattr(self, "history", None)
                if hist is None:
                    hist = []
                    self.history = hist
                hist.append(scan)
                if len(hist) > max_h:
                    del hist[:-max_h]
                self._total_scans_count = int(getattr(self, "_total_scans_count", 0)) + 1
                self._total_cmd_ms_sum = int(getattr(self, "_total_cmd_ms_sum", 0)) + t_val
        else:
            self.last_scan = scan
            hist = getattr(self, "history", None)
            if hist is None:
                hist = []
                self.history = hist
            hist.append(scan)
            if len(hist) > max_h:
                del hist[:-max_h]
            self._total_scans_count = int(getattr(self, "_total_scans_count", 0)) + 1
            self._total_cmd_ms_sum = int(getattr(self, "_total_cmd_ms_sum", 0)) + t_val

    def _finalize_non_book_or_empty(self, kind: str, text: str, note: str, via: str, conf: float, t_ms: int, crop, from_esp: bool = False, is_book_rule: bool = False, mode: str = None):
        """Xử lý STOP (dừng băng tải Mode 3), REJECT (đảo ngược băng tải), hoặc EMPTY (bỏ qua, gửi CANCEL nếu từ ESP32)."""
        if (getattr(self, "_closing", False)
                or getattr(self, "_active_ai_session", None) not in (None, getattr(self, "_capture_session_id", 0))):
            return
        mk_now, _, _, _ = _resolve_job_ctx(self, mode=mode)
        if kind == "EMPTY":
            self._turn_cmd_sent = True
            if from_esp:
                self.send_cmd("CANCEL")
            self.scan_seq += 1
            scan = {
                "id": self.scan_seq,
                "text": text or "Băng tải trống",
                "bin": "EMPTY",
                "via": via,
                "note": note or "Băng tải trống",
                "conf": conf,
                "t_cmd": t_ms,
                "mode_key": mk_now,
            }
            ClassificationPipelineMixin._record_scan_history(self, scan)
            self.log_ai(f"[Trống] Băng tải trống ở Trạm 1 (bỏ qua, không đẩy FIFO) [{via}] ({t_ms}ms)")
            self._append_scan_log(scan, crop)
            _publish_scan(self, scan, crop)
            self.ui_q.put(("stats", None))
            return

        if kind == "REJECT" and ClassificationPipelineMixin._mode3_extra_stop_intent(self, mode=mk_now)[1]:
            kind = "STOP"

        if kind == "STOP":
            self._reject_block_until = time.monotonic() + 1.5
            self.send_cmd("CONV_OFF")
            self._turn_cmd_sent = True
            self.send_cmd("BEEP")
            ClassificationPipelineMixin._clear_pending_triggers(self, send_cancel=True, reason="Dừng Mode 3")
            if hasattr(self, "_play_pc_alarm"):
                self._play_pc_alarm("stop")
            self.log_ai(f"[Mode 3 Dừng băng tải] {text or note or 'Ngoài quy tắc'} → CONV_OFF (không đẩy FIFO) [{via}] ({t_ms}ms)")
            self.scan_seq += 1
            scan = {
                "id": self.scan_seq,
                "text": text or "Dừng băng tải (Mode 3)",
                "bin": "STOP",
                "via": via,
                "note": note or "Dừng theo quy tắc Mode 3",
                "conf": conf,
                "t_cmd": t_ms,
                "mode_key": mk_now,
            }
            ClassificationPipelineMixin._record_scan_history(self, scan)
            self._append_scan_log(scan, crop)
            _publish_scan(self, scan, crop)
            self.ui_q.put(("stats", None))
            return

        if is_book_rule or getattr(self, "auto_reject_non_book", True):
            rej_s = max(1.0, float(getattr(self, "reject_rev_ms", 3000) or 3000) / 1000.0)
            with getattr(self, "_pending_timers_lock", nullcontext()):
                self._reject_block_until = time.monotonic() + rej_s + 2.5
            self._last_reject_is_book_rule = bool(is_book_rule)
            self.send_cmd("REJECT_REV")
            self._turn_cmd_sent = True
            ClassificationPipelineMixin._clear_pending_triggers(self, send_cancel=True, reason="Đi lùi theo quy tắc" if is_book_rule else "Loại vật lạ")
            out_bin = "REJECT"
            if is_book_rule:
                self.log_ai(f"[Đảo ngược băng tải] Sách ngoài quy tắc ({text or note or 'ngoài 3 ngăn'}) → Đi lùi loại bỏ [{via}] ({t_ms}ms)")
            else:
                self.log_ai(f"[Vật lạ] Vật không phải sách ({text or note or 'vật lạ'}) → Đảo ngược băng tải loại bỏ [{via}] ({t_ms}ms)")
        else:
            out_bin = self.default_bin
            self.send_cmd(out_bin)
            self._turn_cmd_sent = True
            self.log_ai(f"[CẢNH BÁO] Vật không phải sách (đang tắt tự đảo ngược) → {out_bin} [{via}] ({t_ms}ms)")

        self.scan_seq += 1
        scan = {
            "id": self.scan_seq,
            "text": text or ("Sách ngoài quy tắc" if is_book_rule else "Vật không phải sách"),
            "bin": out_bin,
            "via": via,
            "note": note or ("Ngoài quy tắc → Đi lùi" if is_book_rule else "Không phải sách"),
            "conf": conf,
            "t_cmd": t_ms,
            "is_book_rule": bool(is_book_rule),
            "mode_key": mk_now,
        }
        ClassificationPipelineMixin._record_scan_history(self, scan)
        self._append_scan_log(scan, crop)
        _publish_scan(self, scan, crop)
        self.ui_q.put(("stats", None))

    def _classify_cloud_vision(
        self,
        frame,
        timeout: float,
        roi_mode: str,
        custom_roi,
        scan_zone: str,
        zone_frac: float,
        mode: str = None,
        rules_snap: dict = None,
        subj_rules_snap: dict = None,
        cls_rules_snap: dict = None,
    ) -> dict:
        """Gọi Cloud Vision ưu tiên theo cloud_provider (OpenRouter hoặc Google Gemini) và tự dự phòng chéo nếu có key."""
        mk_now, rules_now, subj_rules_ctx, cls_rules_base = _resolve_job_ctx(self, mode=mode)
        provider = str(getattr(self, "cloud_provider", "gemini") or "gemini").strip().lower()
        or_key = str(getattr(self, "openrouter_api_key", "") or "").strip()
        gem_key = str(getattr(self, "gemini_api_key", "") or "").strip()
        or_model = ClassificationPipelineMixin._effective_openrouter_model(self, mk_now)
        subj_rules = dict(
            (subj_rules_snap if subj_rules_snap is not None else subj_rules_ctx)
            or getattr(core, "DEFAULT_SUBJECT_RULES", {"bin1_subject": "Vật Lí", "bin2_subject": "Hóa Học"})
        )
        if cls_rules_snap is not None:
            cls_rules = copy.deepcopy(cls_rules_snap)
        else:
            cls_rules = copy.deepcopy(_effective_class_rules(self, base_rules=cls_rules_base))
        rules_copy = dict((rules_snap if rules_snap is not None else rules_now) or {})

        if provider == "openrouter" and or_key:
            or_timeout = min(float(getattr(self, "gemini_timeout", 10.0)), max(float(timeout), 6.5))
            res = gv.classify_image_with_openrouter(
                frame,
                api_key=or_key,
                mode_key=mk_now,
                custom_rules=rules_copy,
                model_name=or_model,
                timeout=or_timeout,
                roi_mode=roi_mode,
                custom_roi=custom_roi,
                default_bin=self.default_bin,
                scan_zone=scan_zone,
                zone_frac=zone_frac,
                subject_rules=subj_rules,
                class_rules=cls_rules,
            )
            if not res.get("ok") and gem_key:
                self.log_ai("[Dự phòng] OpenRouter lỗi -> Tự chuyển dự phòng sang Google Gemini...")
                res = gv.classify_image_with_gemini(
                    frame,
                    api_key=gem_key,
                    mode_key=mk_now,
                    custom_rules=rules_copy,
                    model_name=self.gemini_model,
                    timeout=min(float(timeout), 4.5),
                    roi_mode=roi_mode,
                    custom_roi=custom_roi,
                    default_bin=self.default_bin,
                    scan_zone=scan_zone,
                    zone_frac=zone_frac,
                    subject_rules=subj_rules,
                    class_rules=cls_rules,
                )
            return res

        res = gv.classify_image_with_gemini(
            frame,
            api_key=gem_key,
            mode_key=mk_now,
            custom_rules=rules_copy,
            model_name=self.gemini_model,
            timeout=timeout,
            roi_mode=roi_mode,
            custom_roi=custom_roi,
            default_bin=self.default_bin,
            scan_zone=scan_zone,
            zone_frac=zone_frac,
            subject_rules=subj_rules,
            class_rules=cls_rules,
        )
        if not res.get("ok") and or_key:
            self.log_ai("[Dự phòng] Google Gemini lỗi -> Tự chuyển dự phòng sang OpenRouter...")
            res = gv.classify_image_with_openrouter(
                frame,
                api_key=or_key,
                mode_key=mk_now,
                custom_rules=rules_copy,
                model_name=or_model,
                timeout=min(float(timeout), 4.5),
                roi_mode=roi_mode,
                custom_roi=custom_roi,
                default_bin=self.default_bin,
                scan_zone=scan_zone,
                zone_frac=zone_frac,
                subject_rules=subj_rules,
                class_rules=cls_rules,
            )
        return res

    def _should_mode3_stop_other(self, route: str, text: str, combined: str = "", mode: str = None) -> bool:
        """Kiểm tra luật Dừng băng tải (STOP) khi sách ở Mode 3 rơi vào Ngăn 3 (PASS) nhưng Ngăn 3 không phải 'khác/còn lại'."""
        mk_now, rules_now, _, _ = _resolve_job_ctx(self, mode=mode)
        if mk_now != "mode3" or route != "PASS":
            return False
        stop_other, _ = ClassificationPipelineMixin._mode3_extra_stop_intent(self, mode=mk_now)
        if not stop_other or gv.is_generic_book_label(text):
            return False
        rules_now = rules_now or {}
        b3_blob = core.normalize(
            f"{rules_now.get('bin3_name', '')} {rules_now.get('bin3_desc', '')}"
        )
        b3_is_generic = any(tok in b3_blob for tok in ("khac", "con lai", "mac dinh", "tat ca"))
        if not b3_blob or b3_is_generic:
            return False
        rule_chk = core.fast_rule_2servo((combined or text or "").strip(), "mode3", custom_rules=rules_now)
        return not (rule_chk and rule_chk[0] == "PASS")

    def _should_mode3_reject_other(self, route: str, text: str, combined: str = "", mode: str = None) -> bool:
        """Kiểm tra luật Đi lùi (REJECT) khi sách ở Mode 3 rơi vào Ngăn 3 (PASS) nhưng Ngăn 3 không phải 'khác/còn lại'."""
        mk_now, rules_now, _, _ = _resolve_job_ctx(self, mode=mode)
        if mk_now != "mode3" or route != "PASS":
            return False
        if not ClassificationPipelineMixin._mode3_reject_other_intent(self, mode=mk_now) or gv.is_generic_book_label(text):
            return False
        rules_now = rules_now or {}
        b3_blob = core.normalize(
            f"{rules_now.get('bin3_name', '')} {rules_now.get('bin3_desc', '')}"
        )
        b3_is_generic = any(tok in b3_blob for tok in ("khac", "con lai", "mac dinh", "tat ca"))
        if not b3_blob or b3_is_generic:
            return False
        rule_chk = core.fast_rule_2servo((combined or text or "").strip(), "mode3", custom_rules=rules_now)
        return not (rule_chk and rule_chk[0] == "PASS")

    def _refine_mode3_cloud_result(self, route: str, text: str, note: str, conf: float, via: str, mode: str = None) -> tuple[str, str, str]:
        """Đối chiếu lại kết quả Cloud Vision ở Mode 3 bằng luật giá bìa, ý định đi lùi/dừng, Danh mục SGK, Fast-Rule và Google Books/PPDVN."""
        mk_now, rules, _, _ = _resolve_job_ctx(self, mode=mode)
        if mk_now != "mode3" or route in ("REJECT", "EMPTY", "STOP"):
            return route, note, via

        rules = rules or {}
        combined = f"{text} {note}".strip()
        price_hit = blookup.evaluate_mode3_with_metadata(combined, None, rules)
        if price_hit and str(price_hit[1]).startswith("Giá "):
            return price_hit[0], price_hit[1], f"{via} + Luật giá"

        wants_rev, rev_kws = ClassificationPipelineMixin._mode3_extra_reject_intent(self, mode=mk_now)
        if wants_rev and rev_kws:
            note_norm = core.normalize(note or "").strip()
            note_is_story = note_norm in ("truyen", "tieu thuyet", "truyen tranh", "truyen ngan", "truyen dai")
            if ClassificationPipelineMixin._match_mode3_reject_targets(text, rev_kws) or note_is_story:
                self.log_ai(f"[Mode 3 Đi lùi] '{text}' → REJECT")
                return "REJECT", "Đi lùi / chạy ngược theo quy tắc Mode 3", f"{via} + Mode 3 Reject"

        m3_info = core.analyze_mode3_prompt(rules) if hasattr(core, "analyze_mode3_prompt") else {"needs_semantic_ai": False}
        semantic_ai = bool(m3_info.get("needs_semantic_ai"))

        has_price_rule, needs_web_meta = ClassificationPipelineMixin._mode3_needs_web_meta(self, mode=mk_now)
        uncertain = (route == self.default_bin) or (float(conf or 0.0) < 0.78) or has_price_rule

        if not semantic_ai and not gv.is_generic_book_label(text):
            # Luôn đối chiếu đệm cục bộ (0ms) ngay cả khi Cloud tự tin
            book_cache = getattr(self, "book_cache", None)
            if book_cache is not None:
                cached_meta = book_cache.get(text)
                if isinstance(cached_meta, dict) and cached_meta.get("found"):
                    m3_cached = blookup.evaluate_mode3_with_metadata(combined, cached_meta, rules)
                    if m3_cached:
                        return m3_cached[0], m3_cached[1], f"{via} + Tra cứu"

        # Đối chiếu Fast-Rule theo từ khóa & nhóm môn ngay cả khi Cloud tự tin (chặn ca AI gán nhầm Lý/Sử/Toán)
        if not semantic_ai and not has_price_rule:
            if text and not gv.is_generic_book_label(text):
                rule_txt = core.fast_rule_2servo(text, "mode3", custom_rules=rules)
                if rule_txt and rule_txt[0] != route:
                    self.log_ai(f"[Mode 3 Fast-Rule] '{text}' ({route}→{rule_txt[0]}: {rule_txt[1]})")
                    return rule_txt[0], rule_txt[1], f"{via} + Fast-Rule"
            if (route == self.default_bin or float(conf or 0.0) < 0.78) and combined:
                rule_comb = core.fast_rule_2servo(combined, "mode3", custom_rules=rules)
                if rule_comb and rule_comb[0] != route:
                    self.log_ai(f"[Mode 3 Fast-Rule] '{text}' → {rule_comb[0]} ({rule_comb[1]})")
                    return rule_comb[0], rule_comb[1], f"{via} + Fast-Rule"

        if not semantic_ai and not has_price_rule:
            if ClassificationPipelineMixin._should_mode3_stop_other(self, route, text, combined, mode=mk_now):
                return "STOP", "Ngoài 3 ngăn → Dừng băng tải", f"{via} + Mode 3 Stop"
            if ClassificationPipelineMixin._should_mode3_reject_other(self, route, text, combined, mode=mk_now):
                return "REJECT", "Ngoài 3 ngăn → Đi lùi", f"{via} + Mode 3 Reject"

        if not semantic_ai and not gv.is_generic_book_label(text) and uncertain:
            if needs_web_meta and self.config.get("web_lookup", True):
                book_cache = getattr(self, "book_cache", None)
                meta = blookup.lookup_book_metadata(
                    text,
                    google_books_api_key=getattr(self, "google_books_api_key", ""),
                    cache=book_cache,
                    timeout=1.2,
                )
                if meta.get("found"):
                    m3_hit = blookup.evaluate_mode3_with_metadata(combined, meta, rules)
                    if m3_hit:
                        self.log_ai(f"[Mode 3 đối chiếu] '{text}' → {m3_hit[0]} ({m3_hit[1]})")
                        route, note, via = m3_hit[0], m3_hit[1], f"{via} + Tra cứu"

        if ClassificationPipelineMixin._should_mode3_stop_other(self, route, text, combined, mode=mk_now):
            return "STOP", "Ngoài 3 ngăn → Dừng băng tải", f"{via} + Mode 3 Stop"
        if ClassificationPipelineMixin._should_mode3_reject_other(self, route, text, combined, mode=mk_now):
            return "REJECT", "Ngoài 3 ngăn → Đi lùi", f"{via} + Mode 3 Reject"

        return route, note, via

    def _refine_mode1_cloud_result(self, route: str, text: str, grade: str = "", note: str = "", via: str = "", is_book: bool = True, mode: str = None) -> tuple[str, str, str]:
        """Bảo đảm Mode 1 nghiêm ngặt: Lớp 10->1R, Lớp 11->2R, Lớp 12->PASS, các lớp khác/truyện/Atlat->REJECT."""
        mk_now, _, _, _ = _resolve_job_ctx(self, mode=mode)
        if mk_now != "mode1" or not is_book or route in ("EMPTY", "STOP"):
            return route, note, via
        combined = " ".join(p for p in (text, grade) if p).strip()
        fixed = core.fix_ocr_typos(combined)
        norm = core.normalize(fixed)
        comp = core.text_compact(fixed)
        # Cùng lý do loại với luật cục bộ: Atlat/truyện/sách ngoài 10-12 không được cloud nâng thành 1R/2R/PASS
        if (
            core._is_non_book_document(norm, comp)
            or "atlat" in norm or "atlas" in norm
            or core._match_story_keywords(norm, comp)
        ):
            return "REJECT", note or "Sách ngoài lớp 10–12 → Đi lùi", f"{via} + Mode 1 Strict"
        gr_1012 = core._extract_grade(norm, comp)
        if gr_1012 == "10":
            return ("1R", note or "Lớp 10", f"{via} + Mode 1 Strict") if route != "1R" else (route, note, via)
        if gr_1012 == "11":
            return ("2R", note or "Lớp 11", f"{via} + Mode 1 Strict") if route != "2R" else (route, note, via)
        if gr_1012 == "12":
            return ("PASS", note or "Lớp 12", f"{via} + Mode 1 Strict") if route != "PASS" else (route, note, via)
        other_gr = core._extract_other_grade(norm, comp) if hasattr(core, "_extract_other_grade") else None
        if not other_gr:
            m_g = re.search(r"\b([1-9])\b", str(grade or "").strip())
            if m_g:
                other_gr = m_g.group(1)
        if other_gr:
            self.log_ai(f"[Mode 1 Nghiêm ngặt] '{text}' thuộc Lớp {other_gr} (ngoài 10–12) → REJECT (Đi lùi)")
            return "REJECT", f"Lớp {other_gr} (ngoài 10–12) → Đi lùi", f"{via} + Mode 1 Strict"
        if route == "PASS" and text and not gv.is_generic_book_label(text):
            self.log_ai(f"[Mode 1 Nghiêm ngặt] '{text}' không thuộc Lớp 12 → REJECT (Đi lùi)")
            return "REJECT", "Sách ngoài lớp 10–12 → Đi lùi", f"{via} + Mode 1 Strict"
        return route, (note or ("Ngoài lớp 10–12 → Đi lùi" if route == "REJECT" else "")), via

    def _refine_mode2_cloud_result(self, route: str, text: str, subject: str = "", note: str = "", via: str = "", is_book: bool = True, mode: str = None) -> tuple[str, str, str]:
        """Hậu kiểm kết quả Cloud Vision ở Mode 2 (Tự nhiên / Xã hội / Khác & Truyện)."""
        mk_now, _, _, _ = _resolve_job_ctx(self, mode=mode)
        if mk_now != "mode2" or not is_book or route in ("EMPTY", "STOP"):
            return route, note, via
        combined = " ".join(p for p in (text, subject) if p).strip()
        rule_hit = None
        if combined and (not gv.is_generic_book_label(text) or bool(str(subject or "").strip())):
            rule_hit = core.fast_rule_2servo(combined, "mode2")
        if rule_hit:
            if rule_hit[0] != route:
                self.log_ai(f"[Mode 2 hiệu chỉnh] Cloud '{text}' ({route}) → {rule_hit[0]} ({rule_hit[1]})")
                return rule_hit[0], (note or rule_hit[1]), f"{via} + Mode 2 Rule"
            if not note:
                return route, rule_hit[1], via
        if route == "REJECT":
            self.log_ai(f"[Mode 2 hiệu chỉnh] Sách '{text}' không đảo ngược ở Mode 2 → PASS")
            return "PASS", (note or "Khác & Truyện"), f"{via} + Mode 2 Rule"
        return route, note, via

    def _refine_mode4_cloud_result(self, route: str, text: str, grade: str = "", note: str = "", via: str = "", is_book: bool = True, mode: str = None) -> tuple[str, str, str]:
        """Hậu kiểm kết quả Cloud Vision ở Mode 4 (Kiểm kê toàn bộ sách: 10->1R, 11->2R, 12 & Khác->PASS)."""
        mk_now, _, _, _ = _resolve_job_ctx(self, mode=mode)
        if mk_now != "mode4" or not is_book or route in ("EMPTY", "STOP"):
            return route, note, via
        combined = " ".join(p for p in (text, grade) if p).strip()
        fixed = core.fix_ocr_typos(combined)
        norm = core.normalize(fixed)
        comp = core.text_compact(fixed)
        gr_1012 = core._extract_grade(norm, comp)
        if gr_1012 == "10":
            return ("1R", note or "Lớp 10", f"{via} + Mode 4 Rule") if route != "1R" else (route, note, via)
        if gr_1012 == "11":
            return ("2R", note or "Lớp 11", f"{via} + Mode 4 Rule") if route != "2R" else (route, note, via)
        if gr_1012 == "12":
            return ("PASS", note or "Lớp 12", f"{via} + Mode 4 Rule") if route != "PASS" else (route, note, via)
        other_gr = core._extract_other_grade(norm, comp) if hasattr(core, "_extract_other_grade") else None
        if route == "REJECT" or other_gr or (hasattr(core, "_match_story_keywords") and core._match_story_keywords(norm, comp)):
            if route != "PASS":
                return "PASS", (note or "Lớp 12 & Khác"), f"{via} + Mode 4 Rule"
        return route, note, via

    def _refine_mode5_cloud_result(self, route: str, text: str, subject: str = "", note: str = "", via: str = "", is_book: bool = True, mode: str = None) -> tuple[str, str, str]:
        """Hiệu chỉnh kết quả Cloud Vision cho Mode 5 để bảo đảm gộp đúng Lớp 10/11/12 theo 3 môn và đi lùi môn khác."""
        mk_now, _, subj_rules_ctx, _ = _resolve_job_ctx(self, mode=mode)
        if mk_now != "mode5" or not is_book or route in ("EMPTY", "STOP"):
            return route, note, via
        subj_rules = subj_rules_ctx or dict(
            getattr(core, "DEFAULT_SUBJECT_RULES", {"bin1_subject": "Vật Lí", "bin2_subject": "Hóa Học", "bin3_subject": "Toán"})
        )
        combined = " ".join(p for p in (text, subject, note) if p).strip()
        rule_hit = core.fast_rule_2servo(combined, "mode5", subject_rules=subj_rules) if combined else None
        if rule_hit:
            if rule_hit[0] != route:
                self.log_ai(f"[Mode 5 hiệu chỉnh] Cloud '{text}' ({route}) → {rule_hit[0]} ({rule_hit[1]})")
                return rule_hit[0], (note or rule_hit[1]), f"{via} + Mode 5 Rule"
            if not note:
                return route, rule_hit[1], via
        other_tok = getattr(core, "SUBJECT_MODE_PASS_OTHER", "Các môn khác")
        if (
            subj_rules.get("bin3_subject", "Toán") != other_tok
            and route == "PASS"
            and text
            and not gv.is_generic_book_label(text)
            and rule_hit is None
        ):
            self.log_ai(f"[Mode 5 hiệu chỉnh] '{text}' không thuộc 3 môn đã chọn → REJECT (Đi lùi)")
            return "REJECT", "Ngoài 3 môn → Đi lùi", f"{via} + Mode 5 Rule"
        return route, (note or ("Ngoài 3 môn → Đi lùi" if route == "REJECT" else "")), via

    def _refine_mode6_cloud_result(
        self,
        route: str,
        text: str,
        subject: str = "",
        grade: str = "",
        note: str = "",
        via: str = "",
        is_book: bool = True,
        mode: str = None,
    ) -> tuple[str, str, str]:
        """Hậu kiểm kết quả Cloud/Cache ở Mode 6 theo lớp đang chia, khối lớp và định mức (đã chia / cần)."""
        mk_now, _, _, cls_rules_base = _resolve_job_ctx(self, mode=mode)
        if mk_now != "mode6" or not is_book or route in ("EMPTY", "STOP"):
            return route, note, via
        cr = (
            core.normalize_class_quota_rules(_effective_class_rules(self, base_rules=cls_rules_base))
            if hasattr(core, "normalize_class_quota_rules")
            else copy.deepcopy(getattr(core, "DEFAULT_CLASS_QUOTA_RULES", {}))
        )
        ac = cr.get("active_class", "10/1")
        (cr.get("classes") or {}).get(ac, {})
        (cr.get("done") or {}).get(ac, {})
        combined = " ".join(p for p in (text, subject, grade) if p).strip()
        if hasattr(core, "evaluate_mode6_decision"):
            hit = core.evaluate_mode6_decision(subject=subject, grade=grade, raw_text=combined, class_rules=cr)
            if hit:
                r_new, n_new = hit
                if r_new != route and hasattr(self, "log_ai"):
                    self.log_ai(f"[Mode 6] '{text or subject}' ({route}) → {r_new} ({n_new})")
                return r_new, n_new, (via if r_new == route else f"{via} + Mode 6")

        # Fallback khi chưa bắt được tên môn chuẩn: kiểm tra khối lớp và tổng định mức của lớp gắn với ngăn được chọn
        bc_map = cr.get("bin_classes") or {}
        cname = bc_map.get(route) or ac
        cc_bin = (cr.get("classes") or {}).get(cname, {})
        target_gr = str(cc_bin.get("grade") or (core.parse_class_grade(cname) if hasattr(core, "parse_class_grade") else "") or "").strip()
        m_g = re.search(r"\b(1[0-2]|[1-9])\b", str(grade or "").strip())
        det_gr = m_g.group(1) if m_g else ""
        if cr.get("strict_grade", True) and target_gr and det_gr and det_gr != target_gr:
            return "REJECT", f"Sai khối lớp (Lớp {det_gr} ≠ Lớp {target_gr} của {cname}) → Đi lùi", f"{via} + Mode 6"

        if route in ("1R", "2R", "PASS"):
            td, tt, _ = core._class_quota_totals(cr, cname) if hasattr(core, "_class_quota_totals") else (0, 0, "")
            if tt <= 0 or td >= tt:
                return "REJECT", f"Lớp {cname} đã đủ tổng định mức ({td}/{tt}) → Đi lùi", f"{via} + Mode 6"
            return route, f"Lớp {cname} ({td + 1}/{tt})", via
        return route, (note or "Ngoài định mức 3 lớp → Đi lùi"), via

    def _commit_book_scan(
        self,
        route: str,
        text: str,
        via: str,
        note: str,
        conf: float,
        t_ms: int,
        log_msg: str,
        log_crop=None,
        store_cache_crop=None,
        mode4_subj: str = "",
        mode4_grade: str = "",
        force_mode4: bool = False,
        extra_meta: dict = None,
        mode: str = None,
    ):
        """Gửi lệnh ESP32 và ghi nhận đồng bộ lịch sử/kiểm kê/cache/CSV/DB dùng chung cho mọi nhánh AI."""
        trig_s = float(getattr(self, "_current_trigger_ts", 0.0) or 0.0)
        t_ocr_done = time.monotonic()
        ocr_tracked_ms = int(max(0.0, t_ocr_done - trig_s) * 1000) if trig_s else int(t_ms)
        t_cmd_start = time.monotonic()
        if (getattr(self, "_closing", False)
                or getattr(self, "_active_ai_session", None) not in (None, getattr(self, "_capture_session_id", 0))):
            return
        mk_now, _, _, _ = _resolve_job_ctx(self, mode=mode)
        op = None
        inv_pending_op = False
        inv_subj, inv_gr = "", ""
        ser_lock = getattr(self, "ser_lock", None)
        with ser_lock if ser_lock is not None else nullcontext():
            ser_obj = getattr(self, "ser", None)
        ser_connected = ser_obj is not None and bool(getattr(ser_obj, "is_open", True))
        send_fn = getattr(self, "send_cmd", None)
        using_real_send = getattr(send_fn, "__func__", None) is getattr(
            getattr(self, "__class__", None), "send_cmd", None
        )
        can_send_op = ser_connected or (ser_obj is None and not using_real_send)
        if (mk_now == "mode6" and can_send_op and route in ("1R", "2R", "PASS")
                and str(text or "").strip() and float(conf or 0) > 0):
            op = _reserve_quota(self, route, mode4_subj or text)
        elif mk_now == "mode4" and (force_mode4 or text):
            det_s, det_g = core.detect_subject_and_grade(text) if text else ("Khác & Truyện", "Khác")
            res_s = core.InventoryManager._resolve_subject(mode4_subj) if mode4_subj else "Khác & Truyện"
            inv_subj = res_s if res_s != "Khác & Truyện" else det_s
            m_gr = re.search(r"\b(10|11|12)\b", str(mode4_grade or ""))
            inv_gr = m_gr.group(1) if m_gr else det_g
            if ser_connected and route in ("1R", "2R", "PASS"):
                op = _reserve_inventory(self, route, inv_subj, inv_gr)
                inv_pending_op = bool(op)
        if not op and ser_connected and using_real_send and route in ("1R", "2R", "PASS"):
            op = uuid.uuid4().hex
        cmd_ok = self.send_cmd(f"{route}@{op}" if op else route)
        if op and cmd_ok is False:
            if hasattr(self, "_finish_route"):
                self._finish_route(op, False, reason="SEND_FAILED")
            else:
                get_route_tracker(self).finish(op, False, reason="SEND_FAILED")
        t_cmd_done = time.monotonic()
        cmd_tracked_ms = int(max(0.0, t_cmd_done - trig_s) * 1000) if trig_s else int(t_ms)
        self._last_cmd_send_ms = int(max(0.0, t_cmd_done - t_cmd_start) * 1000)
        self._turn_cmd_sent = cmd_ok is not False
        if cmd_ok is False:
            log_msg = f"[LỖI] Không gửi được lệnh {route} tới ESP32 — không cập nhật chỉ tiêu | {log_msg}"
        self.scan_seq += 1
        meta_payload = {}
        if isinstance(extra_meta, dict):
            for k in ("book_type", "series", "track", "volume", "publisher", "author", "language", "lookup_query", "subject", "grade"):
                v = extra_meta.get(k)
                if v not in (None, "", []):
                    meta_payload[k] = v
            if isinstance(extra_meta.get("search_meta"), dict):
                for k, v in extra_meta["search_meta"].items():
                    if v not in (None, "", []):
                        meta_payload.setdefault(k, v)
        if mode4_subj:
            meta_payload["subject"] = mode4_subj
        if mode4_grade:
            meta_payload["grade"] = mode4_grade
        if text and (not meta_payload.get("subject") or not meta_payload.get("grade")):
            try:
                det_s, det_g = core.detect_subject_and_grade(text)
                if not meta_payload.get("subject") and det_s and det_s != "Khác & Truyện":
                    meta_payload["subject"] = det_s
                if not meta_payload.get("grade") and det_g and det_g != "Khác":
                    meta_payload["grade"] = det_g
            except (ImportError, ValueError, TypeError, AttributeError):
                pass
        scan = {
            "id": self.scan_seq,
            "text": text,
            "bin": route,
            "via": via,
            "note": note,
            "conf": conf,
            "t_ocr": ocr_tracked_ms,
            "t_cmd": cmd_tracked_ms,
            "op_id": op,
            "queued": cmd_ok is not False,
            "trigger_at": trig_s,
            "submitted_at": t_cmd_start,
            "t_cmd_send_ms": int(max(0.0, t_cmd_done - t_cmd_start) * 1000),
            "metadata": meta_payload,
            "mode_key": mk_now,
        }
        ClassificationPipelineMixin._record_scan_history(self, scan)
        if mk_now == "mode4" and cmd_ok is not False and (force_mode4 or text):
            if not inv_pending_op and not ser_connected:
                commit_mode4_inventory(self, inv_subj, inv_gr)
        self.log_ai(log_msg)
        if store_cache_crop is not None:
            self._store_vision_cache(store_cache_crop, route, text, note, conf)
        if (
            route in ("1R", "2R", "PASS")
            and mk_now not in ("mode3", "mode6")
            and float(conf or 0.0) >= 0.92
            and text
            and not gv.is_generic_book_label(text)
            and any(k in str(via or "") for k in ("OpenRouter", "Gemini"))
        ):
            try:
                store = getattr(self, "store", None)
                if store is not None and hasattr(store, "add"):
                    store.add(text, route, src="auto", mode_key=mk_now)
            except (OSError, ValueError, TypeError, RuntimeError, AttributeError):
                _LOG.debug("Bỏ qua lỗi (%s:1593)", __name__, exc_info=True)
            try:
                cb = getattr(self, "cover_bank", None)
                src_vis = log_crop if (log_crop is not None and getattr(log_crop, "size", 0) > 0) else store_cache_crop
                if cb is not None and src_vis is not None and getattr(src_vis, "size", 0) > 0:
                    tight_c = core.VisualCoverBank.extract_tight_book_crop(src_vis, scan_zone="full")
                    if tight_c is None and 110 <= min(src_vis.shape[:2]) and max(src_vis.shape[:2]) <= 460:
                        tight_c = src_vis
                    if tight_c is not None:
                        cb.add_cover(tight_c, text, conf=conf)
            except (cv2.error, OSError, ValueError, TypeError, RuntimeError, AttributeError):
                _LOG.debug("Bỏ qua lỗi (%s:1604)", __name__, exc_info=True)
        self._append_scan_log(scan, log_crop)
        _publish_scan(self, scan, log_crop)
        self.ui_q.put(("stats", None))

    def _process_book(self, pre_frame=None, pre_fid: int = 0, pre_frame_ts: float = 0.0, from_esp: bool = False, cloud_bundle=None, pre_captured_at: float = 0.0, trigger_ts: float = 0.0, mode: str = None, mode_snap=None):
        if mode is not None:
            job_snap = _capture_mode_snapshot(self, mode=mode)
        elif isinstance(mode_snap, _ModeSnapshot):
            job_snap = mode_snap
        else:
            job_snap = _capture_mode_snapshot(self)
        _job_entry = _push_job_ctx(self, job_snap)
        _job_entry[3] = bool(from_esp)
        try:
            self._process_book_impl(
                pre_frame=pre_frame,
                pre_fid=pre_fid,
                pre_frame_ts=pre_frame_ts,
                from_esp=from_esp,
                cloud_bundle=cloud_bundle,
                pre_captured_at=pre_captured_at,
                trigger_ts=trigger_ts,
                job_snap=job_snap,
                job_entry=_job_entry,
            )
        finally:
            _pop_job_ctx(_job_entry)

    def _process_book_impl(self, pre_frame=None, pre_fid: int = 0, pre_frame_ts: float = 0.0, from_esp: bool = False, cloud_bundle=None, pre_captured_at: float = 0.0, trigger_ts: float = 0.0, job_snap: _ModeSnapshot = None, job_entry: list = None):
        mk_now = job_snap.active_mode if job_snap is not None else getattr(self, "active_mode", "mode1")
        rules_now = job_snap.custom_rules if job_snap is not None else getattr(self, "custom_rules", None)
        subj_rules_now = job_snap.subject_rules if job_snap is not None else getattr(self, "subject_rules", None)
        cls_rules_now = job_snap.class_rules if job_snap is not None else None
        self._turn_cmd_sent = False
        # Đồng hồ đơn điệu tính từ lúc PC nhận tín hiệu cảm biến (không bỏ thời gian chờ chụp/settle)
        t_trig_proc = float(trigger_ts or 0.0) or time.monotonic()
        self._current_trigger_ts = t_trig_proc
        t0 = float(cloud_bundle[3]) if (isinstance(cloud_bundle, tuple) and len(cloud_bundle) >= 4) else t_trig_proc
        cfg_obj = getattr(self, "config", None) or {}
        raw_book_budget = getattr(self, "ocr_book_budget_s", None)
        if raw_book_budget is None and isinstance(cfg_obj, dict):
            raw_book_budget = cfg_obj.get("ocr_book_budget_s")
        if raw_book_budget is not None:
            local_budget_s = max(0.20, float(raw_book_budget))
        else:
            local_budget_s = 1.50 if getattr(self, "ai_engine", "hybrid") == "hybrid" else 2.60
        base_reader = getattr(self, "reader", None)
        local_reader = reader_for_mode(base_reader, mk_now, getattr(self, "ai_engine", None))
        if local_reader is not base_reader:
            local_budget_s = min(local_budget_s, 0.45)
        book_deadline = time.perf_counter() + local_budget_s
        if isinstance(job_entry, list):
            job_entry[2] = book_deadline
        du = getattr(self, "drive_uploader", None)
        if du is not None:
            du.notify_scan_activity()
        if pre_frame is not None:
            frame, fid = pre_frame, int(pre_fid or 0)
            eff_ts = float(pre_frame_ts or 0.0)
        else:
            if getattr(self, "cam_lock", None) is not None and hasattr(self, "latest_frame"):
                frame, fid, eff_ts = self._camera_sample()
            else:
                frame, fid = self._get_frame()
                eff_ts = float(getattr(self, "latest_frame_ts", 0.0) or 0.0)

        if frame is None:
            self._turn_cmd_sent = True
            if from_esp:
                self.send_cmd("CANCEL")
            rep = core.dbglog.report_hardware_error("ERR_HW_CAM_NO_FRAME", detail="Khung hình trống khi kích quét")
            self.log_ai(rep["formatted"])
            return

        if getattr(self, "cam_run", False) and eff_ts > 0.0:
            ref_ts = float(pre_captured_at) if (pre_frame is not None and float(pre_captured_at or 0.0) > 0.0) else time.monotonic()
            age_sec = max(0.0, ref_ts - eff_ts)
            if age_sec > STALE_FRAME_SEC:
                if isinstance(cloud_bundle, tuple) and cloud_bundle and hasattr(cloud_bundle[0], "cancel"):
                    cloud_bundle[0].cancel()
                ClassificationPipelineMixin._handle_stale_camera(self, age_sec, from_esp=from_esp)
                return

        live_box = self.tracked_roi_full if self.tracking_active else None

        # ---- NHÁNH 0: VISUAL PHASH SESSION CACHE (<10ms cho sách lặp lại) ----
        cached_hit = self._lookup_vision_cache(frame, custom_roi=live_box)
        if cached_hit is not None:
            if isinstance(cloud_bundle, tuple) and cloud_bundle and hasattr(cloud_bundle[0], "cancel"):
                cloud_bundle[0].cancel()
            centry, c_crop = cached_hit
            route = centry["route"]
            text = centry["text"]
            conf = float(centry.get("conf", 0.95))
            note = centry.get("note", "")
            via = "Cache pHash (<10ms)"
            t_ms = int((time.monotonic() - t0) * 1000)
            if mk_now == "mode6":
                route, note, via = ClassificationPipelineMixin._refine_mode6_cloud_result(
                    self, route, text, "", "", note, via, is_book=True
                )
                if route in ("REJECT", "STOP", "EMPTY"):
                    self._finalize_non_book_or_empty(
                        route, text, note, via, conf, t_ms, c_crop,
                        from_esp=from_esp, is_book_rule=True,
                    )
                    return
            ClassificationPipelineMixin._commit_book_scan(
                self, route, text, via, note, conf, t_ms,
                log_msg=f"[pHash Cache] {text or '(không rõ)'}  →  {route} ({t_ms}ms)",
                log_crop=c_crop,
            )
            return

        sz = getattr(self, "scan_zone", "full")
        zf = float(getattr(self, "scan_zone_frac", 0.52))
        cache_crop = None
        if getattr(self, "enable_phash_cache", True) and self.ai_engine != "gemini":
            _, cache_crop = self._extract_roi_crop(frame, custom_roi=live_box)

        # ---- NHÁNH 1: CHẾ ĐỘ CHỈ DÙNG CLOUD VISION (HỖ TRỢ SONG SONG GIỮ THỨ TỰ) ----
        if self.ai_engine == "gemini":
            if self._is_gemini_circuit_open():
                if isinstance(cloud_bundle, tuple) and cloud_bundle and hasattr(cloud_bundle[0], "cancel"):
                    cloud_bundle[0].cancel()
                rem = int(max(1, self._gemini_cooldown_until - time.monotonic()))
                self.log_ai(f"[Auto-Offline] Đang tạm nghỉ Gemini ({rem}s) -> Chạy thẳng EasyOCR cục bộ")
            else:
                gres = None
                if mk_now == "mode5":
                    expected_rsnap = subj_rules_now
                elif mk_now == "mode6":
                    expected_rsnap = _effective_class_rules(self, base_rules=cls_rules_now)
                else:
                    expected_rsnap = rules_now
                if (
                    isinstance(cloud_bundle, tuple)
                    and len(cloud_bundle) >= 3
                    and cloud_bundle[0] is not None
                    and cloud_bundle[1] == mk_now
                    and (
                        cloud_bundle[2] == expected_rsnap
                        or (
                            mk_now == "mode6"
                            and isinstance(cloud_bundle[2], dict)
                            and isinstance(expected_rsnap, dict)
                            and cloud_bundle[2].get("classes") == expected_rsnap.get("classes")
                        )
                    )
                ):
                    try:
                        _fut_to = min(float(getattr(self, "gemini_timeout", 10.0) or 10.0), 6.5) + 1.0
                        gres = cloud_bundle[0].result(timeout=_fut_to)
                    except (TimeoutError, RuntimeError, OSError, ValueError, TypeError, KeyError, AttributeError) as e:
                        gres = {"ok": False, "status": 0, "error": str(e), "via": "Cloud Error"}
                elif isinstance(cloud_bundle, tuple) and cloud_bundle and hasattr(cloud_bundle[0], "cancel"):
                    cloud_bundle[0].cancel()
                if gres is None:
                    gres = self._classify_cloud_vision(
                        frame,
                        timeout=min(float(self.gemini_timeout), 4.5),
                        roi_mode="full",
                        custom_roi=None,
                        scan_zone=sz,
                        zone_frac=zf,
                    )
                if gres.get("ok"):
                    self._record_gemini_outcome(True)
                    route = gres["bin"]
                    text = gv.format_cloud_display_title(gres)
                    conf = float(gres.get("confidence", 0.0))
                    via = gres.get("via", f"Gemini ({self.gemini_model})")
                    note = gres.get("category", "")
                    t_ms = int((time.monotonic() - t0) * 1000)
                    is_bk = bool(gres.get("is_book", True))
                    if route == "REJECT" and is_bk and mk_now in ("mode1", "mode2", "mode4", "mode5", "mode6"):
                        route, note, via = ClassificationPipelineMixin._refine_mode1_cloud_result(self, route, text, gres.get("grade", ""), note, via, is_book=True)
                        route, note, via = ClassificationPipelineMixin._refine_mode2_cloud_result(self, route, text, gres.get("subject", ""), note, via, is_book=True)
                        route, note, via = ClassificationPipelineMixin._refine_mode4_cloud_result(self, route, text, gres.get("grade", ""), note, via, is_book=True)
                        route, note, via = ClassificationPipelineMixin._refine_mode5_cloud_result(self, route, text, gres.get("subject", ""), note, via, is_book=True)
                        route, note, via = ClassificationPipelineMixin._refine_mode6_cloud_result(self, route, text, gres.get("subject", ""), gres.get("grade", ""), note, via, is_book=True)
                    if route in ("REJECT", "EMPTY", "STOP"):
                        self._finalize_non_book_or_empty(
                            route, text, note, via, conf, t_ms, gres.get("crop"),
                            from_esp=from_esp, is_book_rule=bool(route == "REJECT" and is_bk),
                        )
                        return
                    route, note, via = ClassificationPipelineMixin._refine_mode1_cloud_result(self, route, text, gres.get("grade", ""), note, via, is_book=is_bk)
                    route, note, via = ClassificationPipelineMixin._refine_mode2_cloud_result(self, route, text, gres.get("subject", ""), note, via, is_book=is_bk)
                    route, note, via = self._refine_mode3_cloud_result(route, text, note, conf, via)
                    route, note, via = ClassificationPipelineMixin._refine_mode4_cloud_result(self, route, text, gres.get("grade", ""), note, via, is_book=is_bk)
                    route, note, via = ClassificationPipelineMixin._refine_mode5_cloud_result(self, route, text, gres.get("subject", ""), note, via, is_book=is_bk)
                    route, note, via = ClassificationPipelineMixin._refine_mode6_cloud_result(self, route, text, gres.get("subject", ""), gres.get("grade", ""), note, via, is_book=is_bk)
                    if route in ("STOP", "REJECT"):
                        self._finalize_non_book_or_empty(
                            route, text, note, via, conf, t_ms, gres.get("crop"),
                            from_esp=from_esp, is_book_rule=bool(route == "REJECT" and is_bk),
                        )
                        return
                    ClassificationPipelineMixin._commit_book_scan(
                        self, route, text, via, note, conf, t_ms,
                        log_msg=f"[Cloud] Gemini ({conf:.0%}): {text or '(không rõ)'}  →  {route} [{via}] ({t_ms}ms)",
                        log_crop=gres.get("crop"),
                        store_cache_crop=cache_crop if cache_crop is not None else (gres.get("crop") if gres.get("crop") is not None else frame),
                        mode4_subj=gres.get("subject") or "",
                        mode4_grade=gres.get("grade") or "",
                        force_mode4=True,
                        extra_meta=gres,
                    )
                    return
                else:
                    err_str = str(gres.get("error") or gres.get("via") or "")
                    g_code = core.dbglog.classify_gemini_http_error(int(gres.get("status", 0) or 0), err_str)
                    cloud_lbl = self._active_cloud_label() if hasattr(self, "_active_cloud_label") else self.gemini_model
                    rep = core.dbglog.report_ai_error(g_code, detail=err_str[:80], model=cloud_lbl)
                    self._record_gemini_outcome(False, err_str)
                    self.log_ai(rep["formatted"])
                    if not self.models_ready.is_set():
                        if self._is_gemini_circuit_open() and hasattr(self, "_ensure_ocr_loaded_async"):
                            self._ensure_ocr_loaded_async()
                        ClassificationPipelineMixin._commit_book_scan(
                            self, self.default_bin, "", "EasyOCR chưa sẵn sàng", "", 0.0,
                            int((time.monotonic() - t0) * 1000),
                            log_msg=f"[Cloud] Không có kết quả và OCR chưa sẵn sàng → {self.default_bin}",
                        )
                        return

        # ---- NHÁNH 2: LOCAL EASYOCR (FAST / FALLBACK) ----
        has_cloud_key = self._has_cloud_key() if hasattr(self, "_has_cloud_key") else bool(getattr(self, "gemini_api_key", ""))
        cloud_ready = has_cloud_key and not self._is_gemini_circuit_open()
        skip_ocr_wait_hybrid = False
        if not self.models_ready.is_set():
            if hasattr(self, "_ensure_ocr_loaded_async"):
                self._ensure_ocr_loaded_async()
            if self.ai_engine == "hybrid" and cloud_ready:
                skip_ocr_wait_hybrid = True
            else:
                if not self.models_ready.wait(timeout=22):
                    rep = core.dbglog.report_ai_error("ERR_AI_OCR_NOT_READY", detail="Quá thời gian chờ nạp EasyOCR")
                    self.log_ai(rep["formatted"])
                    t_ms = int((time.monotonic() - t0) * 1000)
                    ClassificationPipelineMixin._commit_book_scan(
                        self, self.default_bin, "", "EasyOCR chưa sẵn sàng", "", 0.0, t_ms,
                        log_msg=f"[CẢNH BÁO] EasyOCR chưa sẵn sàng → {self.default_bin} ({t_ms}ms)",
                    )
                    return

        force_cloud_m3 = (
            self.ai_engine == "hybrid"
            and mk_now == "mode3"
            and cloud_ready
            and hasattr(core, "analyze_mode3_prompt")
            and core.analyze_mode3_prompt(rules_now).get("needs_semantic_ai")
        )
        fast_cascade = (
            self.ai_engine != "hybrid"
            and getattr(self, "reader", None) is not None
            and (
                getattr(self, "cover_cnn", None) is not None
                or (getattr(self, "cover_bank", None) is not None and len(self.cover_bank) > 0)
            )
        )

        def _is_catchall_cnn_hit(hit) -> bool:
            return bool(
                hit and (
                    hit.get("bin") == "REJECT"
                    or (mk_now == "mode2" and hit.get("bin") == "PASS")
                    or "ngoài 10" in str(hit.get("label") or "").lower()
                    or ("khác" in str(hit.get("label") or "").lower())
                )
            )

        # ---- TẦNG 0.5 SIÊU NHANH TRƯỚC EASYOCR (~6–20ms): VisualCoverBank + CoverCNN tin cậy rất cao ----
        pre_fast_hit = False
        pre_vis_tried = False
        pre_vis_vhit = None
        pre_cnn_tried = False
        pre_cnn_cached = None
        pre_ng_crop = None
        crop_checked = False

        def station_crop():
            nonlocal pre_ng_crop, crop_checked
            if not crop_checked:
                crop_checked = True
                try:
                    pre_ng_crop = core.extract_non_green_book_crop(frame, scan_zone=sz, zone_frac=zf)
                except (cv2.error, ValueError, TypeError, RuntimeError, AttributeError):
                    _LOG.debug("Không tách được bìa trong vùng quét", exc_info=True)
            return pre_ng_crop

        def station_view():
            if sz not in ("left", "right", "top", "bottom"):
                return frame
            x, y, w, h = core.get_scan_zone_rect(frame, sz, zf)
            return frame[y:y+h, x:x+w]

        pre_box, pre_crop = live_box, frame
        cb = getattr(self, "cover_bank", None)
        cnn_clf = getattr(self, "cover_cnn", None)

        if (
            not skip_ocr_wait_hybrid
            and not force_cloud_m3
            and mk_now in ("mode1", "mode2", "mode4", "mode5", "mode6")
            and ((cb is not None and len(cb) > 0) or cnn_clf is not None)
            and (book_deadline - time.perf_counter()) >= 0.04
        ):
            # Chuẩn bị crop gọn 1 lần dùng chung cho cả VisualCoverBank và CoverCNN
            station_crop()
            tight_pre = None
            if cb is not None and len(cb) > 0:
                tight_pre = core.VisualCoverBank.extract_tight_book_crop(frame, scan_zone=sz, zone_frac=zf)
                if tight_pre is None:
                    tight_pre = pre_ng_crop
                if tight_pre is not None:
                    pre_vis_tried = True
                    pre_vis_vhit = cb.match(tight_pre)
                    if pre_vis_vhit and int(pre_vis_vhit.get("inliers", 0)) >= 24 and float(pre_vis_vhit.get("conf", 0.0)) >= 0.85:
                        vt = str(pre_vis_vhit.get("title") or "").strip()
                        if vt:
                            try:
                                r_v, via_v, note_v = self._classify(vt)
                            except (RuntimeError, ValueError, TypeError, KeyError, AttributeError):
                                r_v, via_v, note_v = self.default_bin, "Mặc định", ""
                            if via_v not in ("Mặc định", "Không có chữ"):
                                text = vt
                                conf = float(pre_vis_vhit.get("conf", 0.90))
                                route, note = r_v, note_v
                                via = f"Bìa cục bộ+{via_v}"
                                pre_crop = tight_pre
                                best = {"text": text, "conf": conf, "crop": pre_crop, "box": pre_box}
                                pre_fast_hit = True

            if (
                not pre_fast_hit
                and cnn_clf is not None
                and mk_now in ("mode1", "mode2", "mode5")
            ):
                cnn_src = pre_ng_crop if (pre_ng_crop is not None and getattr(pre_ng_crop, "size", 0) > 0) else (tight_pre if tight_pre is not None else station_view())
                if cnn_src is not None and getattr(cnn_src, "size", 0) > 0 and min(cnn_src.shape[:2]) >= 110:
                    nb_ok = True
                    if getattr(self, "auto_reject_non_book", True):
                        try:
                            zx_p, zy_p, zw_p, zh_p = core.get_scan_zone_rect(frame, sz, zf)
                            zf_p = frame[zy_p:zy_p + zh_p, zx_p:zx_p + zw_p] if sz in ("bottom", "top", "left", "right") else frame
                            nb_chk = core.assess_non_book_offline(zf_p, roi_box=live_box)
                            if nb_chk.get("high_conf") and nb_chk.get("status") in ("REJECT", "EMPTY"):
                                nb_ok = False
                        except (cv2.error, ValueError, TypeError, RuntimeError, AttributeError, KeyError):
                            _LOG.debug("Bỏ qua lỗi (%s:1880)", __name__, exc_info=True)
                    if nb_ok:
                        pre_cnn_tried = True
                        is_pre_ng = (pre_ng_crop is not None and cnn_src is pre_ng_crop)
                        def predict_cover(source, cropped):
                            try:
                                return cnn_clf.predict(source, mode_key=mk_now, min_conf=0.85,
                                                       subject_rules=subj_rules_now, pre_cropped=cropped)
                            except TypeError:
                                try:
                                    return cnn_clf.predict(source, mode_key=mk_now, min_conf=0.85,
                                                           subject_rules=subj_rules_now)
                                except TypeError:
                                    return cnn_clf.predict(source, mode_key=mk_now, min_conf=0.85)

                        pre_cnn_cached = predict_cover(cnn_src, is_pre_ng)
                        pre_cnn_thr = 0.94 if (self.ai_engine == "hybrid" and cloud_ready) else 0.92
                        # A miss on the entire station is not a miss on the book.
                        # Evaluate a distinct ROI before OCR can exhaust the deadline.
                        if (mk_now == "mode1" and not pre_cnn_cached and not is_pre_ng
                                and tight_pre is None and book_deadline - time.perf_counter() >= 0.04):
                            roi = cache_crop
                            if roi is None:
                                _, roi = self._extract_roi_crop(frame, custom_roi=live_box)
                            if (roi is not None and getattr(roi, "size", 0)
                                    and min(roi.shape[:2]) >= 110 and roi.shape != cnn_src.shape):
                                candidate = predict_cover(roi, False)
                                if (candidate and float(candidate.get("conf", 0)) >= pre_cnn_thr
                                        and not _is_catchall_cnn_hit(candidate)):
                                    pre_cnn_cached, cnn_src = candidate, roi
                        if (
                            pre_cnn_cached
                            and float(pre_cnn_cached.get("conf", 0.0)) >= pre_cnn_thr
                            and not _is_catchall_cnn_hit(pre_cnn_cached)
                        ):
                            lbl_s = str(pre_cnn_cached.get("label") or "").strip()
                            route = pre_cnn_cached["bin"]
                            note = lbl_s
                            conf = float(pre_cnn_cached["conf"])
                            via = f"CoverCNN ({conf:.0%})"
                            if lbl_s and not lbl_s.lower().startswith(("ngoài", "khác", "môn ", "sgk ")):
                                text = f"SGK {lbl_s}".strip()
                            else:
                                text = lbl_s
                            pre_crop = cnn_src
                            best = {"text": text, "conf": conf, "crop": pre_crop, "box": pre_box}
                            pre_fast_hit = True

        if pre_fast_hit:
            pass
        elif skip_ocr_wait_hybrid or force_cloud_m3:
            if hasattr(self, "_extract_roi_crop"):
                pre_box, pre_crop = self._extract_roi_crop(frame, custom_roi=live_box)
            else:
                pre_box, pre_crop = live_box, frame
            best = {"text": "", "conf": 0.0, "crop": pre_crop, "box": pre_box}
            text, conf = "", 0.0
            route, via, note = self.default_bin, ("Mode 3 Semantic Cloud" if force_cloud_m3 else "Đang nạp EasyOCR"), ""
        else:
            rem_first = book_deadline - time.perf_counter()
            if rem_first <= 0.05:
                c_first = {
                    "text": "", "layout_title": "", "conf": 0.0,
                    "crop": pre_crop, "box": pre_box,
                    "debug_code": "SKIP_BOOK_BUDGET", "angle_used": 0, "angles_tried": [],
                }
            elif fast_cascade:
                b_first = min(0.45, rem_first)
                try:
                    c_first = self._ocr_one(frame, custom_roi=live_box, fast_single_pass=True, budget_override=b_first)
                except TypeError:
                    c_first = self._ocr_one(frame, custom_roi=live_box)
            else:
                b_first = min(0.48 if getattr(self, "ai_engine", "hybrid") == "hybrid" else 2.0, rem_first)
                try:
                    c_first = self._ocr_one(frame, custom_roi=live_box, budget_override=b_first)
                except TypeError:
                    c_first = self._ocr_one(frame, custom_roi=live_box)
            cands = [c_first]
            t_first = c_first["text"]
            early = bool(t_first and (
                ClassificationPipelineMixin._store_lookup(self, t_first, mode=mk_now)
                or core.fast_rule_2servo(
                    t_first,
                    mk_now,
                    custom_rules=rules_now,
                    subject_rules=subj_rules_now,
                    class_rules=_effective_class_rules(self, base_rules=cls_rules_now) if mk_now == "mode6" else None,
                )
                or c_first["conf"] >= 0.7
            ))

            # Khi chưa dùng fast_cascade, giữ hành vi quét đa frame cũ; với fast_cascade chỉ đa góc sau khi tầng nhanh (CoverBank/CoverCNN) bỏ qua
            if not early and self.ai_engine != "hybrid" and not fast_cascade:
                for _ in range(1, core.OCR_MAX_FRAMES):
                    rem_loop = book_deadline - time.perf_counter()
                    if (time.monotonic() - t0) >= 1.6 or rem_loop < 0.20:
                        break
                    nf, fid = self._get_frame_after(fid, 0.25)
                    if nf is None:
                        break
                    rem_loop = book_deadline - time.perf_counter()
                    if rem_loop < 0.18:
                        break
                    try:
                        c = self._ocr_one(nf, custom_roi=self.tracked_roi_full if self.tracking_active else None, budget_override=min(2.0, rem_loop))
                    except TypeError:
                        c = self._ocr_one(nf, custom_roi=self.tracked_roi_full if self.tracking_active else None)
                    cands.append(c)
                    if c["text"] and any(core.text_similarity(p["text"], c["text"]) >= 0.90 for p in cands[:-1]):
                        break

            best_i, _ = core.pick_consensus(cands)
            best = cands[best_i]
            text, conf = best["text"], best["conf"]
            l_title = str(best.get("layout_title") or "")
            try:
                route, via, note = self._classify(text, layout_title=l_title)
            except TypeError:
                route, via, note = self._classify(text)

        try:
            meaningful_txt = core.is_meaningful_ocr_text(text, mk_now, custom_rules=rules_now)
        except TypeError:
            meaningful_txt = core.is_meaningful_ocr_text(text, mk_now)

        if (
            cb is not None
            and len(cb) > 0
            and not force_cloud_m3
            and not pre_fast_hit
            and (pre_vis_tried or (book_deadline - time.perf_counter()) >= 0.04)
        ):
            need_vis = (
                (route == self.default_bin)
                or (via in ("Mặc định", "Không có chữ", "Đang nạp EasyOCR"))
                or (
                    mk_now in ("mode1", "mode4", "mode6")
                    and core._extract_grade(core.normalize(text), core.text_compact(text)) not in ("10", "11", "12")
                )
            )
            if need_vis:
                if pre_vis_tried:
                    vhit = pre_vis_vhit
                else:
                    tight_q = core.VisualCoverBank.extract_tight_book_crop(frame, scan_zone=sz, zone_frac=zf)
                    if tight_q is None and hasattr(core, "extract_non_green_book_crop"):
                        tight_q = station_crop()
                    if tight_q is None and sz == "full":
                        bc = best.get("crop")
                        if bc is not None and getattr(bc, "size", 0) > 0 and 110 <= min(bc.shape[:2]) and max(bc.shape[:2]) <= 460:
                            tight_q = bc
                    vhit = cb.match(tight_q) if tight_q is not None else None
                fused_txt, fused_conf, used_vis = core.fuse_ocr_and_visual_cover(
                    text,
                    conf,
                    vhit,
                    mode_key=mk_now,
                    custom_rules=rules_now,
                    subject_rules=subj_rules_now,
                    class_rules=_effective_class_rules(self, base_rules=cls_rules_now) if mk_now == "mode6" else None,
                )
                if used_vis:
                    text, conf = fused_txt, fused_conf
                    route, via_cls, note = self._classify(text)
                    via = f"Bìa cục bộ+{via_cls}" if via_cls not in ("Mặc định", "Không có chữ") else "Bìa cục bộ"
                    try:
                        meaningful_txt = core.is_meaningful_ocr_text(text, mk_now, custom_rules=rules_now)
                    except TypeError:
                        meaningful_txt = core.is_meaningful_ocr_text(text, mk_now)

        if not meaningful_txt and not force_cloud_m3 and getattr(self, "auto_reject_non_book", True):
            zx, zy, zw, zh = core.get_scan_zone_rect(frame, sz, zf)
            zone_frame = frame[zy:zy + zh, zx:zx + zw] if sz in ("bottom", "top", "left", "right") else frame
            nb_pre = core.assess_non_book_offline(zone_frame, roi_box=best.get("box"))
            if nb_pre.get("high_conf") and nb_pre.get("status") in ("REJECT", "EMPTY"):
                self._finalize_non_book_or_empty(
                    nb_pre["status"],
                    nb_pre.get("reason", ""),
                    nb_pre.get("reason", ""),
                    "Offline CV (0 API)",
                    0.0,
                    int((time.monotonic() - t0) * 1000),
                    best.get("crop"),
                    from_esp=from_esp,
                )
                return

        # ---- TẦNG 1B OFFLINE: COVER-CNN NHANH -> ĐA GÓC EASYOCR (BỎ QUA GÓC ĐÃ THỬ) -> NON-GREEN/BADGE -> RAPIDOCR ----
        is_local_untrusted = (not pre_fast_hit) and ((via in ("Mặc định", "Không có chữ", "Bìa cục bộ")) or (not meaningful_txt))
        if is_local_untrusted and not force_cloud_m3 and getattr(self, "reader", None) is not None:
            fb_crop = best.get("crop") if (best.get("crop") is not None and getattr(best.get("crop"), "size", 0) > 0) else station_view()
            ng_crop = station_crop()
            work_fb = ng_crop if (ng_crop is not None and getattr(ng_crop, "size", 0) > 0) else fb_crop
            cnn_fast = None
            cnn_fast_catchall = False

            def _apply_cnn_hit(hit):
                nonlocal route, note, conf, via, text, meaningful_txt, is_local_untrusted
                lbl_s = str(hit.get("label") or "").strip()
                route = hit["bin"]
                note = lbl_s
                conf = max(float(conf or 0.0), float(hit["conf"]))
                via = f"CoverCNN ({hit['conf']:.0%})"
                if not text:
                    if lbl_s and not lbl_s.lower().startswith(("ngoài", "khác", "môn ", "sgk ")):
                        text = f"SGK {lbl_s}".strip()
                    else:
                        text = lbl_s
                meaningful_txt = True
                is_local_untrusted = False

            # 1) CoverCNN tin cậy cao (>= 0.85) chạy cực nhanh (< 15ms) trước khi tốn thời gian xoay đa góc
            # Không cho nhóm gom rác ('Ngoài 10–12' / 'Ngoài 3 môn' / 'Khác & Truyện') ngắt luồng OCR đa góc/RapidOCR khi chưa đọc rõ chữ
            weak_ocr_txt = (not meaningful_txt) or (
                via == "Mặc định" and (float(conf or 0.0) < 0.35 or core.count_alpha_chars(text) < 8)
            )
            if cnn_clf is not None and mk_now in ("mode1", "mode2", "mode4", "mode5", "mode6"):
                if pre_cnn_tried:
                    cnn_fast = pre_cnn_cached
                else:
                    is_ng_precrop = (ng_crop is not None and work_fb is ng_crop)
                    try:
                        cnn_fast = cnn_clf.predict(work_fb, mode_key=mk_now, min_conf=0.85, subject_rules=subj_rules_now, pre_cropped=is_ng_precrop)
                    except TypeError:
                        try:
                            cnn_fast = cnn_clf.predict(work_fb, mode_key=mk_now, min_conf=0.85, subject_rules=subj_rules_now)
                        except TypeError:
                            cnn_fast = cnn_clf.predict(work_fb, mode_key=mk_now, min_conf=0.85)
                if cnn_fast:
                    cnn_fast_catchall = _is_catchall_cnn_hit(cnn_fast)
                    if not (cnn_fast_catchall and weak_ocr_txt):
                        _apply_cnn_hit(cnn_fast)

            # 2) Nếu tầng nhanh chưa chốt được ở chế độ Fast, mới chạy EasyOCR đa góc (bỏ qua 0°/180° đã chạy ở lượt đầu)
            rem_multi = book_deadline - time.perf_counter()
            if is_local_untrusted and fast_cascade and rem_multi >= 0.22:
                tried_first = list(best.get("angles_tried") or ([best["angle_used"]] if isinstance(best, dict) and "angle_used" in best else []))
                c_multi_budget = min(0.65 if cnn_fast is not None else 1.25, rem_multi)
                try:
                    c_multi = self._ocr_one(
                        frame, custom_roi=live_box, fast_single_pass=False,
                        budget_override=c_multi_budget, skip_angles=tried_first,
                    )
                except TypeError:
                    try:
                        c_multi = self._ocr_one(frame, custom_roi=live_box, fast_single_pass=False, budget_override=c_multi_budget)
                    except TypeError:
                        c_multi = None
                if c_multi:
                    m_txt = str(c_multi.get("text") or "")
                    if m_txt:
                        m_conf = float(c_multi.get("conf", 0.0))
                        ml_title = str(c_multi.get("layout_title") or "")
                        try:
                            m_route, m_via, m_note = self._classify(m_txt, layout_title=ml_title)
                        except TypeError:
                            m_route, m_via, m_note = self._classify(m_txt)
                        try:
                            m_meaning = core.is_meaningful_ocr_text(m_txt, mk_now, custom_rules=rules_now)
                        except TypeError:
                            m_meaning = core.is_meaningful_ocr_text(m_txt, mk_now)
                        cur_untrusted = via in ("Mặc định", "Không có chữ", "Bìa cục bộ")
                        m_trusted = m_via not in ("Mặc định", "Không có chữ", "Bìa cục bộ")
                        should_take = (
                            (not text)
                            or (m_trusted and cur_untrusted)
                            or (m_meaning and not meaningful_txt)
                            or (m_conf > float(conf or 0.0) and (m_trusted or cur_untrusted))
                        )
                        if should_take:
                            best = c_multi
                            text, conf = m_txt, m_conf
                            route, via, note = m_route, m_via, m_note
                            meaningful_txt = m_meaning
                            is_local_untrusted = (not m_trusted) or (not meaningful_txt)

            rem_ng = book_deadline - time.perf_counter()
            if is_local_untrusted and (not meaningful_txt) and (ng_crop is not None) and rem_ng >= 0.16:
                try:
                    ng_res = _timed_read(self, core.ocr_book_crop,
                        local_reader, ng_crop, mode_key=mk_now, full_frame=ng_crop,
                        max_sec=min(0.28, rem_ng), single_pass_only=True,
                    )
                    ng_txt = str(ng_res.get("text") or "").strip()
                    if ng_txt and (core.count_alpha_chars(ng_txt) >= 4 or core.fast_rule_2servo(ng_txt, mk_now, custom_rules=rules_now, subject_rules=subj_rules_now, class_rules=_effective_class_rules(self, base_rules=cls_rules_now))):
                        text = ng_txt
                        conf = max(float(conf or 0.0), float(ng_res.get("conf", 0.0)))
                        route, via_ng, note = self._classify(text)
                        via = via_ng if via_ng not in ("Mặc định", "Không có chữ") else "EasyOCR (ROI)"
                        meaningful_txt = True
                except (cv2.error, RuntimeError, ValueError, TypeError, KeyError, AttributeError, OSError):
                    _LOG.debug("Bỏ qua lỗi (%s:2115)", __name__, exc_info=True)
                rem_badge = book_deadline - time.perf_counter()
                if (via in ("Mặc định", "Không có chữ", "EasyOCR (ROI)")) and mk_now in ("mode1", "mode4", "mode6") and hasattr(core, "probe_badge_multirot") and rem_badge >= 0.04:
                    bgr_gr = _timed_read(self, core.probe_badge_multirot, local_reader, ng_crop, max_sec=min(0.06, rem_badge))
                    if bgr_gr:
                        text = f"{text} SGK Lớp {bgr_gr}".strip()
                        route, via_b, note = self._classify(text)
                        via = via_b if via_b not in ("Mặc định", "Không có chữ") else "Huy hiệu lớp"
                        conf = max(float(conf or 0.0), 0.72)
                        meaningful_txt = True

            is_local_untrusted = (via in ("Mặc định", "Không có chữ", "Bìa cục bộ", "EasyOCR (ROI)")) or (not meaningful_txt)
            need_rapid_txt = (not meaningful_txt) or (
                via in ("Mặc định", "EasyOCR (ROI)")
                and (float(conf or 0.0) < 0.62 or core.count_alpha_chars(text) < 12)
            )
            rem_rapid = book_deadline - time.perf_counter()
            if (
                is_local_untrusted
                and need_rapid_txt
                and rem_rapid >= 0.18
                and (cnn_fast is None or float(cnn_fast.get("conf", 0.0)) < 0.90)
                and hasattr(core, "rapidocr_fallback_read")
            ):
                try:
                    r_res = _timed_read(self, core.rapidocr_fallback_read,
                        work_fb,
                        mode_key=mk_now,
                        custom_rules=rules_now,
                        subject_rules=subj_rules_now,
                        class_rules=_effective_class_rules(self, base_rules=cls_rules_now),
                        full_frame=station_view(),
                        max_sec=max(0.10, rem_rapid),
                    )
                except TypeError:
                    r_res = _timed_read(self, core.rapidocr_fallback_read,
                        work_fb,
                        mode_key=mk_now,
                        custom_rules=rules_now,
                        subject_rules=subj_rules_now,
                        class_rules=_effective_class_rules(self, base_rules=cls_rules_now),
                    )
                if r_res and r_res.get("text"):
                    r_txt = r_res["text"]
                    r_conf = float(r_res.get("conf", 0.0))
                    r_route, r_via, r_note = self._classify(r_txt)
                    if (
                        r_via not in ("Mặc định", "Không có chữ")
                        or not text
                        or float(conf or 0.0) < 0.28
                        or r_conf > float(conf or 0.0) + 0.05
                        or (core.count_alpha_chars(r_txt) >= core.count_alpha_chars(text) + 4 and r_conf >= 0.50)
                    ):
                        text = r_txt
                        conf = max(float(conf or 0.0), r_conf)
                        route, note = r_route, r_note
                        via = f"RapidOCR+{r_via}" if r_via not in ("Mặc định", "Không có chữ") else "RapidOCR"
                        meaningful_txt = True
            is_local_untrusted = (via in ("Mặc định", "Không có chữ", "Bìa cục bộ", "RapidOCR", "EasyOCR (ROI)")) or (not meaningful_txt)
            if is_local_untrusted and cnn_clf is not None and mk_now in ("mode1", "mode2", "mode4", "mode5", "mode6"):
                if self.ai_engine == "hybrid" and cloud_ready:
                    cnn_min = 0.88
                elif mk_now in ("mode2", "mode5"):
                    cnn_min = 0.72
                else:
                    cnn_min = 0.65
                if cnn_fast is not None and cnn_min <= 0.85:
                    cnn_hit = cnn_fast
                elif (book_deadline - time.perf_counter()) >= 0.04:
                    is_ng_precrop = (ng_crop is not None and work_fb is ng_crop)
                    try:
                        cnn_hit = cnn_clf.predict(work_fb, mode_key=mk_now, min_conf=cnn_min, subject_rules=subj_rules_now, pre_cropped=is_ng_precrop)
                    except TypeError:
                        try:
                            cnn_hit = cnn_clf.predict(work_fb, mode_key=mk_now, min_conf=cnn_min, subject_rules=subj_rules_now)
                        except TypeError:
                            cnn_hit = cnn_clf.predict(work_fb, mode_key=mk_now, min_conf=cnn_min)
                else:
                    cnn_hit = None
                if cnn_hit and not (self.ai_engine == "hybrid" and cloud_ready and _is_catchall_cnn_hit(cnn_hit)):
                    _apply_cnn_hit(cnn_hit)

        # ---- TẦNG 2 HYBRID: TỰ ĐỘNG CỨU BẰNG GEMINI VISION KHI EASYOCR RỖNG / NHIỄU / MỜ / CHƯA KHỚP LUẬT ----
        trusted_local = (via in ("Fast-Rule", "Luật giá bìa", "Mode 3 Reject")) or str(via).startswith(("Bộ nhớ", "Tra cứu (", "Bìa cục bộ+", "Local LLM", "RapidOCR+", "CoverCNN"))
        need_hybrid_rescue = (
            self.ai_engine == "hybrid"
            and cloud_ready
            and not trusted_local
            and (
                force_cloud_m3
                or not meaningful_txt
                or conf < 0.45
                or via in ("Mặc định", "Không có chữ", "Đang nạp EasyOCR", "Mode 3 Semantic Cloud")
            )
        )
        if need_hybrid_rescue and (book_deadline - time.perf_counter()) >= 0.15:
            cloud_lbl = self._active_cloud_label() if hasattr(self, "_active_cloud_label") else self.gemini_model
            if force_cloud_m3:
                self.log_ai(f"[Hybrid] Mode 3 quy tắc thị giác/tự do → Chuyển thẳng {cloud_lbl}...")
            elif skip_ocr_wait_hybrid:
                self.log_ai(f"[Hybrid] EasyOCR đang nạp nền → Chuyển thẳng {cloud_lbl} (0ms chờ)...")
            else:
                self.log_ai(f"[Hybrid] EasyOCR chưa khớp/yếu ('{text[:24]}', {conf:.0%}, {via}) → Tự động cứu bằng {cloud_lbl}...")
            gres = self._classify_cloud_vision(
                frame,
                timeout=min(float(self.gemini_timeout), 6.0),
                roi_mode="full",
                custom_roi=None,
                scan_zone=sz,
                zone_frac=zf,
            )
            if gres.get("ok"):
                self._record_gemini_outcome(True)
                route = gres["bin"]
                text = gv.format_cloud_display_title(gres, fallback=text)
                conf = float(gres.get("confidence", 0.0))
                via = f"Hybrid→{gres.get('via') or f'Gemini ({self.gemini_model})'}"
                note = gres.get("category", "")
                t_ms = int((time.monotonic() - t0) * 1000)
                is_bk = bool(gres.get("is_book", True))
                if route == "REJECT" and is_bk and mk_now in ("mode1", "mode2", "mode4", "mode5", "mode6"):
                    route, note, via = ClassificationPipelineMixin._refine_mode1_cloud_result(self, route, text, gres.get("grade", ""), note, via, is_book=True)
                    route, note, via = ClassificationPipelineMixin._refine_mode2_cloud_result(self, route, text, gres.get("subject", ""), note, via, is_book=True)
                    route, note, via = ClassificationPipelineMixin._refine_mode4_cloud_result(self, route, text, gres.get("grade", ""), note, via, is_book=True)
                    route, note, via = ClassificationPipelineMixin._refine_mode5_cloud_result(self, route, text, gres.get("subject", ""), note, via, is_book=True)
                    route, note, via = ClassificationPipelineMixin._refine_mode6_cloud_result(self, route, text, gres.get("subject", ""), gres.get("grade", ""), note, via, is_book=True)
                if route in ("REJECT", "EMPTY", "STOP"):
                    self._finalize_non_book_or_empty(
                        route, text, note, via, conf, t_ms, gres.get("crop"),
                        from_esp=from_esp, is_book_rule=bool(route == "REJECT" and is_bk),
                    )
                    return
                route, note, via = ClassificationPipelineMixin._refine_mode1_cloud_result(self, route, text, gres.get("grade", ""), note, via, is_book=is_bk)
                route, note, via = ClassificationPipelineMixin._refine_mode2_cloud_result(self, route, text, gres.get("subject", ""), note, via, is_book=is_bk)
                route, note, via = self._refine_mode3_cloud_result(route, text, note, conf, via)
                route, note, via = ClassificationPipelineMixin._refine_mode4_cloud_result(self, route, text, gres.get("grade", ""), note, via, is_book=is_bk)
                route, note, via = ClassificationPipelineMixin._refine_mode5_cloud_result(self, route, text, gres.get("subject", ""), note, via, is_book=is_bk)
                route, note, via = ClassificationPipelineMixin._refine_mode6_cloud_result(self, route, text, gres.get("subject", ""), gres.get("grade", ""), note, via, is_book=is_bk)
                if route in ("STOP", "REJECT"):
                    self._finalize_non_book_or_empty(
                        route, text, note, via, conf, t_ms, gres.get("crop"),
                        from_esp=from_esp, is_book_rule=bool(route == "REJECT" and is_bk),
                    )
                    return
                ClassificationPipelineMixin._commit_book_scan(
                    self, route, text, via, note, conf, t_ms,
                    log_msg=f"[Hybrid] Cứu thành công ({conf:.0%}): {text or '(không rõ)'}  →  {route} ({t_ms}ms)",
                    log_crop=gres.get("crop"),
                    store_cache_crop=cache_crop if cache_crop is not None else (gres.get("crop") if gres.get("crop") is not None else frame),
                    mode4_subj=gres.get("subject") or "",
                    mode4_grade=gres.get("grade") or "",
                    force_mode4=True,
                    extra_meta=gres,
                )
                return
            else:
                self._record_gemini_outcome(False, gres.get("error", ""))
                self.log_ai(f"[CẢNH BÁO] [Hybrid] Gemini không phản hồi ({gres.get('error', '')[:40]}), giữ kết quả EasyOCR")

        if not meaningful_txt and getattr(self, "auto_reject_non_book", True):
            zx, zy, zw, zh = core.get_scan_zone_rect(frame, sz, zf)
            zone_frame = frame[zy:zy + zh, zx:zx + zw] if sz in ("bottom", "top", "left", "right") else frame
            nb = core.assess_non_book_offline(zone_frame, roi_box=best.get("box"))
            if nb.get("status") in ("REJECT", "EMPTY"):
                self._finalize_non_book_or_empty(
                    nb["status"],
                    nb.get("reason", ""),
                    nb.get("reason", ""),
                    "Offline CV",
                    0.0,
                    int((time.monotonic() - t0) * 1000),
                    best.get("crop"),
                    from_esp=from_esp,
                )
                return

        t_ms = int((time.monotonic() - t0) * 1000)
        if (
            mk_now == "mode5"
            and (subj_rules_now or {}).get("bin3_subject", "Toán") != getattr(core, "SUBJECT_MODE_PASS_OTHER", "Các môn khác")
            and meaningful_txt
            and route == "PASS"
            and via in ("Mặc định", "RapidOCR", "EasyOCR (ROI)")
        ):
            route, via, note = "REJECT", "Mode 5 Strict", "Ngoài 3 môn → Đi lùi"
        elif mk_now == "mode6" and meaningful_txt and route in ("1R", "2R", "PASS"):
            if via in ("Mặc định", "RapidOCR", "EasyOCR (ROI)"):
                cr_m6 = _effective_class_rules(self, base_rules=cls_rules_now) or {}
                chk_m6 = core.evaluate_mode6_decision(subject="", grade="", raw_text=text, class_rules=cr_m6) if hasattr(core, "evaluate_mode6_decision") else None
                if chk_m6:
                    route, note = chk_m6
                    via = "Mode 6 Strict"
                else:
                    ac_m6 = str(cr_m6.get("active_class") or "10/1")
                    route, via, note = "REJECT", "Mode 6 Strict", f"Ngoài 3 môn lớp {ac_m6} → Đi lùi"
            else:
                route, note, via = ClassificationPipelineMixin._refine_mode6_cloud_result(self, route, text, "", "", note, via, is_book=True)
        elif mk_now == "mode1" and meaningful_txt and route == "PASS" and via in ("Mặc định", "RapidOCR", "EasyOCR (ROI)"):
            fx = core.fix_ocr_typos(text)
            nm = core.normalize(fx)
            cp = core.text_compact(fx)
            if not core._has_subject_cue(nm, cp) and core._extract_grade(nm, cp) is None:
                route, via, note = "REJECT", "Mode 1 Strict", "Ngoài lớp 10–12 → Đi lùi"
        if (via in ("Mặc định", "RapidOCR", "EasyOCR (ROI)") or any(k in str(via or "") for k in ("Strict", "RapidOCR"))) and not any(k in str(via or "") for k in ("CoverCNN", "Bìa cục bộ")):
            if hasattr(core, "clean_local_display_title"):
                text = core.clean_local_display_title(
                    text,
                    layout_title=(best.get("layout_title", "") if isinstance(best, dict) else ""),
                    conf=conf,
                    via=via,
                )
        if route in ("REJECT", "STOP", "EMPTY"):
            self._finalize_non_book_or_empty(
                route, text, note, via, conf, t_ms, best.get("crop"), from_esp=from_esp,
                is_book_rule=bool(route == "REJECT" and (meaningful_txt or "Ngoài" in note or "Lớp" in note or "Mode" in via)),
            )
            return
        if ClassificationPipelineMixin._should_mode3_stop_other(self, route, text, f"{text} {note}".strip()):
            self._finalize_non_book_or_empty(
                "STOP", text, "Ngoài 3 ngăn → Dừng băng tải", f"{via} + Mode 3 Stop",
                conf, t_ms, best.get("crop"), from_esp=from_esp,
            )
            return
        if ClassificationPipelineMixin._should_mode3_reject_other(self, route, text, f"{text} {note}".strip()):
            self._finalize_non_book_or_empty(
                "REJECT", text, "Ngoài 3 ngăn → Đi lùi", f"{via} + Mode 3 Reject",
                conf, t_ms, best.get("crop"), from_esp=from_esp, is_book_rule=True,
            )
            return
        sc_crop = (cache_crop if cache_crop is not None else best.get("crop")) if (text and (via != "Mặc định" or conf >= 0.70)) else None
        ClassificationPipelineMixin._commit_book_scan(
            self, route, text, via, note, conf, t_ms,
            log_msg=f"OCR ({conf:.0%}): {text or '(trống)'}  →  {route} [{via}] ({t_ms}ms)",
            log_crop=best.get("crop"),
            store_cache_crop=sc_crop,
        )

