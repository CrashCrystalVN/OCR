# -*- coding: utf-8 -*-
"""Visual cover pHash/ORB bank, OCR-cover fusion, and CoverCNNClassifier."""

from __future__ import annotations

import copy
import csv
import difflib
import json
import logging
import math
import os
import re
import sys
import threading
import time
import unicodedata

import cv2
import numpy as np

from booksort.core import debug_logger as dbglog
from booksort.ocr import core as _core
from booksort.ocr.core import (
    _extract_grade,
    _extract_other_grade,
    _has_subject_cue,
    detect_subject_and_grade,
    fast_rule_2servo,
    normalize,
    text_compact,
)
from booksort.ocr.mode_rules import (
    SUBJECT_MODE_CHOICES,
    SUBJECT_MODE_PASS_OTHER,
    normalize_subject_rules,
)

_LOG = logging.getLogger("booksort.ocr.core")


class VisualCoverBank:
    """Bộ nhớ thị giác cục bộ: lưới màu không gian 8x10 LAB ưu tiên ảnh minh họa + ORB RANSAC Homography + bỏ phiếu đa số."""

    _GENERIC_TITLES = frozenset({
        "sách", "sach", "sách giáo khoa", "sach giao khoa", "băng tải trống", "bang tai trong",
        "vật không phải sách", "vat khong phai sach", "vật lạ", "vat la", "pin dự phòng",
        "sách toán", "sach toan", "sách văn", "sach van", "tài liệu", "tai lieu",
    })
    _LAB_ROW_WEIGHTS = np.sqrt(
        np.array([0.35, 0.35, 0.35, 1.50, 1.50, 1.50, 1.50, 1.50, 1.50, 0.35], dtype=np.float32)
    ).reshape(10, 1, 1)

    def __init__(self, max_items: int = 320, max_per_title: int = 5):
        self.lock = threading.Lock()
        self.max_items = max(1, int(max_items))
        self.max_per_title = max(1, int(max_per_title))
        self._items = []

    def __len__(self) -> int:
        with self.lock:
            return len(self._items)

    @staticmethod
    def extract_tight_book_crop(frame, scan_zone: str = "bottom", zone_frac: float = 0.62):
        if frame is None or getattr(frame, "size", 0) == 0:
            return None
        H, W = frame.shape[:2]
        box = _core.find_book_roi(frame, scan_zone=scan_zone, zone_frac=zone_frac)
        if box is None:
            return None
        x, y, w, h = [int(v) for v in box]
        if w < 110 or h < 130:
            return None
        x0, y0 = max(0, x), max(0, y)
        x1, y1 = min(W, x + w), min(H, y + h)
        if (x1 - x0) < 110 or (y1 - y0) < 130:
            return None
        return frame[y0:y1, x0:x1]

    _ORB_SHARED = cv2.ORB_create(nfeatures=240, fastThreshold=10)
    _ORB_LOCK = threading.Lock()
    _BF_SHARED = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True)

    @staticmethod
    def compute_fingerprint(book_bgr):
        if book_bgr is None or getattr(book_bgr, "size", 0) == 0:
            return None
        try:
            if book_bgr.ndim == 2:
                bgr = cv2.cvtColor(book_bgr, cv2.COLOR_GRAY2BGR)
            elif book_bgr.ndim == 3 and book_bgr.shape[2] == 4:
                bgr = cv2.cvtColor(book_bgr, cv2.COLOR_BGRA2BGR)
            else:
                bgr = book_bgr
            std = cv2.resize(bgr, (200, 280), interpolation=cv2.INTER_AREA)
            inner = std[20:260, 16:184]
            lab = cv2.cvtColor(inner, cv2.COLOR_BGR2LAB)
            grid_8x10 = cv2.resize(lab, (8, 10), interpolation=cv2.INTER_AREA).astype(np.float32)
            centered = grid_8x10 - float(np.mean(grid_8x10))
            weighted = (centered * VisualCoverBank._LAB_ROW_WEIGHTS).flatten()
            gn = float(np.linalg.norm(weighted))
            if gn < 1e-5:
                return None
            grid = (weighted / gn).astype(np.float32)

            # Tách vector riêng cho vùng ảnh minh họa trung tâm (y = 30%..90%) để phân biệt các lớp 10/11/12 cùng bộ sách
            art_raw = grid_8x10[3:9, :, :].flatten()
            art_c = art_raw - float(np.mean(art_raw))
            an = float(np.linalg.norm(art_c))
            art_grid = (art_c / an).astype(np.float32) if an >= 1e-4 else None

            gray = cv2.cvtColor(inner, cv2.COLOR_BGR2GRAY)
            with VisualCoverBank._ORB_LOCK:
                kp, des = VisualCoverBank._ORB_SHARED.detectAndCompute(gray, None)
            if des is None or not kp or len(kp) < 15:
                return None
            pts = np.float32([k.pt for k in kp])
            return grid, pts, des, art_grid
        except (cv2.error, ValueError, TypeError, AttributeError):
            return None

    def add_cover(self, book_bgr, title: str, conf: float = 0.95, scan_path: str = "") -> bool:
        clean_t = str(title or "").strip()
        norm_t = normalize(clean_t) if clean_t else ""
        if not clean_t or len(norm_t) < 4 or clean_t.lower() in self._GENERIC_TITLES or norm_t in self._GENERIC_TITLES:
            return False
        fp = self.compute_fingerprint(book_bgr)
        if fp is None:
            return False
        rec = {
            "title": clean_t[:140],
            "norm": norm_t,
            "conf": float(conf or 0.95),
            "grid": fp[0],
            "pts": fp[1],
            "des": fp[2],
            "art_grid": fp[3] if len(fp) >= 4 else None,
            "path": str(scan_path or ""),
        }
        with self.lock:
            if rec["path"]:
                for idx, ex in enumerate(self._items):
                    if ex.get("path") == rec["path"]:
                        self._items.pop(idx)
                        break
            same_indices = [i for i, it in enumerate(self._items) if it["norm"] == norm_t]
            excess = len(same_indices) - (self.max_per_title - 1)
            if excess > 0:
                for idx in reversed(same_indices[:excess]):
                    self._items.pop(idx)
            while len(self._items) >= self.max_items:
                self._items.pop(0)
            self._items.append(rec)
        return True

    def load_from_sqlite(self, db_path: str, base_dir: str = None, before_ts: str = None, max_rows: int = 350) -> int:
        if not db_path or not os.path.isfile(db_path):
            return 0
        import sqlite3
        root_dir = base_dir or os.path.dirname(os.path.abspath(db_path))
        added = 0
        rows_b = []
        rows_s = []
        try:
            con = sqlite3.connect(db_path, timeout=2.0)
            try:
                tabs = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if "books" in tabs:
                    rows_b = list(con.execute(
                        "SELECT title, cover_image FROM books WHERE cover_image IS NOT NULL AND cover_image != '' ORDER BY id DESC LIMIT ?",
                        (int(max_rows),),
                    ))
                if "scans" in tabs:
                    if before_ts:
                        rows_s = list(con.execute(
                            "SELECT ocr_text, image_path, ocr_conf FROM scans WHERE scanned_at < ? AND ocr_conf >= 0.93 AND bin IN ('1R', '2R', 'PASS') AND image_path != '' ORDER BY id DESC LIMIT ?",
                            (str(before_ts), int(max_rows)),
                        ))
                    else:
                        rows_s = list(con.execute(
                            "SELECT ocr_text, image_path, ocr_conf FROM scans WHERE ocr_conf >= 0.93 AND bin IN ('1R', '2R', 'PASS') AND image_path != '' ORDER BY id DESC LIMIT ?",
                            (int(max_rows),),
                        ))
            finally:
                con.close()
        except (sqlite3.Error, OSError, ValueError, TypeError):
            return 0

        def _read_bgr(rel_path: str):
            rp = str(rel_path or "").strip()
            if not rp:
                return None
            fp_abs = rp if os.path.isabs(rp) else os.path.join(root_dir, rp)
            if not os.path.isfile(fp_abs):
                return None
            try:
                data = np.fromfile(fp_abs, dtype=np.uint8)
                return cv2.imdecode(data, cv2.IMREAD_COLOR)
            except (OSError, cv2.error, ValueError, TypeError):
                return None

        for title, cov_p in rows_b:
            nt = normalize(str(title or ""))
            if not nt:
                continue
            with self.lock:
                cnt_nt = sum(1 for it in self._items if it["norm"] == nt)
            if cnt_nt >= self.max_per_title:
                continue
            im = _read_bgr(cov_p)
            if im is None:
                continue
            tight = self.extract_tight_book_crop(im, scan_zone="full")
            if tight is None and min(im.shape[:2]) >= 110:
                tight = im
            if tight is not None and self.add_cover(tight, title, conf=0.96, scan_path=str(cov_p)):
                added += 1

        for title, img_p, cf in rows_s:
            nt = normalize(str(title or ""))
            if not nt or str(title or "").strip().lower() in self._GENERIC_TITLES or nt in self._GENERIC_TITLES:
                continue
            with self.lock:
                cnt_nt = sum(1 for it in self._items if it["norm"] == nt)
            if cnt_nt >= self.max_per_title:
                continue
            im = _read_bgr(img_p)
            if im is None:
                continue
            tight = self.extract_tight_book_crop(im, scan_zone="bottom", zone_frac=0.62)
            if tight is not None and self.add_cover(tight, title, conf=float(cf or 0.95), scan_path=str(img_p)):
                added += 1
        return added

    def load_from_seed_manifest(self, manifest_path: str, base_dir: str = None, max_rows: int = 240) -> int:
        if not manifest_path or not os.path.isfile(manifest_path):
            return 0
        root_dir = base_dir or os.path.dirname(os.path.dirname(os.path.abspath(manifest_path)))
        try:
            with open(manifest_path, "r", encoding="utf-8") as f:
                items = json.load(f)
        except (OSError, json.JSONDecodeError, ValueError, TypeError):
            return 0
        added = 0
        for it in (items or [])[:int(max_rows)]:
            title = str(it.get("clean_title") or it.get("title") or "").strip()
            rp = str(it.get("path") or "").strip()
            if not title or not rp:
                continue
            fp_abs = rp if os.path.isabs(rp) else os.path.join(root_dir, rp)
            if not os.path.isfile(fp_abs):
                continue
            try:
                data = np.fromfile(fp_abs, dtype=np.uint8)
                im = cv2.imdecode(data, cv2.IMREAD_COLOR)
            except (OSError, cv2.error, ValueError, TypeError):
                im = None
            if im is None or getattr(im, "size", 0) == 0:
                continue
            tight = self.extract_tight_book_crop(im, scan_zone="full")
            if tight is None and min(im.shape[:2]) >= 110:
                tight = im
            if tight is not None and self.add_cover(tight, title, conf=0.94, scan_path=rp):
                added += 1
        return added

    def match(self, book_bgr, min_inliers: int = 24, min_cos: float = 0.73):
        if book_bgr is None or getattr(book_bgr, "size", 0) == 0:
            return None
        if book_bgr.shape[0] < 110 or book_bgr.shape[1] < 100:
            return None
        with self.lock:
            items = list(self._items)
        if not items:
            return None

        bf = VisualCoverBank._BF_SHARED
        min_good = max(12, int(min_inliers) // 2)
        verified = []
        for rot_180 in (False, True):
            if rot_180 and verified and max(r[3] for r in verified) >= max(32, int(min_inliers) + 8):
                break
            q_im = cv2.rotate(book_bgr, cv2.ROTATE_180) if rot_180 else book_bgr
            fp = self.compute_fingerprint(q_im)
            if fp is None:
                continue
            qg, qp, qd = fp[:3]
            q_art = fp[3] if len(fp) >= 4 else None
            cands = []
            for it in items:
                cos_sim = float(np.dot(qg, it["grid"]))
                if cos_sim < min_cos:
                    continue
                art_it = it.get("art_grid")
                if q_art is not None and art_it is not None:
                    art_cos = float(np.dot(q_art, art_it))
                    if art_cos < max(0.55, min_cos - 0.15):
                        continue
                ms = bf.match(qd, it["des"])
                good = [m for m in ms if m.distance <= 50]
                if len(good) >= min_good:
                    cands.append((cos_sim * len(good), cos_sim, good, it))
            cands.sort(key=lambda x: x[0], reverse=True)
            for _, cos_sim, good, it in cands[:5]:
                src_p = np.float32([qp[m.queryIdx] for m in good]).reshape(-1, 1, 2)
                dst_p = np.float32([it["pts"][m.trainIdx] for m in good]).reshape(-1, 1, 2)
                H, mask = cv2.findHomography(src_p, dst_p, cv2.RANSAC, 6.0)
                if H is None or mask is None:
                    continue
                inl_mask = mask.ravel().astype(bool)
                inl = int(inl_mask.sum())
                art_inl = int(np.sum(dst_p[inl_mask, 0, 1] >= 72.0)) if inl > 0 else 0
                min_art_inl = max(8, int(min_inliers * 0.35))
                if inl >= int(min_inliers) and (inl / float(len(good))) >= 0.45 and art_inl >= min_art_inl:
                    sc = (0.35 * float(max(0, inl - art_inl)) + 1.35 * float(art_inl)) * (0.4 + 0.6 * cos_sim)
                    verified.append((sc, it["norm"], it["title"], inl, cos_sim, rot_180))

        if not verified:
            return None
        by_norm = {}
        for rec in verified:
            by_norm.setdefault(rec[1], []).append(rec)
        best_norm = max(by_norm.keys(), key=lambda nk: sum(r[0] for r in by_norm[nk]))
        best_rep = max(by_norm[best_norm], key=lambda r: r[3])
        best_inl = int(best_rep[3])
        return {
            "title": best_rep[2],
            "conf": round(min(0.96, 0.72 + best_inl * 0.008), 3),
            "inliers": best_inl,
            "cos_sim": round(float(best_rep[4]), 3),
            "rotated_180": bool(best_rep[5]),
        }


def fuse_ocr_and_visual_cover(
    ocr_text: str,
    ocr_conf: float,
    visual_hit: dict,
    mode_key: str = "mode1",
    custom_rules: dict = None,
    subject_rules: dict = None,
    class_rules: dict = None,
) -> tuple[str, float, bool]:
    """Hợp nhất kết quả EasyOCR và VisualCoverBank; chỉ bổ sung khi OCR thiếu dữ kiện và chống xung đột môn/lớp."""
    txt = str(ocr_text or "").strip()
    conf = float(ocr_conf or 0.0)
    if not isinstance(visual_hit, dict) or not visual_hit.get("title"):
        return txt, conf, False

    v_title = str(visual_hit["title"]).strip()
    v_conf = float(visual_hit.get("conf", 0.85) or 0.85)

    cur_rule = fast_rule_2servo(
        txt,
        mode_key,
        custom_rules=custom_rules,
        subject_rules=subject_rules,
        class_rules=class_rules,
    ) if txt else None
    norm_t = normalize(txt) if txt else ""
    comp_t = text_compact(txt) if txt else ""
    ocr_gr = _extract_grade(norm_t, comp_t) if txt else None
    ocr_other_gr = _extract_other_grade(norm_t, comp_t) if txt else None
    if cur_rule is not None and (
        mode_key not in ("mode1", "mode4")
        or ocr_gr in ("10", "11", "12")
        or (cur_rule[0] == "REJECT" and bool(ocr_gr or ocr_other_gr))
    ):
        return txt, conf, False

    has_ocr_subj = _has_subject_cue(norm_t, comp_t) if txt else False
    ocr_subj = detect_subject_and_grade(txt)[0] if has_ocr_subj else "Khác & Truyện"
    vis_subj, vis_gr = detect_subject_and_grade(v_title)
    v_norm = normalize(v_title)
    v_comp = text_compact(v_title)
    vis_other_gr = _extract_other_grade(v_norm, v_comp)
    ocr_any_gr = ocr_gr if ocr_gr in ("10", "11", "12") else ocr_other_gr
    vis_any_gr = vis_gr if vis_gr in ("10", "11", "12") else vis_other_gr

    if has_ocr_subj and ocr_subj != "Khác & Truyện" and vis_subj != "Khác & Truyện" and ocr_subj != vis_subj:
        return txt, conf, False
    if ocr_any_gr and vis_any_gr and ocr_any_gr != vis_any_gr:
        return txt, conf, False

    merged_title = v_title
    if vis_gr == "Khác" and ocr_gr in ("10", "11", "12"):
        merged_title = f"{v_title} {ocr_gr}".strip()
    return merged_title, max(conf, v_conf), True




class CoverCNNClassifier:
    """Bộ phân loại ảnh bìa trực tiếp bằng MobileNetV3-Small (chạy offline < 15ms, hỗ trợ Mode 1/2/4/5/6)."""

    _GRADE_MAP = {0: ("1R", "10", "Lớp 10"), 1: ("2R", "11", "Lớp 11"), 2: ("PASS", "12", "Lớp 12"), 3: ("REJECT", "", "Ngoài 10–12")}
    _GROUP_MAP = {0: ("1R", "Tự nhiên"), 1: ("2R", "Xã hội"), 2: ("PASS", "Khác & Truyện")}
    _SUBJECT_LABELS = list(SUBJECT_MODE_CHOICES) + [SUBJECT_MODE_PASS_OTHER]
    _NORM_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
    _NORM_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)

    def warmup(self) -> bool:
        """Nạp sẵn model lên GPU/CPU và chạy 1 lượt nháp để tránh trễ ~2.6s ở cuốn sách đầu tiên."""
        if not self._ensure_loaded():
            return False
        try:
            torch = self._torch
            dummy = torch.zeros((1, 3, 192, 192), dtype=torch.float32, device=self._device)
            with torch.inference_mode():
                self._model(dummy)
            return True
        except (RuntimeError, ValueError, TypeError, AttributeError, OSError):
            return False

    def __init__(self, weights_path: str = None):
        from booksort.vision.local_models import training_path
        self.weights_path = weights_path or str(training_path("cover_mobilenetv3.pth", _core.BASE_DIR))
        self._lock = threading.Lock()
        self._model = None
        self._has_subject_head = False
        self._device = None
        self._torch = None
        self._failed = False

    def _ensure_loaded(self) -> bool:
        if self._model is not None:
            return True
        if self._failed or not os.path.isfile(self.weights_path):
            return False
        with self._lock:
            if self._model is not None:
                return True
            try:
                import torch
                import torch.nn as nn
                from torchvision.models import mobilenet_v3_small

                class _CoverCNNNet(nn.Module):
                    def __init__(self, num_subjects: int = 14):
                        super().__init__()
                        bb = mobilenet_v3_small(weights=None)
                        in_f = bb.classifier[0].in_features
                        bb.classifier = nn.Identity()
                        self.backbone = bb
                        self.shared = nn.Sequential(nn.Linear(in_f, 256), nn.Hardswish(), nn.Dropout(0.25))
                        self.head_grade = nn.Linear(256, 4)
                        self.head_group = nn.Linear(256, 3)
                        self.head_subject = nn.Linear(256, num_subjects)

                    def forward(self, x):
                        f = self.shared(self.backbone(x))
                        return self.head_grade(f), self.head_group(f), self.head_subject(f)

                dev = torch.device("cuda" if torch.cuda.is_available() else "cpu")
                ckpt = torch.load(self.weights_path, map_location=dev, weights_only=True)
                sd = ckpt.get("state_dict", ckpt)
                has_subj = "head_subject.weight" in sd
                net = _CoverCNNNet(num_subjects=len(self._SUBJECT_LABELS)).to(dev)
                net.load_state_dict(sd, strict=False)
                net.eval()
                self._torch = torch
                self._device = dev
                self._model = net
                self._has_subject_head = has_subj
                return True
            except (ImportError, OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError):
                self._failed = True
                return False

    def predict(self, img_bgr, mode_key: str = "mode1", min_conf: float = 0.85, subject_rules: dict = None, pre_cropped: bool = False):
        if img_bgr is None or getattr(img_bgr, "size", 0) == 0:
            return None
        if mode_key not in ("mode1", "mode2", "mode4", "mode5", "mode6"):
            return None
        if not self._ensure_loaded():
            return None
        if mode_key == "mode5" and not self._has_subject_head:
            return None
        try:
            torch = self._torch
            if pre_cropped:
                work_im = img_bgr
            else:
                ng = _core.extract_non_green_book_crop(img_bgr)
                if ng is not None and getattr(ng, "size", 0) > 0:
                    work_im = ng
                else:
                    tight = VisualCoverBank.extract_tight_book_crop(img_bgr, scan_zone="full")
                    work_im = tight if (tight is not None and getattr(tight, "size", 0) > 0) else img_bgr
            im = cv2.resize(work_im, (192, 192), interpolation=cv2.INTER_AREA)
            if im.ndim == 2:
                rgb = cv2.cvtColor(im, cv2.COLOR_GRAY2RGB)
            elif im.ndim == 3 and im.shape[2] == 4:
                rgb = cv2.cvtColor(im, cv2.COLOR_BGRA2RGB)
            else:
                rgb = cv2.cvtColor(im, cv2.COLOR_BGR2RGB)
            rgb = rgb.astype(np.float32) * (1.0 / 255.0)
            normed = (rgb - self._NORM_MEAN) / self._NORM_STD
            x = torch.from_numpy(normed.transpose(2, 0, 1)).unsqueeze(0).to(self._device)
            with torch.inference_mode():
                og, om, osb = self._model(x)
                if mode_key == "mode5":
                    probs = torch.softmax(osb, dim=1)[0]
                    idx = int(probs.argmax().item())
                    conf = float(probs[idx].item())
                    if conf < float(min_conf):
                        return None
                    subj_name = self._SUBJECT_LABELS[idx] if idx < len(self._SUBJECT_LABELS) else SUBJECT_MODE_PASS_OTHER
                    if subj_name == SUBJECT_MODE_PASS_OTHER:
                        sr = normalize_subject_rules(subject_rules)
                        if sr["bin3_subject"] == SUBJECT_MODE_PASS_OTHER:
                            return {"bin": "PASS", "subject": subj_name, "label": f"Môn khác ({subj_name})", "conf": conf}
                        return {"bin": "REJECT", "subject": subj_name, "label": f"Ngoài 3 môn ({subj_name}) → Đi lùi", "conf": conf}
                    r5 = fast_rule_2servo(subj_name, "mode5", subject_rules=subject_rules)
                    if r5:
                        return {"bin": r5[0], "subject": subj_name, "label": r5[1], "conf": conf}
                    return {"bin": "REJECT", "subject": subj_name, "label": f"Ngoài 3 môn ({subj_name}) → Đi lùi", "conf": conf}
                if mode_key == "mode2":
                    probs = torch.softmax(om, dim=1)[0]
                    idx = int(probs.argmax().item())
                    conf = float(probs[idx].item())
                    if conf < float(min_conf):
                        return None
                    bin_c, grp = self._GROUP_MAP[idx]
                    return {"bin": bin_c, "label": grp, "conf": conf}
                probs = torch.softmax(og, dim=1)[0]
                idx = int(probs.argmax().item())
                conf = float(probs[idx].item())
                if conf < float(min_conf):
                    return None
                bin_c, gr_num, gr_lbl = self._GRADE_MAP[idx]
                return {"bin": bin_c, "grade": gr_num, "label": gr_lbl, "conf": conf}
        except (cv2.error, RuntimeError, ValueError, TypeError, KeyError, IndexError, AttributeError):
            return None

