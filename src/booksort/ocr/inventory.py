# -*- coding: utf-8 -*-
"""Headless textbook inventory counter synchronized with inventory.json."""

from __future__ import annotations

import csv
import json
import logging
import os
import re
import threading
import unicodedata

from booksort.core.io_utils import atomic_write_json as atomic_save_json


def _core():
    from booksort.ocr import core as _c
    return _c

_LOG = logging.getLogger(__name__)


# ============================ QUẢN LÝ BẢNG KIỂM KÊ (MODE 4) ============================
class InventoryManager:
    SUBJECTS = [
        "Toán", "Ngữ Văn", "Tiếng Anh", "Vật Lí", "Hóa Học", "Sinh Học",
        "Lịch Sử", "Địa Lí", "GDKT & PL", "Tin Học", "Công Nghệ",
        "HĐTN & HN", "GDQP & AN", "Khác & Truyện",
    ]
    GRADES = ["10", "11", "12", "Khác"]

    def __init__(self, filepath):
        self.filepath = filepath
        self.lock = threading.RLock()
        self.data = {s: {g: 0 for g in self.GRADES} for s in self.SUBJECTS}
        self._last_mtime = 0.0
        self._load()

    def _read_mtime(self) -> float:
        try:
            return os.path.getmtime(self.filepath) if os.path.exists(self.filepath) else 0.0
        except OSError:
            return 0.0

    def _load(self):
        with self.lock:
            new_data = {s: {g: 0 for g in self.GRADES} for s in self.SUBJECTS}
            if os.path.exists(self.filepath):
                try:
                    with open(self.filepath, "r", encoding="utf-8") as f:
                        d = json.load(f)
                        if isinstance(d, dict):
                            for s in self.SUBJECTS:
                                if isinstance(d.get(s), dict):
                                    for g in self.GRADES:
                                        new_data[s][g] = max(0, int(d[s].get(g, 0) or 0))
                except (OSError, json.JSONDecodeError, ValueError, TypeError):
                    _LOG.debug("Bỏ qua lỗi (%s:689)", __name__, exc_info=True)
            self.data = new_data
            self._last_mtime = self._read_mtime()

    def snapshot(self) -> dict:
        with self.lock:
            return {s: dict(counts) for s, counts in self.data.items()}

    def reload_if_changed(self) -> bool:
        """Tải lại inventory.json nếu tiến trình khác (Web Dashboard) vừa cập nhật."""
        with self.lock:
            cur_mt = self._read_mtime()
            if cur_mt > (self._last_mtime + 1e-6):
                self._load()
                return True
            return False

    def _save(self):
        atomic_save_json(self.filepath, self.data)
        self._last_mtime = self._read_mtime()

    @classmethod
    def _resolve_subject(cls, raw_subject: str) -> str:
        raw = str(raw_subject or "").strip()
        if not raw:
            return "Khác & Truyện"
        if raw in cls.SUBJECTS:
            return raw
        _c = _core()
        norm = _c.normalize(raw)
        comp = _c.text_compact(raw)
        for s in cls.SUBJECTS:
            if _c.normalize(s) == norm or _c.text_compact(s) == comp:
                return s
        for name, kws in _c.SUBJECT_PATTERNS:
            if name in cls.SUBJECTS and any(_c._has_kw(norm, comp, kw) for kw in kws):
                return name
        return "Khác & Truyện"

    def add(self, subject: str, grade: str, amount: int = 1) -> bool:
        with self.lock:
            subj = self._resolve_subject(subject)
            m_gr = re.search(r"\b(10|11|12)\b", str(grade or ""))
            gr = m_gr.group(1) if m_gr else "Khác"
            self.data[subj][gr] = max(0, self.data[subj][gr] + amount)
            self._save()
            return True

    def set_val(self, subject: str, grade: str, val: int):
        with self.lock:
            subj = self._resolve_subject(subject)
            if subj in self.data and grade in self.GRADES:
                self.data[subj][grade] = max(0, int(val))
                self._save()

    def reset(self):
        with self.lock:
            self.data = {s: {g: 0 for g in self.GRADES} for s in self.SUBJECTS}
            self._save()

    def export_csv(self, export_path: str) -> bool:
        try:
            with self.lock:
                with open(export_path, "w", encoding="utf-8-sig", newline="") as f:
                    writer = csv.writer(f)
                    writer.writerow(["Môn Học", "Lớp 10", "Lớp 11", "Lớp 12", "Khác", "Tổng Số Lượng"])
                    grand_total = 0
                    for s in self.SUBJECTS:
                        c10 = self.data[s]["10"]
                        c11 = self.data[s]["11"]
                        c12 = self.data[s]["12"]
                        c_other = self.data[s]["Khác"]
                        tot = c10 + c11 + c12 + c_other
                        grand_total += tot
                        writer.writerow([s, c10, c11, c12, c_other, tot])
                    writer.writerow(["TỔNG CỘNG", "", "", "", "", grand_total])
            return True
        except (OSError, csv.Error, ValueError, TypeError):
            return False

