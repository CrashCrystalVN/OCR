#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
library_digitization.py - Bộ mô-đun Số hóa Thư viện Toàn diện (4 Trụ cột) cho BookSortAI:
  1. Quản lý Đợt nhập kho từ Hóa đơn PDF & Đối soát Số lượng thực quét vs Hóa đơn + Cấp phát ĐKCB liên tục.
  2. Quét mã vạch ISBN-13 / ĐKCB (cv2.barcode) + Trích xuất Trang lưu chiểu CIP + Hợp nhất biên mục SLiMS.
  3. Sinh mã vạch Code128-B chuẩn ISO/IEC 15417 & Xuất PDF A4 in tem Nhãn gáy + Mã vạch ĐKCB (PyMuPDF).
  4. Hỗ trợ chế độ Bàn quét thủ thư (không cần băng tải), Mượn/Trả 1 chạm & Phân loại kệ DDC cho OPAC.
"""

from __future__ import annotations

import copy
import difflib
import json
import os
import re
import threading
import time
import unicodedata
from typing import Any

import cv2
import numpy as np

from booksort.library import slims_exporter as sx
from booksort.core.io_utils import atomic_write_json, file_lock
from booksort.library.dkcb_utils import (
    collect_dkcb_codes,
    format_dkcb_code,
    format_dkcb_segments,
    normalize_isbn,
    parse_dkcb_code,
)
import logging

_LOG = logging.getLogger(__name__)


# ==============================================================================
# TRỤ CỘT 1: QUẢN LÝ ĐỢT NHẬP KHO, ĐỐI SOÁT HÓA ĐƠN & CẤP SỐ ĐKCB LIÊN TỤC
# ==============================================================================
class InvoiceBatchManager:
    """Lưu trữ trạng thái đợt nhập kho hóa đơn, tiền tố ĐKCB, số sổ ĐKTQ và đối soát kho."""

    def __init__(self, base_dir: str):
        self.base_dir = os.path.abspath(base_dir or os.getcwd())
        self.state_path = os.path.join(self.base_dir, "slims_batch_state.json")
        self._lock = threading.Lock()
        self._state = self._load_state()

    def _default_state(self) -> dict:
        return {
            "so_so_dktq": "",
            "dkcb_prefix": "GK",
            "next_dkcb_seq": 1,
            "dkcb_settings_rev": 0,
            "operation_mode": "conveyor",  # "conveyor" | "desk_scan"
            "school_name": "",
            "header": {
                "invoice_no": "",
                "invoice_date": "",
                "supplier": "",
                "supply_source": "",
                "dkcb_prefix": "GK",
                "total_qty": 0,
                "total_amount": 0,
            },
            "items": [],
            "batches_history": [],
            "dktq_registry": {},
        }

    def _load_state(self) -> dict:
        default = self._default_state()
        if not os.path.isfile(self.state_path):
            return default
        try:
            with open(self.state_path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                default.update({k: v for k, v in raw.items() if k in default})
                if not isinstance(default.get("items"), list):
                    default["items"] = []
                if not isinstance(default.get("header"), dict):
                    default["header"] = dict(self._default_state()["header"])
                if not isinstance(default.get("dktq_registry"), dict):
                    default["dktq_registry"] = {}
                cur_dktq = str(default.get("so_so_dktq") or "").strip()
                if cur_dktq and cur_dktq not in default["dktq_registry"]:
                    hdr_d = default["header"]
                    its_d = default["items"]
                    default["dktq_registry"][cur_dktq] = {
                        "so_so_dktq": cur_dktq,
                        "invoice_no": hdr_d.get("invoice_no", ""),
                        "invoice_date": hdr_d.get("invoice_date", ""),
                        "supplier": hdr_d.get("supplier", ""),
                        "supply_source": hdr_d.get("supply_source", ""),
                        "total_qty": sum(int(it.get("qty") or 0) for it in its_d),
                        "items": [dict(it) for it in its_d],
                    }
        except (OSError, json.JSONDecodeError, ValueError, TypeError, KeyError):
            _LOG.debug("Bỏ qua lỗi (%s:105)", __name__, exc_info=True)
        return default

    def _save_state_unlocked(self):
        try:
            os.makedirs(self.base_dir, exist_ok=True)
            return bool(atomic_write_json(self.state_path, self._state, indent=2, ensure_ascii=False))
        except (OSError, ValueError, TypeError):
            _LOG.debug("Bỏ qua lỗi ghi trạng thái batch (%s:116)", __name__, exc_info=True)
            return False

    def _sync_dkcb_sequence_sqlite(self, next_seq: int) -> bool:
        """Đồng bộ mốc next_dkcb_seq xuống SQLite để thay đổi từ update_settings() có hiệu lực ngay."""
        import sqlite3
        os.makedirs(self.base_dir, exist_ok=True)
        seq_db = os.path.join(self.base_dir, "dkcb_sequence.sqlite")
        seq_conn = sqlite3.connect(seq_db, timeout=10.0, isolation_level=None)
        try:
            seq_conn.execute("PRAGMA journal_mode=WAL")
            seq_conn.execute(
                "CREATE TABLE IF NOT EXISTS dkcb_seq (name TEXT PRIMARY KEY, next_seq INTEGER NOT NULL)"
            )
            seq_conn.execute("BEGIN IMMEDIATE")
            seq_conn.execute(
                "INSERT INTO dkcb_seq(name, next_seq) VALUES ('dkcb', ?) "
                "ON CONFLICT(name) DO UPDATE SET next_seq = excluded.next_seq",
                (max(1, int(next_seq)),),
            )
            seq_conn.execute("COMMIT")
            return True
        except Exception:
            try:
                seq_conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            seq_conn.close()

    def get_state(self) -> dict:
        with self._lock:
            return json.loads(json.dumps(self._state))

    def update_settings(
        self,
        so_so_dktq: str | None = None,
        dkcb_prefix: str | None = None,
        next_dkcb_seq: int | None = None,
        operation_mode: str | None = None,
        school_name: str | None = None,
    ) -> dict:
        with self._lock:
            with file_lock(self.state_path):
                if os.path.isfile(self.state_path):
                    try:
                        self._state = self._load_state()
                    except (OSError, json.JSONDecodeError, ValueError, TypeError, KeyError):
                        _LOG.debug("Bỏ qua lỗi đọc lại trạng thái batch (%s:142)", __name__, exc_info=True)
                if so_so_dktq is not None:
                    self._state["so_so_dktq"] = str(so_so_dktq).strip()[:40]
                if dkcb_prefix is not None:
                    p = re.sub(r"[^A-Za-z0-9]", "", str(dkcb_prefix).strip().upper())[:6]
                    if p:
                        self._state["dkcb_prefix"] = p
                        self._state["header"]["dkcb_prefix"] = p
                        self._state["dkcb_settings_rev"] = int(self._state.get("dkcb_settings_rev") or 0) + 1
                if next_dkcb_seq is not None:
                    try:
                        next_seq_val = max(1, int(next_dkcb_seq))
                    except (TypeError, ValueError):
                        _LOG.debug("Bỏ qua lỗi (%s:142)", __name__, exc_info=True)
                    else:
                        self._state["next_dkcb_seq"] = next_seq_val
                        self._state["dkcb_settings_rev"] = int(self._state.get("dkcb_settings_rev") or 0) + 1
                        self._sync_dkcb_sequence_sqlite(next_seq_val)
                if operation_mode in ("conveyor", "desk_scan"):
                    self._state["operation_mode"] = operation_mode
                if school_name is not None and str(school_name).strip():
                    self._state["school_name"] = str(school_name).strip()[:60]
                self._save_state_unlocked()
                return json.loads(json.dumps(self._state))

    def load_invoice_pdf(self, pdf_bytes: bytes, so_so_dktq: str = "", prefix: str = "") -> dict:
        return self.load_voucher_file("invoice.pdf", pdf_bytes, so_so_dktq=so_so_dktq, prefix=prefix)

    def load_voucher_file(self, filename: str, file_bytes: bytes, so_so_dktq: str = "", prefix: str = "") -> dict:
        parsed = sx.parse_invoice_file_bytes(filename, file_bytes)
        items = parsed.get("items") or []
        if not items:
            raise ValueError(f"Không trích xuất được dòng hàng nào từ tệp chứng từ ({filename})")
        hdr = parsed.get("header") or {}
        with self._lock, file_lock(self.state_path):
            self._state = self._load_state()
            eff_dktq = str(so_so_dktq or hdr.get("dktq_no") or "").strip()[:40]
            if eff_dktq:
                self._state["so_so_dktq"] = eff_dktq
            if prefix:
                p = re.sub(r"[^A-Za-z0-9]", "", str(prefix).strip().upper())[:6]
                if p:
                    self._state["dkcb_prefix"] = p
            hdr["dkcb_prefix"] = self._state["dkcb_prefix"]
            hdr["total_qty"] = sum(int(it.get("qty") or 0) for it in items)
            hdr["total_amount"] = sum(int(it.get("amount") or (int(it.get("qty") or 0) * int(it.get("price") or 0))) for it in items)
            self._state["header"] = hdr
            self._state["items"] = items
            reg = self._state.setdefault("dktq_registry", {})
            active_dktq = str(self._state.get("so_so_dktq") or "").strip()
            # Gom nhóm các dòng có cùng số ĐKTQ riêng (nếu file có cột ĐKTQ)
            grouped: dict[str, list[dict]] = {}
            for it in items:
                k = str(it.get("dktq_no") or active_dktq).strip()
                if k:
                    grouped.setdefault(k, []).append(it)
            if not grouped and active_dktq:
                grouped[active_dktq] = items
            for dktq_key, grp_items in grouped.items():
                first_it = grp_items[0]
                reg[dktq_key] = {
                    "so_so_dktq": dktq_key,
                    "invoice_no": first_it.get("invoice_no") or hdr.get("invoice_no", ""),
                    "invoice_date": first_it.get("invoice_date") or hdr.get("invoice_date", ""),
                    "supplier": first_it.get("supplier") or hdr.get("supplier", ""),
                    "supply_source": first_it.get("supply_source") or hdr.get("supply_source", ""),
                    "total_qty": sum(int(x.get("qty") or 0) for x in grp_items),
                    "items": [dict(x) for x in grp_items],
                }
            from booksort.library import standards as lstd
            imp_yr, sch_yr = lstd.infer_school_year(hdr.get("invoice_date", ""), self._state.get("so_so_dktq", ""))
            hist = list(self._state.get("batches_history") or [])
            hist.append({
                "invoice_no": hdr.get("invoice_no", ""),
                "invoice_date": hdr.get("invoice_date", ""),
                "import_year": imp_yr,
                "school_year": sch_yr,
                "so_so_dktq": self._state.get("so_so_dktq", ""),
                "titles_count": len(items),
                "copies_count": hdr["total_qty"],
                "total_amount": hdr["total_amount"],
                "source_file": os.path.basename(filename or ""),
            })
            self._state["batches_history"] = hist[-50:]
            self._save_state_unlocked()
            return json.loads(json.dumps(self._state))

    def lookup_by_dktq(self, so_so_dktq: str, title: str = "") -> dict:
        """Từ Số sổ ĐKTQ (+ tùy chọn Nhan đề) tra ra Số & Ngày chứng từ, Nhà/Nguồn cung cấp và Số bản."""
        q = str(so_so_dktq or "").strip()
        if not q:
            return {"found": False, "so_so_dktq": ""}
        with self._lock:
            reg = self._state.get("dktq_registry") or {}
            entry = reg.get(q)
            if entry is None:
                q_low = q.lower()
                for k, v in reg.items():
                    if k.lower() == q_low or q_low in k.lower():
                        entry = v
                        break
            if entry is None:
                return {"found": False, "so_so_dktq": q}
            items = list(entry.get("items") or [])
            matched_item = None
            if title and items:
                matched_item = sx.match_scanned_book_to_invoice(title, items)
            copy_count = (
                int(matched_item.get("qty") or 0)
                if matched_item
                else int(entry.get("total_qty") or sum(int(x.get("qty") or 0) for x in items))
            )
            return {
                "found": True,
                "so_so_dktq": entry.get("so_so_dktq", q),
                "invoice_no": entry.get("invoice_no", ""),
                "invoice_date": entry.get("invoice_date", ""),
                "supplier": entry.get("supplier", ""),
                "supply_source": entry.get("supply_source", ""),
                "copy_count": copy_count,
                "total_qty": int(entry.get("total_qty") or 0),
                "titles_count": len(items),
                "matched_item": {
                    "raw_title": matched_item.get("raw_title", ""),
                    "qty": int(matched_item.get("qty") or 0),
                    "price": int(matched_item.get("price") or 0),
                } if matched_item else None,
            }

    def peek_next_dkcb(self, copy_count: int = 1) -> dict:
        """Xem trước dải Số ĐKCB & Mã Đoạn kế tiếp mà chưa tăng bộ đếm."""
        with self._lock:
            prefix = str(self._state.get("dkcb_prefix") or "GK").strip().upper() or "GK"
            seq = max(1, int(self._state.get("next_dkcb_seq") or 1))
        cnt = max(1, int(copy_count or 1))
        first = f"{prefix}{seq:05d}"
        return {
            "dkcb_prefix": prefix,
            "start_seq": seq,
            "dkcb_first": first,
            "dkcb_range": sx.format_dkcb_range(first, cnt),
            "next_dkcb_seq": seq + cnt,
        }

    def allocate_dkcb_range(self, copy_count: int = 1, prefix: str = "", digit_width: int = 5) -> dict:
        """Cấp phát chính thức dải Số ĐKCB (vd GK00001..GK00009) và tăng next_dkcb_seq.

        Khóa liên tiến trình + đọc lại trạng thái mới nhất để desktop và web không cấp trùng.
        """
        cnt = max(1, int(copy_count or 1))
        width = max(1, int(digit_width or 5))
        import sqlite3
        with self._lock:
            os.makedirs(self.base_dir, exist_ok=True)
            with file_lock(self.state_path):
                if os.path.isfile(self.state_path):
                    try:
                        self._state = self._load_state()
                    except (OSError, json.JSONDecodeError, ValueError, TypeError):
                        pass
                eff_prefix = str(prefix or self._state.get("dkcb_prefix") or "GK").strip().upper() or "GK"
                seq_db = os.path.join(self.base_dir, "dkcb_sequence.sqlite")
                seq_conn = sqlite3.connect(seq_db, timeout=10.0, isolation_level=None)
                try:
                    seq_conn.execute("PRAGMA journal_mode=WAL")
                    seq_conn.execute(
                        "CREATE TABLE IF NOT EXISTS dkcb_seq (name TEXT PRIMARY KEY, next_seq INTEGER NOT NULL)"
                    )
                    seq_conn.execute("BEGIN IMMEDIATE")
                    row_seq = seq_conn.execute("SELECT next_seq FROM dkcb_seq WHERE name = 'dkcb'").fetchone()
                    db_seq = int(row_seq[0]) if row_seq else 1
                    state_seq = int(self._state.get("next_dkcb_seq") or 1)
                    seq = max(1, db_seq, state_seq)
                    seq_conn.execute(
                        "INSERT INTO dkcb_seq(name, next_seq) VALUES ('dkcb', ?) "
                        "ON CONFLICT(name) DO UPDATE SET next_seq = excluded.next_seq",
                        (seq + cnt,),
                    )
                    seq_conn.execute("COMMIT")
                except Exception:
                    try:
                        seq_conn.execute("ROLLBACK")
                    except sqlite3.Error:
                        pass
                    raise
                finally:
                    seq_conn.close()
                first = f"{eff_prefix}{seq:0{width}d}"
                dkcb_list = [f"{eff_prefix}{i:0{width}d}" for i in range(seq, seq + cnt)]
                self._state["next_dkcb_seq"] = seq + cnt
                # File JSON là bản sao giao diện; SQLite dkcb_sequence.sqlite vẫn là nguồn cấp số chính
                self._save_state_unlocked()

        return {
            "dkcb_prefix": eff_prefix,
            "start_seq": seq,
            "dkcb_first": first,
            "dkcb_range": sx.format_dkcb_range(first, cnt),
            "dkcb_list": dkcb_list,
            "next_dkcb_seq": seq + cnt,
        }

    def reconcile_with_db(self, db: Any) -> dict:
        """Đối soát số lượng sách đã quét/lưu trong LibraryDB với danh mục hóa đơn hiện hành."""
        st = self.get_state()
        items = st.get("items") or []
        hdr = st.get("header") or {}

        scanned_by_code: dict[str, int] = {}
        unmatched_count = 0

        with db.transaction() as conn:
            book_rows = conn.execute(
                "SELECT title, total_copies FROM books WHERE COALESCE(source, '') != 'seed_cover'"
            ).fetchall()
            seen_titles = set()
            for r in book_rows:
                t = str(r["title"] or "").strip()
                if not t:
                    continue
                seen_titles.add(sx._norm_text(t))
                qty = max(1, int(r["total_copies"] or 1))
                m = sx.match_scanned_book_to_invoice(t, items)
                if m and m.get("code"):
                    c = str(m["code"])
                    scanned_by_code[c] = scanned_by_code.get(c, 0) + qty
                else:
                    unmatched_count += qty

            scan_rows = conn.execute(
                "SELECT ocr_text, COUNT(*) AS cnt FROM scans "
                "WHERE bin IN ('1R', '2R', 'PASS') AND COALESCE(TRIM(ocr_text), '') != '' "
                "AND book_id IS NULL GROUP BY LOWER(TRIM(ocr_text))"
            ).fetchall()
            for sr in scan_rows:
                t = str(sr["ocr_text"] or "").strip()
                nt = sx._norm_text(t)
                if not nt or nt in seen_titles:
                    continue
                cnt = max(1, int(sr["cnt"] or 1))
                m = sx.match_scanned_book_to_invoice(t, items)
                if m and m.get("code"):
                    c = str(m["code"])
                    scanned_by_code[c] = scanned_by_code.get(c, 0) + cnt
                else:
                    unmatched_count += cnt

        rows_out = []
        tot_expected = 0
        tot_scanned_matched = 0
        done_titles = 0
        for idx, it in enumerate(items, start=1):
            code = str(it.get("code") or "")
            exp_q = int(it.get("qty") or 0)
            sc_q = int(scanned_by_code.get(code, 0))
            diff = sc_q - exp_q
            if sc_q == 0:
                status = "Chưa quét"
            elif diff == 0:
                status = "Đủ"
                done_titles += 1
            elif diff < 0:
                status = f"Thiếu {abs(diff)}"
            else:
                status = f"Dư +{diff}"
            tot_expected += exp_q
            tot_scanned_matched += min(sc_q, exp_q) if exp_q > 0 else sc_q
            rows_out.append({
                "stt": it.get("stt", idx),
                "raw_title": it.get("raw_title", ""),
                "code": code,
                "price": int(it.get("price") or 0),
                "expected_qty": exp_q,
                "scanned_qty": sc_q,
                "diff": diff,
                "status": status,
            })

        return {
            "header": hdr,
            "settings": {
                "so_so_dktq": st.get("so_so_dktq", ""),
                "dkcb_prefix": st.get("dkcb_prefix", ""),
                "next_dkcb_seq": int(st.get("next_dkcb_seq") or 1),
                "operation_mode": st.get("operation_mode", "conveyor"),
                "school_name": st.get("school_name", ""),
            },
            "summary": {
                "total_titles": len(rows_out),
                "completed_titles": done_titles,
                "total_expected_copies": tot_expected,
                "total_scanned_copies": sum(scanned_by_code.values()),
                "matched_copies": tot_scanned_matched,
                "unmatched_copies": unmatched_count,
                "total_amount": sum(int(it.get("qty") or 0) * int(it.get("price") or 0) for it in items),
            },
            "items": rows_out,
        }


# ==============================================================================
# TRỤ CỘT 2: QUÉT MÃ VẠCH ISBN-13 / ĐKCB + TRANG LƯU CHIỂU CIP + BIÊN MỤC
# ==============================================================================
def validate_isbn13(code: str) -> bool:
    digits = re.sub(r"[^0-9]", "", str(code or ""))
    if len(digits) != 13 or not digits.startswith(("978", "979")):
        return False
    total = sum((int(d) * (1 if i % 2 == 0 else 3)) for i, d in enumerate(digits[:12]))
    chk = (10 - (total % 10)) % 10
    return chk == int(digits[12])


def validate_isbn10(code: str) -> bool:
    cleaned = re.sub(r"[^0-9Xx]", "", str(code or "")).upper()
    if len(cleaned) != 10:
        return False
    if not cleaned[:9].isdigit() or (not cleaned[9].isdigit() and cleaned[9] != "X"):
        return False
    total = sum((10 - i) * (10 if ch == "X" else int(ch)) for i, ch in enumerate(cleaned))
    return (total % 11) == 0


_PUB_BOILERPLATE_TOKENS = frozenset({
    "nha", "xuat", "ban", "nxb", "viet", "nam", "cong", "ty", "tnhh", "cp",
    "publishing", "press", "house",
})


def _publishers_conflict(pub_a: str, pub_b: str) -> bool:
    ta = {t for t in sx._norm_text(pub_a).split() if t and t not in _PUB_BOILERPLATE_TOKENS}
    tb = {t for t in sx._norm_text(pub_b).split() if t and t not in _PUB_BOILERPLATE_TOKENS}
    return bool(ta and tb and ta.isdisjoint(tb))


_VALID_PUB_MARKERS = (
    "nha xuat ban", "nxb", "press", "publishing", "publisher", "wiley",
    "pearson", "norton", "penguin", "harper", "cambridge", "oxford",
    "macmillan", "springer", "elsevier", "megabook", "alphabooks",
)


def _prefer_ext_publisher_over_garbled(vis_pub: str, ext_pub: str) -> bool:
    if not vis_pub or not ext_pub:
        return False
    vn = sx._norm_text(vis_pub)
    en = sx._norm_text(ext_pub)
    if not vn or not en or vn == en:
        return False
    has_valid = any(k in vn for k in _VALID_PUB_MARKERS) and "bai hoc" not in vn
    if has_valid:
        return False
    return (
        difflib.SequenceMatcher(None, vn, en).ratio() >= 0.55
        or ("quoc gia" in vn and "quoc gia" in en)
    )


def _is_near_duplicate_author(a: str, b: str) -> bool:
    na = sx._norm_text(a)
    nb = sx._norm_text(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    ta = na.split()
    tb = nb.split()
    if len(ta) >= 3 and len(ta) == len(tb) and ta[-2:] == tb[-2:]:
        return True
    if len(ta) == len(tb) and difflib.SequenceMatcher(None, na, nb).ratio() >= 0.80:
        diff_cnt = sum(1 for x, y in zip(ta, tb, strict=True) if x != y)
        if diff_cnt <= 1:
            return True
    return False


def _isbn_matches_publisher_safe(isbn_digits: str, publisher: str) -> bool:
    try:
        from booksort.vision.gemini_vision import _isbn_matches_publisher
        return _isbn_matches_publisher(isbn_digits, publisher)
    except (ImportError, AttributeError, ValueError, TypeError):
        return True


def _normalize_valid_isbn(code: str) -> str:
    cleaned = re.sub(r"[^0-9Xx]", "", str(code or "")).upper()
    if len(cleaned) == 13 and validate_isbn13(cleaned):
        return cleaned
    if len(cleaned) == 10 and validate_isbn10(cleaned):
        return cleaned
    return ""


def decode_isbn_barcode(img_bgr) -> dict | None:
    """
    Quét mã vạch ISBN-13 / EAN-13 hoặc mã ĐKCB (GK00001) từ ảnh camera bằng cv2.barcode + QR fallback.
    """
    if img_bgr is None or getattr(img_bgr, "size", 0) == 0:
        return None
    det = cv2.barcode.BarcodeDetector() if hasattr(cv2, "barcode") else None
    qr_det = cv2.QRCodeDetector()

    candidates = [img_bgr]
    try:
        if img_bgr.ndim == 3 and img_bgr.shape[2] == 4:
            gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGRA2GRAY)
        elif img_bgr.ndim == 3:
            gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY)
        else:
            gray = img_bgr
        clahe = cv2.createCLAHE(clipLimit=2.2, tileGridSize=(8, 8)).apply(gray)
        candidates.append(gray)
        candidates.append(clahe)
    except (cv2.error, ValueError, TypeError, AttributeError):
        _LOG.debug("Bỏ qua lỗi (%s:411)", __name__, exc_info=True)

    for im in candidates:
        if det is not None:
            try:
                ok, decoded_info, decoded_type, _ = det.detectAndDecodeWithType(im)
            except (cv2.error, AttributeError, TypeError, ValueError):
                try:
                    res = det.detectAndDecode(im)
                    decoded_info = res[0] if isinstance(res, tuple) else res
                    decoded_type = []
                    ok = bool(decoded_info)
                except (cv2.error, AttributeError, TypeError, ValueError):
                    ok, decoded_info, decoded_type = False, [], []
            if ok and decoded_info:
                for idx, val in enumerate(decoded_info):
                    raw = str(val or "").strip()
                    if not raw:
                        continue
                    digits = re.sub(r"[^0-9]", "", raw)
                    if validate_isbn13(digits):
                        return {"raw": raw, "type": "isbn13", "isbn": digits, "dkcb": ""}
                    if re.fullmatch(r"[A-Za-z]{1,4}\d{4,7}", raw):
                        return {"raw": raw, "type": "dkcb", "isbn": "", "dkcb": raw.upper()}
                    btype = str(decoded_type[idx]) if idx < len(decoded_type) else "barcode"
                    return {"raw": raw, "type": btype.lower(), "isbn": "", "dkcb": ""}
        try:
            q_txt, _, _ = qr_det.detectAndDecode(im)
            if q_txt:
                q_clean = str(q_txt).strip()
                digits = re.sub(r"[^0-9]", "", q_clean)
                if validate_isbn13(digits):
                    return {"raw": q_clean, "type": "isbn13", "isbn": digits, "dkcb": ""}
                if re.fullmatch(r"[A-Za-z]{1,4}\d{4,7}", q_clean):
                    return {"raw": q_clean, "type": "dkcb", "isbn": "", "dkcb": q_clean.upper()}
        except (cv2.error, AttributeError, TypeError, ValueError):
            _LOG.debug("Bỏ qua lỗi (%s:447)", __name__, exc_info=True)
    return None


def _strip_trailing_cm(val: str) -> str:
    """Strip a trailing 'cm' unit (case-insensitive) in O(1) without regex backtracking."""
    s = str(val or "").strip()
    if s.lower().endswith("cm"):
        s = s[:-2].rstrip()
    return s


def _sanitize_log_value(val: object) -> str:
    """Strip CR/LF characters before logging user- or OCR-derived strings."""
    return str(val).replace("\r", " ").replace("\n", " ")


def parse_cip_text(raw_text: str) -> dict:
    """
    Trích xuất thông tin biên mục từ Trang lưu chiểu (CIP - Biên mục trên xuất bản phẩm)
    hoặc trang bản quyền sách Việt Nam. Không tự bịa thông tin không có trong văn bản.
    """
    txt = str(raw_text or "").strip()
    if not txt:
        return {}
    out: dict[str, str] = {}

    # ISBN (13 hoặc 10 số có gạch ngang, giữ ký tự 'X' và kiểm tra checksum; không ăn sang dòng sau)
    m_isbn = re.search(r"ISBN[ \t]*(?:[:\-][ \t]*)?([0-9][0-9\- ]{8,17}[0-9Xx])", txt, flags=re.I)
    if m_isbn:
        valid_i = _normalize_valid_isbn(m_isbn.group(1))
        if valid_i:
            out["isbn"] = valid_i

    # Số trang (vd: 176 tr. ; 24 cm hoặc 176 trang)
    m_pg = re.search(r"\b(\d{2,4})\s*(?:tr\.|trang\b)", txt, flags=re.I)
    if m_pg:
        out["page_count"] = m_pg.group(1)

    # Khổ cỡ (vd: 24 cm, 17 x 24 cm, 16x24cm, 14,5 x 20,5 cm)
    m_sz = re.search(r"\b(\d{1,2}(?:[.,]\d)?(?:\s*[x×]\s*\d{1,2}(?:[.,]\d)?)?)\s*cm\b", txt, flags=re.I)
    if m_sz:
        sz_parts = [p.strip() for p in re.split(r"[x×]", m_sz.group(1).replace(",", "."), flags=re.I)]
        norm_sz = " x ".join(sz_parts)
        out["size_cm"] = norm_sz

    # Nơi XB & Nhà XB & Năm XB (vd: H. : Giáo dục Việt Nam, 2024 hoặc NXB Giáo dục, 2025)
    m_pub_line = re.search(
        r"(?:(H\.|Hà Nội|TP\.?\s*HCM|Đà Nẵng)\s*[:\-]\s*)?(?:NXB|Nhà xuất bản)\s+([^,\n;]{3,60}?)(?:,\s*(?:năm\s*)?(20\d{2}|19\d{2}))?(?=[,\n;.]|$)",
        txt,
        flags=re.I,
    )
    if m_pub_line:
        if m_pub_line.group(1):
            out["publish_place"] = m_pub_line.group(1).strip()
        out["publisher"] = m_pub_line.group(2).strip(" .:-")
        if m_pub_line.group(3):
            out["publish_year"] = m_pub_line.group(3)

    if "publish_year" not in out:
        m_yr = re.search(r"(?:Năm\s*(?:xuất bản|XB)|In\s*năm)\s*(?:[:\-]\s*)?(19\d{2}|20\d{2})", txt, flags=re.I)
        if m_yr:
            out["publish_year"] = m_yr.group(1)

    # Mã phân loại DDC (vd: DDC 510 hoặc 510.712 hoặc 512 -dc23)
    m_ddc = re.search(r"(?:DDC|Mã\s*P\.?Loại|Phân loại)\s*(?:[:\-]\s*)?(\d{3}(?:\.\d{1,4})?)", txt, flags=re.I)
    if not m_ddc:
        m_ddc = re.search(r"\b(\d{3}(?:\.\d{1,4})?)\s*[-–]\s*dc\d{2}\b", txt, flags=re.I)
    if m_ddc:
        out["ddc"] = m_ddc.group(1)

    # Tác giả / Đồng tác giả (từ dòng "Tác giả:", "Chủ biên:", hoặc phần "/ Tên tác giả" trong chuẩn ISBD)
    m_co = re.search(r"(?:Đồng tác giả|Chủ biên|Biên soạn)\s*[:\-]\s*([^\n]+)", txt, flags=re.I)
    if m_co:
        out["co_authors"] = m_co.group(1).strip(" .;")
    m_au = re.search(r"(?:Tác giả(?:\s*chính)?)\s*[:\-]\s*([^\n]+)", txt, flags=re.I)
    if m_au:
        out["author"] = m_au.group(1).strip(" .;")
    else:
        m_slash = re.search(r"/\s*([^.\n;]{4,80}?)\.\s*-\s*(?:H\.|Hà Nội|TP|Đà Nẵng)", txt)
        if m_slash:
            who = m_slash.group(1).strip()
            if "chủ biên" in who.lower() or "," in who:
                out["co_authors"] = who
            else:
                out["author"] = who

    # Nhan đề ở dòng đầu của khối CIP nếu dạng "<Nhan đề> / <Tác giả>" hoặc "Nhan đề:"
    has_cip_markers = bool(
        out.get("isbn")
        or out.get("page_count")
        or out.get("size_cm")
        or out.get("ddc")
        or out.get("publisher")
        or out.get("author")
        or out.get("co_authors")
        or re.search(
            r"(?:biên mục trên xuất bản phẩm|nhà xuất bản|nxb|chủ biên|tổng chủ biên|lưu chiểu)",
            txt,
            flags=re.I,
        )
    )
    m_title = re.search(r"(?:Nhan đề|Tên sách)\s*[:\-]\s*([^\n/]+)", txt, flags=re.I)
    if m_title:
        out["title"] = m_title.group(1).strip(" .:")
    elif has_cip_markers:
        for ln in txt.splitlines():
            ln_c = ln.strip()
            if "/" in ln_c and not ln_c.lower().startswith(("http", "isbn")):
                cand_t = ln_c.split("/")[0].strip(" .:")
                if len(cand_t) >= 3:
                    out["title"] = cand_t
                    break

    return out


_KNTT_CATALOG: tuple[dict[str, Any], ...] = (
    # Khối mục đặc thù (khớp cụ thể theo phân môn / khối lớp trước)
    {"kws": ("kinh te", "phap luat", "gdkt"), "grades": ("11", "12"), "chief": "Nguyễn Minh Đoan", "co": "Trần Thị Mai Phương"},
    {"kws": ("kinh te", "phap luat", "gdkt"), "grades": ("10",), "chief": "Trần Thị Mai Phương", "co": "Nguyễn Hà An, Phạm Thị Kim Dung, Nguyễn Thị Toan"},
    {"kws": ("kinh te", "phap luat", "gdkt"), "grades": (), "chief": "Trần Thị Mai Phương", "co": ""},
    {"kws": ("the chat", "giao duc the chat", "gdtc"), "sub_kws": ("cau long",), "chief": "Nguyễn Duy Quyết", "co": "Ngô Việt Hoàn"},
    {"kws": ("the chat", "giao duc the chat", "gdtc"), "sub_kws": ("bong da",), "chief": "Nguyễn Duy Quyết", "co": "Hồ Đắc Sơn"},
    {"kws": ("the chat", "giao duc the chat", "gdtc"), "sub_kws": ("bong ro", "bong chuyen"), "chief": "Trịnh Hữu Lộc", "co": "Nguyễn Văn Hùng"},
    {"kws": ("the chat", "giao duc the chat", "gdtc"), "grades": (), "chief": "Trịnh Hữu Lộc", "co": ""},
    {"kws": ("cong nghe",), "sub_kws": ("trong trot",), "chief": "Lê Huy Hoàng", "co": "Đồng Huy Giới"},
    # Khối mục chung theo môn học (lớp 10, 11, 12)
    {"kws": ("toan", "dai so", "hinh hoc"), "chief": "Hà Huy Khoái", "co": "Cung Thế Anh, Trần Văn Tấn, Đặng Hùng Thắng"},
    {"kws": ("ngu van",), "chief": "Bùi Mạnh Hùng", "co": ""},
    {"kws": ("vat li", "vat ly"), "chief": "Vũ Văn Hùng", "co": "Bùi Gia Thịnh"},
    {"kws": ("hoa hoc",), "chief": "Lê Kim Long", "co": "Đặng Xuân Thư"},
    {"kws": ("sinh hoc",), "chief": "Phạm Văn Lập", "co": ""},
    {"kws": ("lich su",), "chief": "Vũ Minh Giang", "co": ""},
    {"kws": ("dia li", "dia ly"), "chief": "Lê Huỳnh", "co": ""},
    {"kws": ("tin hoc",), "chief": "Phạm Thế Long", "co": "Đào Kiến Quốc"},
    {"kws": ("cong nghe",), "chief": "Lê Huy Hoàng", "co": ""},
    {"kws": ("tieng anh", "global success"), "chief": "Hoàng Văn Vân", "co": ""},
    {"kws": ("quoc phong", "an ninh", "gdqp"), "chief": "Nguyễn Thiện Minh", "co": ""},
    {"kws": ("trai nghiem", "huong nghiep", "hdtn"), "chief": "Lưu Thu Thủy", "co": "Nguyễn Thanh Bình"},
)


_CT2006_CHIEF_AUTHORS = (
    (("dai so", "giai tich"), "Trần Văn Hạo", "Đoàn Quỳnh"),
    (("hinh hoc",), "Nguyễn Mộng Hy", "Đoàn Quỳnh"),
    (("ngu van",), "Phan Trọng Luận", "Trần Đình Sử"),
    (("vat li", "vat ly"), "Lương Duyên Bình", "Nguyễn Thế Khôi"),
    (("hoa hoc",), "Nguyễn Xuân Trường", "Lê Xuân Trọng"),
    (("sinh hoc",), "Nguyễn Thành Đạt", "Vũ Văn Vụ"),
    (("lich su",), "Phan Ngọc Liên", "Phan Ngọc Liên"),
    (("dia li", "dia ly"), "Lê Thông", "Nguyễn Minh Tuệ"),
    (("tieng anh",), "Hoàng Văn Vân", "Hoàng Văn Vân"),
    (("tin hoc",), "Hồ Sĩ Đàm", "Hồ Sĩ Đàm"),
    (("cong nghe",), "Nguyễn Văn Khôi", "Nguyễn Minh Đường"),
    (("giao duc cong dan", "gdcd"), "Đào Trí Úc", "Đào Trí Úc"),
)


_NON_TEXTBOOK_MARKERS = (
    "boi duong", "bai tap", "sach bai tap", "sbt", "vo bai tap",
    "tham khao", "on thi", "luyen thi", "on luyen", "giai thich",
    "giai bai tap", "huong dan", "phuong phap", "cam nang", "so tay",
    "trong tam", "chinh phuc", "hoc tot", "de thi", "bo de",
    "trac nghiem", "tuyen tap", "chuyen khao", "tu hoc", "giao trinh",
    "tu dien", "truyen", "tieu thuyet",
)
_NON_TEXTBOOK_RE = re.compile(
    r"\b(?:" + "|".join(re.escape(m) for m in _NON_TEXTBOOK_MARKERS) + r")\b"
)


def _has_non_textbook_marker(norm_txt: str) -> bool:
    if not norm_txt:
        return False
    return bool(_NON_TEXTBOOK_RE.search(norm_txt))


def _lookup_ct2006_chief_author(title: str, subject: str = "") -> str:
    """Tra cứu Tổng Chủ biên chuẩn SGK THPT Chương trình cũ (2006 - NXB GDVN, Chuẩn & Nâng cao)."""
    norm_all = sx._norm_text(f"{title} {subject}")
    if _has_non_textbook_marker(norm_all) or any(
        k in norm_all for k in ("truyen", "tieu thuyet", "ket noi tri thuc", "chan troi sang tao", "canh dieu")
    ):
        return ""
    is_nc = "nang cao" in norm_all
    for kws, std_au, nc_au in _CT2006_CHIEF_AUTHORS:
        if any(kw in norm_all for kw in kws):
            return nc_au if is_nc else std_au
    return ""


def _lookup_kntt_catalog_entry(title: str, subject: str = "", series: str = "") -> dict[str, str]:
    """Tra cứu Tổng Chủ biên & Đồng Chủ biên chuẩn CT 2018 theo bảng dữ liệu (không hard-code if/else)."""
    norm_all = sx._norm_text(f"{title} {subject} {series}")
    if "ket noi tri thuc" not in norm_all and "global success" not in norm_all:
        return {"chief": "", "co": ""}
    if _has_non_textbook_marker(norm_all) or any(k in norm_all for k in ("truyen", "tieu thuyet")):
        return {"chief": "", "co": ""}
    for entry in _KNTT_CATALOG:
        if not any(kw in norm_all for kw in entry["kws"]):
            continue
        sub_kws = entry.get("sub_kws") or ()
        if sub_kws and not any(sk in norm_all for sk in sub_kws):
            continue
        grades = entry.get("grades") or ()
        if grades and not any(re.search(rf"\b{re.escape(g)}\b", norm_all) for g in grades):
            continue
        return {"chief": entry["chief"], "co": entry.get("co", "")}
    return {"chief": "", "co": ""}


def _lookup_kntt_chief_author(title: str, subject: str = "", series: str = "") -> str:
    """Tra cứu Tổng Chủ biên chuẩn CT 2018 cho bộ SGK Kết nối tri thức với cuộc sống / Global Success."""
    return _lookup_kntt_catalog_entry(title, subject=subject, series=series)["chief"]


def _parse_price_vnd_safe(raw) -> int:
    """Chuyển đổi chuỗi/số giá bìa sang số nguyên VNĐ hợp lệ (1.000 - 5.000.000đ)."""
    if raw is None or raw == "":
        return 0
    if isinstance(raw, (int, float)):
        v = int(round(raw))
        return v if 1000 <= v <= 5000000 else 0
    s = str(raw).strip()
    m_dec = re.search(r"(\d{4,7})[.,]0{1,2}\b", s)
    if m_dec:
        v = int(m_dec.group(1))
        return v if 1000 <= v <= 5000000 else 0
    m_sep = re.search(r"\b(\d{1,3}(?:[.,]\d{3})+)\b", s)
    if m_sep:
        v = int(re.sub(r"[^\d]", "", m_sep.group(1)))
        return v if 1000 <= v <= 5000000 else 0
    digits = re.sub(r"[^0-9]", "", s)
    if not digits:
        return 0
    v = int(digits)
    return v if 1000 <= v <= 5000000 else 0


def _sanitize_curriculum_year(year_str: str, eff_curriculum: str) -> str:
    """Lọc năm xuất bản phi lý theo chương trình (ct2006: 2006..2023, ct2018: >= 2020)."""
    m = re.search(r"\b(19\d{2}|20\d{2})\b", str(year_str or ""))
    if not m:
        return ""
    y = int(m.group(1))
    if eff_curriculum == "ct2006" and not (2006 <= y <= 2023):
        return ""
    if eff_curriculum == "ct2018" and y < 2020:
        return ""
    return m.group(1)


def _call_lookup_fn_flex(lookup_fn, query: str, title: str = "", publisher: str = "", isbn: str = "", img_bgr=None, author: str = "", curriculum: str = "") -> dict:
    """Gọi lookup_fn linh hoạt: truyền thêm title/publisher/isbn/img_bgr/author/curriculum nếu hàm hỗ trợ kwargs, giữ tương thích hàm 1 tham số."""
    import inspect
    try:
        sig = inspect.signature(lookup_fn)
        params = sig.parameters
        accepts_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        kw = {}
        # Không truyền title kw nếu tham số vị trí đầu tiên đã là title/query (tránh TypeError multiple values)
        first_param = next(iter(params.values()), None)
        first_name = first_param.name if first_param is not None else ""
        if "title" in params and first_name != "title":
            kw["title"] = title
        elif accepts_kw and first_name not in ("title",) and first_param is not None and first_param.kind != inspect.Parameter.VAR_POSITIONAL:
            kw["title"] = title
        if accepts_kw or "publisher" in params:
            kw["publisher"] = publisher
        if accepts_kw or "isbn" in params:
            kw["isbn"] = isbn
        if accepts_kw or "img_bgr" in params:
            kw["img_bgr"] = img_bgr
        if accepts_kw or "author" in params:
            kw["author"] = author
        if accepts_kw or "curriculum" in params:
            kw["curriculum"] = curriculum
        return lookup_fn(query, **kw) or {}
    except (TypeError, ValueError, RuntimeError, OSError, KeyError, AttributeError):
        try:
            return lookup_fn(query) or {}
        except (TypeError, ValueError, RuntimeError, OSError, KeyError, AttributeError):
            return {}


_SLIMS_COVER_CACHE_LOCK = threading.Lock()
_SLIMS_COVER_CACHE: list[tuple[int, float, dict]] = []
_SLIMS_COVER_CACHE_MAX = 256
_SLIMS_COVER_CACHE_TTL = 3600.0


_SLIMS_COVER_CACHE_FILE_NAME = "slims_cover_cache.json"
_SLIMS_COVER_CACHE_LOADED = False
_SLIMS_COVER_CACHE_DIRTY = False
_SLIMS_COVER_CACHE_SAVE_TIMER = None


def _slims_cover_cache_file() -> str:
    try:
        from booksort.data import book_lookup as _bl
        return os.path.join(os.path.dirname(_bl.BOOK_CACHE_FILE), _SLIMS_COVER_CACHE_FILE_NAME)
    except (ImportError, AttributeError, OSError, TypeError):
        return os.path.join(os.getcwd(), _SLIMS_COVER_CACHE_FILE_NAME)


def _load_slims_cover_cache_locked():
    global _SLIMS_COVER_CACHE_LOADED
    if _SLIMS_COVER_CACHE_LOADED:
        return
    _SLIMS_COVER_CACHE_LOADED = True
    path = _slims_cover_cache_file()
    if not os.path.isfile(path):
        return
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if not isinstance(raw, list):
            return
        now = time.time()
        for entry in raw:
            if not isinstance(entry, (list, tuple)) or len(entry) < 3:
                continue
            try:
                h = int(entry[0])
                ts = float(entry[1])
                info = entry[2]
            except (ValueError, TypeError):
                continue
            if not isinstance(info, dict) or not str(info.get("title") or "").strip():
                continue
            if (now - ts) >= _SLIMS_COVER_CACHE_TTL:
                continue
            _SLIMS_COVER_CACHE.append((h, ts, info))
        if len(_SLIMS_COVER_CACHE) > _SLIMS_COVER_CACHE_MAX:
            del _SLIMS_COVER_CACHE[:-_SLIMS_COVER_CACHE_MAX]
    except (OSError, json.JSONDecodeError, ValueError, TypeError):
        _LOG.debug("Bỏ qua lỗi đọc cache ảnh bìa SLiMS", exc_info=True)


def _flush_slims_cover_cache():
    global _SLIMS_COVER_CACHE_DIRTY, _SLIMS_COVER_CACHE_SAVE_TIMER
    with _SLIMS_COVER_CACHE_LOCK:
        _SLIMS_COVER_CACHE_SAVE_TIMER = None
        if not _SLIMS_COVER_CACHE_DIRTY:
            return
        _SLIMS_COVER_CACHE_DIRTY = False
        payload = [[h, ts, inf] for (h, ts, inf) in _SLIMS_COVER_CACHE]
    try:
        atomic_write_json(
            _slims_cover_cache_file(),
            payload,
            separators=(",", ":"),
            ensure_ascii=False,
        )
    except (OSError, ValueError, TypeError):
        _LOG.debug("Bỏ qua lỗi ghi cache ảnh bìa SLiMS", exc_info=True)


def _schedule_slims_cover_cache_save_locked():
    global _SLIMS_COVER_CACHE_DIRTY, _SLIMS_COVER_CACHE_SAVE_TIMER
    _SLIMS_COVER_CACHE_DIRTY = True
    if _SLIMS_COVER_CACHE_SAVE_TIMER is not None:
        return
    tm = threading.Timer(0.35, _flush_slims_cover_cache)
    tm.daemon = True
    _SLIMS_COVER_CACHE_SAVE_TIMER = tm
    tm.start()


def clear_slims_cover_cache():
    """Xóa bộ nhớ đệm ảnh bìa SLiMS (RAM + tệp cache bền vững)."""
    global _SLIMS_COVER_CACHE_DIRTY, _SLIMS_COVER_CACHE_SAVE_TIMER, _SLIMS_COVER_CACHE_LOADED
    with _SLIMS_COVER_CACHE_LOCK:
        _SLIMS_COVER_CACHE.clear()
        _SLIMS_COVER_CACHE_DIRTY = False
        if _SLIMS_COVER_CACHE_SAVE_TIMER is not None:
            try:
                _SLIMS_COVER_CACHE_SAVE_TIMER.cancel()
            except (AttributeError, RuntimeError):
                pass
            _SLIMS_COVER_CACHE_SAVE_TIMER = None
        _SLIMS_COVER_CACHE_LOADED = True
    try:
        path = _slims_cover_cache_file()
        if os.path.isfile(path):
            os.remove(path)
    except OSError:
        pass


def _compute_cover_dhash(img_bgr) -> int | None:
    """Tính dHash 64-bit cho ảnh bìa thật (bỏ qua ảnh trống/đơn sắc std < 12 để tránh đụng độ)."""
    if img_bgr is None or cv2 is None or np is None:
        return None
    try:
        if getattr(img_bgr, "size", 0) == 0:
            return None
        if img_bgr.ndim == 3 and img_bgr.shape[2] == 4:
            gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGRA2GRAY)
        elif img_bgr.ndim == 3:
            gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY)
        else:
            gray = img_bgr
        if float(np.std(gray)) < 12.0:
            return None
        small = cv2.resize(gray, (9, 8), interpolation=cv2.INTER_AREA)
        diff = small[:, 1:] > small[:, :-1]
        bits = 0
        for b in diff.flatten():
            bits = (bits << 1) | int(bool(b))
        return bits
    except (cv2.error, ValueError, TypeError, AttributeError):
        return None


def _lookup_slims_cover_cache(dhash: int | None) -> dict | None:
    if dhash is None:
        return None
    now = time.time()
    best_item = None
    best_dist = 6
    with _SLIMS_COVER_CACHE_LOCK:
        _load_slims_cover_cache_locked()
        alive = [(h, ts, info) for (h, ts, info) in _SLIMS_COVER_CACHE if (now - ts) < _SLIMS_COVER_CACHE_TTL]
        if len(alive) != len(_SLIMS_COVER_CACHE):
            _SLIMS_COVER_CACHE[:] = alive
            _schedule_slims_cover_cache_save_locked()
        for h, _ts, info in alive:
            dist = (h ^ dhash).bit_count()
            if dist <= 2 and dist < best_dist:
                best_dist = dist
                best_item = info
    return copy.deepcopy(best_item) if isinstance(best_item, dict) else None


def _store_slims_cover_cache(dhash: int | None, out_info: dict):
    if dhash is None or not isinstance(out_info, dict) or not str(out_info.get("title") or "").strip():
        return
    now = time.time()
    snap = copy.deepcopy(out_info)
    with _SLIMS_COVER_CACHE_LOCK:
        _load_slims_cover_cache_locked()
        _SLIMS_COVER_CACHE[:] = [(h, ts, inf) for (h, ts, inf) in _SLIMS_COVER_CACHE if (now - ts) < _SLIMS_COVER_CACHE_TTL and h != dhash]
        _SLIMS_COVER_CACHE.append((dhash, now, snap))
        if len(_SLIMS_COVER_CACHE) > _SLIMS_COVER_CACHE_MAX:
            del _SLIMS_COVER_CACHE[:-_SLIMS_COVER_CACHE_MAX]
        _schedule_slims_cover_cache_save_locked()


def digitize_book_image(
    img_bgr=None,
    ocr_text: str = "",
    lookup_fn=None,
    invoice_items: list[dict] | None = None,
    invoice_header: dict | None = None,
    vision_fn=None,
    so_so_dktq: str = "",
    dkcb_code: str = "",
    dkcb_prefix: str = "GK",
    next_dkcb_seq: int = 1,
    copy_count: int = 1,
    web_enrich_fn=None,
    use_cover_cache: bool = False,
    on_partial=None,
    local_ocr_fn=None,
    parallel_vision: bool = False,
    parallel_web_enrich: bool = False,
    local_cover_matcher=None,
) -> dict:
    """
    Hợp nhất nhận diện Bìa (Vision AI) + Mã vạch ISBN-13 + Văn bản trang CIP + Hóa đơn + Tra cứu ngoài
    thành hồ sơ biên mục SLiMS (37 trường) và phân loại 13 ngăn chuẩn thư viện.
    """
    hdr = invoice_header or {}
    cip = parse_cip_text(ocr_text)
    eff_prefix = str(dkcb_prefix or "GK").strip().upper() or "GK"
    eff_seq = max(1, int(next_dkcb_seq or 1))
    eff_copies = max(1, int(copy_count or 1))

    cover_dhash = _compute_cover_dhash(img_bgr) if (use_cover_cache and img_bgr is not None) else None
    if cover_dhash is not None:
        cached_info = _lookup_slims_cover_cache(cover_dhash)
        if isinstance(cached_info, dict):
            from booksort.library import standards as lstd
            dkcb_c = str(dkcb_code or "").strip().upper() or f"{eff_prefix}{eff_seq:05d}"
            cached_info["dkcb_scanned"] = dkcb_c
            cached_info["cache_hit"] = True
            cached_info["vision_via"] = "Cover pHash Cache"
            cached_info["vision_ms"] = 0
            slims_c = sx.build_single_slims_record(
                cached_info,
                dkcb_code=dkcb_c,
                so_so_dktq=so_so_dktq,
                copy_count=eff_copies,
            )
            cached_info["slims_record"] = slims_c
            cached_info["isbd_card"] = lstd.format_isbd_card(slims_c, isbn=str(cached_info.get("isbn") or ""))
            row_19_c = cached_info.get("standard_row_19") or {"bbk_code": "", "row_id": "D19"}
            cached_info["marc21_mrk"] = lstd.build_marc21_text(
                slims_c,
                isbn=str(cached_info.get("isbn") or ""),
                bbk_code=row_19_c.get("bbk_code", ""),
                row_19_id=row_19_c.get("row_id", "D19"),
            )
            return cached_info

    # Optional Local Visual Cover Index (dHash + ORB homography) — fills verified title seed on <35ms CPU match
    local_cover_hit: dict[str, Any] | None = None
    if callable(local_cover_matcher) and img_bgr is not None:
        try:
            _lc = local_cover_matcher(img_bgr)
            if isinstance(_lc, dict) and str(_lc.get("title") or "").strip():
                local_cover_hit = _lc
        except (RuntimeError, ValueError, TypeError, OSError, cv2.error, AttributeError, KeyError):
            local_cover_hit = None

    bc = decode_isbn_barcode(img_bgr) if img_bgr is not None else None
    barcode_fast_path = False
    barcode_ext_meta: dict[str, Any] = {}
    if bc and bc.get("isbn") and lookup_fn is not None:
        try:
            b_meta = _call_lookup_fn_flex(
                lookup_fn,
                bc["isbn"],
                title="",
                publisher="",
                isbn=bc["isbn"],
                img_bgr=img_bgr,
                author="",
                curriculum="",
            )
            if isinstance(b_meta, dict) and str(b_meta.get("title") or "").strip() and (
                str(b_meta.get("author") or "").strip() or str(b_meta.get("publisher") or "").strip()
            ):
                barcode_fast_path = True
                barcode_ext_meta = b_meta
        except (RuntimeError, ValueError, TypeError, OSError, KeyError, AttributeError):
            barcode_fast_path = False

    local_fast_path = False
    vision_fields: dict[str, Any] = {}
    vision_used = False
    vision_grounded = False
    vision_via = "ISBN Barcode Fast-Path" if barcode_fast_path else ""
    vision_ms = 0

    def _apply_local_ocr(lres):
        nonlocal ocr_text, cip, local_fast_path, vision_via
        ltxt = str(lres.get("text") or "").strip() if isinstance(lres, dict) else str(lres or "").strip()
        if ltxt:
            ocr_text = ltxt
            cip = parse_cip_text(ocr_text)
            lnorm = sx._norm_text(ltxt)
            has_ct18_kw = any(k in lnorm for k in ("ket noi tri thuc", "chan troi sang tao", "canh dieu", "global success", "friends global", "i learn smart"))
            if has_ct18_kw and invoice_items is not None:
                inv_pre = sx.match_scanned_book_to_invoice(ltxt, invoice_items)
                if inv_pre and int(inv_pre.get("price") or 0) > 0:
                    local_fast_path = True
                    vision_via = "Local RapidOCR + Hóa đơn"

    def _apply_vision(vres):
        nonlocal vision_fields, vision_used, vision_grounded, vision_via, vision_ms
        if isinstance(vres, dict) and vres.get("ok") and isinstance(vres.get("fields"), dict):
            vision_fields = vres["fields"]
            vision_used = True
            vision_grounded = bool(vres.get("grounded_web"))
            vision_via = str(vres.get("via") or "")
            vision_ms = int(vres.get("t_api_ms") or 0)

    run_local = img_bgr is not None and not barcode_fast_path and not str(ocr_text or "").strip() and callable(local_ocr_fn)
    run_vision = img_bgr is not None and vision_fn is not None and not barcode_fast_path
    if run_local and run_vision and parallel_vision:
        from concurrent.futures import ThreadPoolExecutor as _TPE12
        with _TPE12(max_workers=2) as _p12:
            _f_ocr = _p12.submit(local_ocr_fn, img_bgr)
            _f_vis = _p12.submit(vision_fn, img_bgr)
            try:
                _apply_local_ocr(_f_ocr.result())
            except (RuntimeError, ValueError, TypeError, OSError, KeyError, AttributeError):
                _LOG.debug("Bỏ qua lỗi local_ocr_fn", exc_info=True)
            try:
                _apply_vision(_f_vis.result() or {})
            except (RuntimeError, ValueError, TypeError, OSError, KeyError, AttributeError):
                vision_fields = {}
    else:
        if run_local:
            try:
                _apply_local_ocr(local_ocr_fn(img_bgr))
            except (RuntimeError, ValueError, TypeError, OSError, KeyError, AttributeError):
                _LOG.debug("Bỏ qua lỗi local_ocr_fn", exc_info=True)
        if run_vision and not local_fast_path:
            try:
                _apply_vision(vision_fn(img_bgr) or {})
            except (RuntimeError, ValueError, TypeError, OSError, KeyError, AttributeError):
                vision_fields = {}

    v_isbn = _normalize_valid_isbn(vision_fields.get("isbn") or "")

    isbn = (bc.get("isbn") if bc else "") or cip.get("isbn", "") or v_isbn
    dkcb_scanned = (bc.get("dkcb", "") if bc else "") or str(dkcb_code or "").strip().upper() or f"{eff_prefix}{eff_seq:05d}"
    v_title = str(vision_fields.get("nhan_de") or "").strip()
    has_real_cip = bool(cip.get("isbn") or cip.get("page_count") or cip.get("ddc") or cip.get("size_cm"))
    if vision_used and v_title and not has_real_cip:
        title_seed = v_title
    else:
        title_seed = cip.get("title") or v_title or str(ocr_text or "").strip() or (
            str(local_cover_hit.get("title") or "").strip() if local_cover_hit else ""
        )
    v_grade = str(vision_fields.get("lop") or "").strip()
    if (
        title_seed
        and v_grade in {str(g) for g in range(1, 13)}
        and vision_fields.get("la_sgk") is not False
    ):
        _title_no_tap = re.sub(r"\btập\s+[123]\b", " ", title_seed, flags=re.I)
        if not re.search(r"\b(?:1[0-2]|[1-9])\b", _title_no_tap):
            title_seed = f"{title_seed} {v_grade}".strip()
    v_price = _parse_price_vnd_safe(vision_fields.get("gia_bia"))
    v_pub = cip.get("publisher") or str(vision_fields.get("nha_xb") or "").strip()
    v_tap = str(vision_fields.get("tap") or "").strip()
    v_series = str(vision_fields.get("bo_sach") or "").strip()
    v_year = str(cip.get("publish_year") or vision_fields.get("nam_xb") or "").strip()
    has_fast_author = bool(cip.get("author") or vision_fields.get("tac_gia_chinh"))
    has_fast_pub = bool(v_pub)

    # Fast-path: đối chiếu hóa đơn TRƯỚC khi tra mạng (giảm độ trễ từ 12-18s xuống ~2.5s cho SGK)
    match_parts = [title_seed] if title_seed else []
    if v_tap and "tap" not in sx._norm_text(title_seed):
        match_parts.append(v_tap)
    if v_series and sx._norm_text(v_series) not in sx._norm_text(title_seed):
        match_parts.append(v_series)
    match_query = " ".join(match_parts).strip()
    v_is_tb = vision_fields.get("la_sgk")
    v_curr = str(vision_fields.get("chuong_trinh") or "").strip().lower()
    norm_seed = sx._norm_text(f"{title_seed} {v_series}")
    has_non_sgk_marker = _has_non_textbook_marker(norm_seed)
    is_sgk_pub = (not v_pub) or any(
        k in sx._norm_text(v_pub)
        for k in ("giao duc", "nxbgd", "gdvn", "education publishing", "pearson", "macmillan", "su pham", "dhsp")
    )
    is_explicit_non_tb = (
        (v_is_tb is False)
        or has_non_sgk_marker
        or (v_is_tb is not True and bool(v_pub) and not is_sgk_pub)
    )
    has_ct2018_series = any(k in norm_seed for k in ("ket noi tri thuc", "chan troi sang tao", "canh dieu", "global success", "friends global", "i learn smart"))
    _kntt_authors_norm = {sx._norm_text(e["chief"]) for e in _KNTT_CATALOG if e.get("chief")} - {"hoang van van"}
    _vis_auth_norm = sx._norm_text(f"{vision_fields.get('tac_gia_chinh', '')} {vision_fields.get('tac_gia_goi_y', '')} {ocr_text}")
    has_ct2018_author = any(a and a in _vis_auth_norm for a in _kntt_authors_norm)
    has_ct2018_year = bool(v_year.isdigit() and int(v_year) >= 2022)
    is_confirmed_ct2018 = bool(has_ct2018_series or has_ct2018_author or has_ct2018_year or v_curr == "ct2018")
    has_ct2006_marker = (
        (not is_explicit_non_tb)
        and bool(re.search(r"\b(dai so|hinh hoc|giai tich|giao duc cong dan|gdcd|nang cao|co ban)\b", norm_seed))
        and not is_confirmed_ct2018
    )
    is_ct2006 = (not is_explicit_non_tb) and (not is_confirmed_ct2018) and (
        v_curr == "ct2006"
        or has_ct2006_marker
        or (
            v_year.isdigit()
            and int(v_year) <= 2021
            and v_is_tb is True
            and not v_series
            and not any(k in norm_seed for k in ("quoc phong", "kinh te", "trai nghiem"))
        )
    )
    eff_curriculum = "ct2006" if is_ct2006 else ("ct2018" if is_confirmed_ct2018 else "")

    allow_inv_match = bool(match_query) and (v_is_tb is not False or not vision_used)
    inv_match = sx.match_scanned_book_to_invoice(match_query, invoice_items) if allow_inv_match else None

    edition_mismatch = False
    edition_warning = ""
    if inv_match:
        inv_price = int(inv_match.get("price") or 0)
        inv_year = sx.infer_year_from_code(inv_match.get("code", ""), fallback="")
        inv_sig = sx._match_signature(inv_match.get("raw_title", ""))
        inv_is_ct2018 = bool(inv_sig.get("series") in ("kntt", "ctst", "cd") or (inv_year.isdigit() and int(inv_year) >= 2022))
        price_conflict = bool(v_price > 0 and inv_price > 0 and v_price != inv_price)
        year_conflict = bool(v_year and inv_year and v_year != inv_year)
        curriculum_conflict = bool(is_ct2006 and inv_is_ct2018)
        old_year_conflict = bool(v_year.isdigit() and int(v_year) <= 2021 and inv_year.isdigit() and int(inv_year) >= 2022)
        if price_conflict or year_conflict or curriculum_conflict or old_year_conflict:
            edition_mismatch = True
            if curriculum_conflict:
                edition_warning = (
                    "Phát hiện SGK Chương trình cũ (2006) — không áp dụng giá bìa và tác giả "
                    f"của hóa đơn SGK mới ({inv_year or 'CT 2018'})."
                )
            else:
                edition_warning = (
                    f"Phát hiện khác ấn bản với hóa đơn hiện hành ({inv_year or '?'}, {inv_price:,}đ) — "
                    f"sách đang quét: năm {v_year or '?'}, giá {v_price:,}đ (không ghi đè từ hóa đơn)."
                )
            inv_match = None
        else:
            if vision_used and not v_year:
                edition_warning = (
                    f"Bìa trước không in năm XB/giá bìa — hãy chụp thêm bìa sau hoặc trang lưu chiểu (CIP) "
                    f"để phân biệt bản cũ hay tái bản ({inv_year or 'hóa đơn'})."
                )

    inv_has_price = bool(inv_match and int(inv_match.get("price") or 0) > 0)
    kntt_pre = "" if is_explicit_non_tb else _lookup_kntt_chief_author(
        (inv_match["raw_title"] if inv_match else title_seed),
        subject=str(vision_fields.get("mon_hoc") or ""),
        series=v_series,
    )
    skip_lookup_fast = (
        barcode_fast_path
        or (bool(title_seed) and v_price > 0 and has_fast_author and has_fast_pub)
        or (
            invoice_items is None
            and bool(title_seed)
            and has_fast_author
            and has_fast_pub
            and bool(v_year)
            and bool(str(vision_fields.get("ma_pl_ddc") or cip.get("ddc") or "").strip())
            and bool(str(cip.get("page_count") or vision_fields.get("so_trang") or "").strip())
            and bool(isbn)
        )
        or (inv_has_price and (has_fast_author or bool(kntt_pre)))
    )

    if callable(on_partial) and title_seed and not skip_lookup_fast and not barcode_fast_path:
        try:
            from booksort.library import standards as lstd
            _p_title = str((inv_match["raw_title"] if inv_match else "") or title_seed or "").strip()
            _p_parsed = sx.parse_title_components(_p_title)
            _p_clean = _p_parsed["title"] or _p_title
            _p_subj = str(vision_fields.get("mon_hoc") or "").strip()
            _p_cat = str(vision_fields.get("the_loai") or "").strip()
            _p_pub = v_pub or ("Giáo Dục Việt Nam" if (inv_match or is_ct2006) else "")
            _p_auth = (
                cip.get("author")
                or (_lookup_ct2006_chief_author(_p_title, subject=_p_subj) if is_ct2006 else kntt_pre)
                or str(vision_fields.get("tac_gia_chinh") or "").strip()
                or str(vision_fields.get("tac_gia_goi_y") or "").strip()
            )
            _p_ddc = cip.get("ddc") or str(vision_fields.get("ma_pl_ddc") or "").strip() or sx.infer_ddc_code(_p_title, _p_subj, _p_cat, )
            _p_r19 = lstd.classify_19_rows(_p_title, subject=_p_subj, category=_p_cat, ddc=_p_ddc, author=_p_auth)
            _p_b13 = sx.classify_standard_13_bins(_p_title, subject=_p_subj, category=_p_cat, ddc=_p_ddc)
            _p_info = {
                "title": _p_clean,
                "author": _p_auth,
                "publisher": _p_pub,
                "publish_year": v_year,
                "ddc": _p_ddc,
                "bbk_code": _p_r19["bbk_code"],
                "lcc_code": _p_r19["lcc_code"],
                "standard_bin_13": _p_b13,
                "standard_row_19": _p_r19,
                "partial": True,
                "slims_record": sx.build_single_slims_record(
                    {"title": _p_clean, "author": _p_auth, "publisher": _p_pub, "publish_year": v_year, "ddc": _p_ddc},
                    dkcb_code=dkcb_scanned,
                    so_so_dktq=so_so_dktq,
                    copy_count=eff_copies,
                ),
            }
            _p_info["isbd_card"] = lstd.format_isbd_card(_p_info["slims_record"], isbn=isbn)
            on_partial(_p_info)
        except (RuntimeError, ValueError, TypeError, OSError, KeyError, AttributeError):
            _LOG.debug("Bỏ qua lỗi (%s:939)", __name__, exc_info=True)

    ext_meta: dict[str, Any] = dict(barcode_ext_meta) if barcode_fast_path else {}
    pre_wres: dict[str, Any] = {}
    pre_web_ran = False
    v_auth_hint = str(cip.get("author") or vision_fields.get("tac_gia_chinh") or "").strip()
    if v_auth_hint and v_pub and sx._norm_text(v_auth_hint) == sx._norm_text(v_pub):
        v_auth_hint = ""
    pre_has_page = bool(str(cip.get("page_count") or vision_fields.get("so_trang") or "").strip())
    pre_has_ddc = bool(str(cip.get("ddc") or vision_fields.get("ma_pl_ddc") or "").strip())
    pre_has_core = bool(has_fast_author and has_fast_pub and v_year and pre_has_ddc and (pre_has_page or isbn))
    has_any_fast_author = bool(
        has_fast_author
        or kntt_pre
        or str(vision_fields.get("tac_gia_goi_y") or "").strip()
        or (is_ct2006 and _lookup_ct2006_chief_author(title_seed, subject=str(vision_fields.get("mon_hoc") or "")))
    )
    pre_need_web = (
        web_enrich_fn is not None
        and not skip_lookup_fast
        and not (vision_grounded and pre_has_core)
        and bool(title_seed or isbn)
        and (not has_any_fast_author or not has_fast_pub or not v_year or not pre_has_page or not isbn)
    )
    if lookup_fn is not None and (isbn or title_seed) and not skip_lookup_fast:
        title_for_lookup = title_seed
        if v_is_tb is True and v_series and sx._norm_text(v_series) not in sx._norm_text(title_seed):
            title_for_lookup = f"{title_seed} ({v_series})".strip()
        if pre_need_web and parallel_web_enrich:
            from concurrent.futures import ThreadPoolExecutor as _TPE2
            _pre_title = str((inv_match["raw_title"] if inv_match else "") or title_seed or "").strip()
            kntt_entry_pre = (
                {"chief": "", "co": ""}
                if (is_ct2006 or is_explicit_non_tb)
                else _lookup_kntt_catalog_entry(
                    _pre_title,
                    subject=str(vision_fields.get("mon_hoc") or ""),
                    series=v_series,
                )
            )
            _pre_init = {
                "title": _pre_title,
                "author": v_auth_hint or (
                    _lookup_ct2006_chief_author(_pre_title, subject=str(vision_fields.get("mon_hoc") or ""))
                    if is_ct2006
                    else kntt_entry_pre["chief"]
                ),
                "dong_tac_gia": (
                    cip.get("co_authors", "")
                    or str(vision_fields.get("dong_tac_gia") or "").strip()
                    or kntt_entry_pre.get("co", "")
                ),
                "chuong_trinh": eff_curriculum,
                "bo_sach": v_series,
                "publisher": v_pub or ("Giáo Dục Việt Nam" if is_ct2006 else ""),
                "isbn": isbn,
                "publish_year": v_year,
                "la_sgk": False if is_explicit_non_tb else ((v_is_tb is True) or is_ct2006 or is_confirmed_ct2018),
            }
            with _TPE2(max_workers=2) as _p2:
                _f_lkp = _p2.submit(
                    _call_lookup_fn_flex,
                    lookup_fn,
                    isbn or title_seed,
                    title=title_for_lookup,
                    publisher=v_pub,
                    isbn=isbn,
                    img_bgr=img_bgr,
                    author=v_auth_hint,
                    curriculum=eff_curriculum,
                )
                _f_web = _p2.submit(web_enrich_fn, img_bgr, _pre_init)
                try:
                    ext_meta = _f_lkp.result() or {}
                except (RuntimeError, ValueError, TypeError, OSError, KeyError, AttributeError):
                    ext_meta = {}
                try:
                    pre_wres = _f_web.result() or {}
                    pre_web_ran = True
                except (RuntimeError, ValueError, TypeError, OSError, KeyError, AttributeError):
                    pre_wres = {}
                    pre_web_ran = True
        else:
            ext_meta = _call_lookup_fn_flex(
                lookup_fn,
                isbn or title_seed,
                title=title_for_lookup,
                publisher=v_pub,
                isbn=isbn,
                img_bgr=img_bgr,
                author=v_auth_hint,
                curriculum=eff_curriculum,
            )

    final_title_raw = str((inv_match["raw_title"] if inv_match else "") or title_seed or ext_meta.get("title") or "").strip()

    parsed = sx.parse_title_components(final_title_raw)
    clean_title = parsed["title"] or final_title_raw
    v_subject = str(vision_fields.get("mon_hoc") or ext_meta.get("subject") or "").strip()
    v_category = str(vision_fields.get("the_loai") or "").strip()
    ddc = (
        cip.get("ddc")
        or str(vision_fields.get("ma_pl_ddc") or "").strip()
        or sx.infer_ddc_code(final_title_raw, v_subject, v_category)
    )
    code = inv_match["code"] if inv_match else ""

    ext_price = int(ext_meta.get("price_vnd") or 0)
    ext_cov_sim = float(ext_meta.get("cover_similarity") or 0.0)
    has_store_src = bool(ext_meta.get("web_match_source"))
    inv_price_val = int(inv_match["price"]) if inv_match else 0
    price_blocked_by_edition_guard = False
    if v_price > 0:
        price, price_source = v_price, "cover"
    elif inv_price_val > 0:
        price, price_source = inv_price_val, "invoice"
    elif ext_price > 0:
        if is_ct2006 and ext_cov_sim < 0.50:
            price, price_source = 0, ""
            price_blocked_by_edition_guard = True
        elif img_bgr is not None and has_store_src and ext_cov_sim < 0.42:
            price, price_source = 0, ""
            price_blocked_by_edition_guard = True
            if not edition_warning:
                edition_warning = (
                    "Ảnh bìa chưa khớp hoàn toàn với bản tái bản đang bán trên mạng nên không tự điền giá bìa — "
                    "hãy chụp thêm bìa sau hoặc trang lưu chiểu (CIP) để đọc đúng giá bìa."
                )
        else:
            price, price_source = ext_price, str(ext_meta.get("price_source") or "catalog_lookup")
    else:
        price, price_source = 0, ""

    _vis_pub_raw = str(vision_fields.get("nha_xb") or "").strip()
    _ext_pub_raw = str(ext_meta.get("publisher") or "").strip()
    _cip_pub_raw = str(cip.get("publisher") or "").strip()
    if _cip_pub_raw and (has_real_cip or not (vision_used and _vis_pub_raw)):
        publisher = _cip_pub_raw
    elif _vis_pub_raw and _ext_pub_raw and _prefer_ext_publisher_over_garbled(_vis_pub_raw, _ext_pub_raw):
        publisher = _ext_pub_raw
    else:
        publisher = (
            _vis_pub_raw
            or _cip_pub_raw
            or _ext_pub_raw
            or ("Giáo Dục Việt Nam" if (code.startswith("G") or is_ct2006) else "")
        )
    if not isbn and ext_meta.get("isbn"):
        ext_isbn = _normalize_valid_isbn(ext_meta.get("isbn") or "")
        cover_pub = cip.get("publisher") or str(vision_fields.get("nha_xb") or "").strip()
        ext_pub = str(ext_meta.get("publisher") or "").strip()
        if (
            ext_isbn
            and not (is_ct2006 and ext_cov_sim < 0.50)
            and not (cover_pub and ext_pub and _publishers_conflict(cover_pub, ext_pub))
            and _isbn_matches_publisher_safe(ext_isbn, publisher)
        ):
            isbn = ext_isbn
    if vision_used:
        pub_year = v_year or str(ext_meta.get("publish_year") or "").strip()
    else:
        pub_year = v_year or str(ext_meta.get("publish_year") or "").strip() or sx.infer_year_from_code(code, fallback="")
    pub_year = _sanitize_curriculum_year(pub_year, eff_curriculum)

    is_tb_flag = vision_fields.get("la_sgk") if isinstance(vision_fields.get("la_sgk"), bool) else None
    std_bin_13 = sx.classify_standard_13_bins(
        final_title_raw or clean_title,
        subject=v_subject,
        category=v_category,
        ddc=ddc,
        is_textbook=is_tb_flag,
    )
    if not ddc and std_bin_13.get("ddc"):
        ddc = std_bin_13["ddc"]

    from booksort.library import standards as lstd
    cip_auth = str(cip.get("author") or "").strip()
    cov_auth = str(vision_fields.get("tac_gia_chinh") or "").strip()
    if cov_auth and publisher and sx._norm_text(cov_auth) == sx._norm_text(publisher):
        cov_auth = ""
    kntt_entry = (
        {"chief": "", "co": ""}
        if (is_ct2006 or is_explicit_non_tb)
        else _lookup_kntt_catalog_entry(final_title_raw, subject=v_subject, series=v_series)
    )
    kntt_auth = kntt_entry["chief"]
    ct2006_auth = "" if is_explicit_non_tb else (_lookup_ct2006_chief_author(final_title_raw, subject=v_subject) if is_ct2006 else "")
    cat_auth = str(ext_meta.get("author") or "").strip()
    ai_auth = str(vision_fields.get("tac_gia_goi_y") or "").strip()
    if cip_auth:
        raw_author, author_source = cip_auth, "cip"
    elif cov_auth and v_is_tb is not True:
        raw_author, author_source = cov_auth, "cover"
    elif ct2006_auth:
        raw_author, author_source = ct2006_auth, "ct2006_sgk"
    elif kntt_auth:
        raw_author, author_source = kntt_auth, "kntt_ct2018"
    elif cov_auth:
        raw_author, author_source = cov_auth, "cover"
    elif cat_auth:
        raw_author, author_source = cat_auth, "catalog_lookup"
    elif ai_auth:
        raw_author, author_source = ai_auth, "ai_cover_match"
    else:
        raw_author, author_source = "", ""
    if author_source in ("kntt_ct2018", "ct2006_sgk"):
        raw_co_authors = cip.get("co_authors", "") or str(vision_fields.get("dong_tac_gia") or "").strip() or str(ext_meta.get("co_authors") or "").strip() or kntt_entry.get("co", "")
        if cov_auth and not _is_near_duplicate_author(cov_auth, raw_author) and sx._norm_text(cov_auth) not in sx._norm_text(raw_co_authors):
            raw_co_authors = f"{cov_auth}, {raw_co_authors}".strip(", ") if raw_co_authors else cov_auth
    else:
        raw_co_authors = cip.get("co_authors", "") or str(vision_fields.get("dong_tac_gia") or "").strip() or str(ext_meta.get("co_authors") or "").strip() or str(vision_fields.get("dong_tac_gia_goi_y") or "").strip()
    raw_author, co_authors = lstd.extract_primary_author(raw_author, raw_co_authors)
    if sx._norm_text(raw_author) == "nhieu tac gia":
        raw_author = "Nhiều tác giả"
    if raw_author and not author_source:
        if cip.get("co_authors"):
            author_source = "cip"
        elif str(vision_fields.get("dong_tac_gia") or "").strip():
            author_source = "cover"
        elif str(ext_meta.get("co_authors") or "").strip():
            author_source = "catalog_lookup"
        elif str(vision_fields.get("dong_tac_gia_goi_y") or "").strip():
            author_source = "ai_cover_match"

    # Bước nội suy AI Web-Grounded nếu vẫn còn thiếu tác giả / đồng tác giả / thông số xuất bản
    eff_page_cnt = cip.get("page_count") or str(vision_fields.get("so_trang") or "").strip() or str(ext_meta.get("page_count") or "").strip()
    eff_size_cm = cip.get("size_cm", "") or str(vision_fields.get("kho_co_cm") or "").strip() or str(ext_meta.get("size_cm") or "").strip()
    eff_translator = str(vision_fields.get("dich_gia") or "").strip() or str(ext_meta.get("translator") or "").strip()
    web_enrich_via = ""
    web_enrich_src = ""
    w_pub_place = ""
    need_web_enrich = (
        web_enrich_fn is not None
        and not skip_lookup_fast
        and bool(title_seed or isbn)
        and (
            not raw_author
            or not publisher
            or not pub_year
            or not ddc
            or not eff_page_cnt
            or not eff_size_cm
            or not isbn
        )
    )
    if need_web_enrich:
        try:
            wres = pre_wres if pre_web_ran else (web_enrich_fn(img_bgr, {
                "title": final_title_raw or clean_title,
                "author": raw_author,
                "dong_tac_gia": co_authors,
                "chuong_trinh": eff_curriculum,
                "bo_sach": v_series,
                "publisher": publisher,
                "isbn": isbn,
                "publish_year": pub_year,
                "la_sgk": False if (is_explicit_non_tb or is_tb_flag is False) else (True if (is_tb_flag is True or is_ct2006 or is_confirmed_ct2018) else None),
            }) or {})
            if isinstance(wres, dict) and wres.get("ok") and isinstance(wres.get("fields"), dict):
                wf = wres["fields"]
                web_enrich_via = str(wres.get("via") or "")
                web_enrich_src = str(wf.get("nguon_tra_cuu") or "").strip()
                w_au = str(wf.get("tac_gia_chinh") or "").strip()
                w_co = str(wf.get("dong_tac_gia") or "").strip()
                if w_au or w_co:
                    if raw_author and not w_au:
                        w_au_clean = ""
                        _, w_co_clean = lstd.extract_primary_author(f"{raw_author} (Tổng chủ biên)", w_co)
                    else:
                        w_au_clean, w_co_clean = lstd.extract_primary_author(w_au, w_co)
                    if not raw_author and w_au_clean:
                        raw_author = w_au_clean
                        author_source = "ai_web_search"
                    elif author_source == "ai_cover_match" and w_au_clean:
                        raw_author = w_au_clean
                        author_source = "ai_web_search"
                    if not co_authors and w_co_clean:
                        co_authors = w_co_clean
                # Tính lại chương trình (CT2006 vs CT2018) khi web enrich trả đúng tác giả SGK
                if not eff_curriculum and raw_author:
                    _ra_norm = sx._norm_text(raw_author)
                    _ct06_cand = _lookup_ct2006_chief_author(final_title_raw or clean_title, subject=v_subject)
                    if _ct06_cand and sx._norm_text(_ct06_cand) == _ra_norm:
                        eff_curriculum = "ct2006"
                        is_ct2006 = True
                        pub_year = _sanitize_curriculum_year(pub_year, eff_curriculum)
                    else:
                        _kntt_cand = _lookup_kntt_catalog_entry(final_title_raw or clean_title, subject=v_subject, series=v_series).get("chief", "")
                        if _kntt_cand and sx._norm_text(_kntt_cand) == _ra_norm:
                            eff_curriculum = "ct2018"
                            is_confirmed_ct2018 = True
                            pub_year = _sanitize_curriculum_year(pub_year, eff_curriculum)
                if not eff_translator and wf.get("dich_gia"):
                    eff_translator = str(wf["dich_gia"]).strip()
                if not publisher and wf.get("nha_xb"):
                    publisher = str(wf["nha_xb"]).strip()
                if wf.get("noi_xb"):
                    w_pub_place = str(wf["noi_xb"]).strip()
                if wf.get("nam_xb"):
                    clean_wy = _sanitize_curriculum_year(str(wf["nam_xb"]), eff_curriculum)
                    # Cho phép năm từ web enrich thay thế năm cũ trước 2006 nếu không phải đọc trực tiếp từ ảnh/CIP
                    _old_yr_suspect = (
                        not v_year
                        and not cip.get("publish_year")
                        and pub_year.isdigit()
                        and int(pub_year) < 2006
                        and (is_ct2006 or is_confirmed_ct2018 or "giao duc" in sx._norm_text(publisher))
                    )
                    if clean_wy and (not pub_year or _old_yr_suspect):
                        pub_year = clean_wy
                if not eff_page_cnt and wf.get("so_trang"):
                    m_wp = re.search(r"\d{2,4}", str(wf["so_trang"]))
                    if m_wp:
                        eff_page_cnt = m_wp.group(0)
                if not eff_size_cm and wf.get("kho_co_cm"):
                    eff_size_cm = str(wf["kho_co_cm"]).strip()
                if eff_size_cm:
                    eff_size_cm = _strip_trailing_cm(eff_size_cm)
                if not isbn and wf.get("isbn"):
                    w_isbn = _normalize_valid_isbn(wf["isbn"])
                    if w_isbn and _isbn_matches_publisher_safe(w_isbn, publisher):
                        isbn = w_isbn
                if not ddc and wf.get("ma_pl_ddc"):
                    ddc = str(wf["ma_pl_ddc"]).strip()
                if (
                    price <= 0
                    and not price_blocked_by_edition_guard
                    and "không tự điền giá bìa" not in edition_warning
                    and wf.get("gia_bia")
                ):
                    w_pr = _parse_price_vnd_safe(wf["gia_bia"])
                    if w_pr > 0:
                        price = w_pr
                        price_source = "ai_web_search"
        except (RuntimeError, ValueError, TypeError, OSError, KeyError, AttributeError):
            _LOG.debug("Bỏ qua lỗi (%s:1190)", __name__, exc_info=True)
    if eff_size_cm:
        eff_size_cm = _strip_trailing_cm(eff_size_cm)
    if sx._norm_text(raw_author) == "nhieu tac gia":
        raw_author = "Nhiều tác giả"
    if not ddc:
        ddc = sx.infer_ddc_code(final_title_raw or clean_title, v_subject, f"{v_category} {raw_author}".strip())
    if ddc:
        std_bin_13 = sx.classify_standard_13_bins(
            final_title_raw or clean_title,
            subject=v_subject,
            category=v_category,
            ddc=ddc,
            is_textbook=is_tb_flag,
        )
    author_info = lstd.format_aacr2_author(raw_author)
    is_foreign_auth = bool(vision_fields.get("tac_gia_ngoai")) or bool(author_info.get("is_foreign"))
    row_19 = lstd.classify_19_rows(final_title_raw or clean_title, subject=v_subject, category=v_category, ddc=ddc, author=raw_author)
    imp_yr, sch_yr = lstd.infer_school_year(
        date_str=hdr.get("invoice_date", "") if inv_match else "",
        so_so_dktq=so_so_dktq,
        publish_year=pub_year,
    )

    try:
        from booksort.core.shelf_locator import resolve_shelf_location as _resolve_shelf
        _shelf_detail = _resolve_shelf(
            title=clean_title or final_title_raw,
            subject=v_subject,
            grade=str(vision_fields.get("lop") or "").strip(),
            bbk_code=row_19["bbk_code"],
            category=v_category,
        ).get("label", "")
    except (ImportError, AttributeError, ValueError, TypeError, KeyError, RuntimeError):
        _shelf_detail = ""

    _PUBLISH_PLACE_MAP: tuple[tuple[str, tuple[str, ...]], ...] = (
        ("TP. Hồ Chí Minh", ("ho chi minh", "tphcm", "tp hcm", "nxb tre", "nha xuat ban tre", "tong hop", "van nghe", "saigon")),
        ("Đà Nẵng", ("da nang",)),
        ("Huế", ("hue", "thuan hoa")),
        ("Cần Thơ", ("can tho",)),
        ("Hải Phòng", ("hai phong",)),
        ("Nghệ An", ("nghe an",)),
        ("Oxford", ("oxford",)),
        ("Cambridge", ("cambridge",)),
        ("New York", ("wiley", "mcgraw", "harper", "penguin", "random house", "simon", "norton", "macmillan", "scribner", "holt", "putnam")),
        ("Boston", ("mit press", "addison", "allyn", "cengage", "course technology", "harvard")),
        ("London", ("routledge", "taylor", "bloomsbury", "puffin", "pan macmillan", "wordsworth")),
        ("Paris", ("flammarion",)),
    )


    def _infer_publish_place(pub_str: str) -> str:
        np = sx._norm_text(pub_str)
        if not np:
            return ""
        for place, kws in _PUBLISH_PLACE_MAP:
            if any(k in np for k in kws):
                return place
        return ""

    eff_pub_place = cip.get("publish_place") or str(vision_fields.get("noi_xb") or "").strip() or w_pub_place or _infer_publish_place(publisher)

    out_info = {
        "isbn": isbn,
        "dkcb_scanned": dkcb_scanned,
        "barcode_raw": bc.get("raw", "") if bc else "",
        "barcode_type": bc.get("type", "") if bc else "",
        "matched_invoice": bool(inv_match),
        "invoice_code": code,
        "title": clean_title,
        "parallel_title": str(vision_fields.get("nhan_de_song_song") or "").strip(),
        "subtitle": parsed["subtitle"] or str(vision_fields.get("phu_de") or "").strip(),
        "volume": parsed["volume"] or str(vision_fields.get("tap") or "").strip(),
        "volume_name": parsed["volume_name"] or str(vision_fields.get("ten_tap") or "").strip(),
        "series": parsed["series"] or str(vision_fields.get("tung_thu") or "").strip(),
        "title_cutter": sx.make_title_cutter(clean_title),
        "author": raw_author,
        "author_source": author_source,
        "co_authors": co_authors,
        "edition_mismatch": edition_mismatch,
        "edition_warning": edition_warning,
        "translator": eff_translator,
        "foreign_author": is_foreign_auth,
        "foreign_author_code": author_info["formatted"] if is_foreign_auth else "",
        "author_cutter": author_info.get("cutter", ""),
        "edition": str(vision_fields.get("lan_xb") or "").strip(),
        "edition_detail": str(vision_fields.get("chi_tiet_lan_xb") or "").strip(),
        "publisher": publisher,
        "publish_place": eff_pub_place,
        "publish_year": pub_year,
        "page_count": eff_page_cnt,
        "illustration": str(vision_fields.get("minh_hoa") or "").strip(),
        "size_cm": eff_size_cm,
        "book_size_class": lstd.classify_book_size(eff_size_cm),
        "accompanying_material": str(vision_fields.get("tai_lieu_kem_theo") or "").strip(),
        "note1": str(vision_fields.get("phu_chu_1") or "").strip(),
        "note2": str(vision_fields.get("phu_chu_2") or "").strip(),
        "subject": v_subject,
        "grade": str(vision_fields.get("lop") or "").strip(),
        "category": v_category,
        "ddc": ddc,
        "bbk_code": row_19["bbk_code"],
        "lcc_code": row_19["lcc_code"],
        "shelf_location": f"Kệ DDC {ddc}" if ddc else "Kệ tổng hợp",
        "shelf_location_detail": _shelf_detail or (f"Kệ DDC {ddc}" if ddc else "Kệ tổng hợp"),
        "standard_bin_13": std_bin_13,
        "standard_row_19": row_19,
        "import_year": imp_yr,
        "school_year": sch_yr,
        "price_vnd": price if price > 0 else "",
        "price_source": price_source,
        "invoice_no": (inv_match.get("invoice_no") or hdr.get("invoice_no", "")) if inv_match else "",
        "invoice_date": (inv_match.get("invoice_date") or hdr.get("invoice_date", "")) if inv_match else "",
        "supplier": (inv_match.get("supplier") or hdr.get("supplier", "")) if inv_match else "",
        "supply_source": (inv_match.get("supply_source") or hdr.get("supply_source", "")) if inv_match else "",
        "vision_used": vision_used,
        "vision_via": vision_via,
        "vision_ms": vision_ms,
        "web_match_info": {
            "source": str(ext_meta.get("web_match_source") or web_enrich_via or ""),
            "matched_title": str(ext_meta.get("matched_title") or ""),
            "url": str(ext_meta.get("web_match_url") or web_enrich_src or ""),
            "cover_similarity": float(ext_meta.get("cover_similarity") or 0.0),
        } if (ext_meta.get("web_match_source") or web_enrich_via) else None,
    }
    slims_rec = sx.build_single_slims_record(
        out_info,
        dkcb_code=dkcb_scanned,
        so_so_dktq=so_so_dktq,
        copy_count=eff_copies,
    )
    out_info["slims_record"] = slims_rec
    out_info["isbd_card"] = lstd.format_isbd_card(slims_rec, isbn=isbn)
    out_info["marc21_mrk"] = lstd.build_marc21_text(slims_rec, isbn=isbn, bbk_code=row_19["bbk_code"], row_19_id=row_19["row_id"])
    if cover_dhash is not None and vision_used and not edition_warning and str(out_info.get("author") or "").strip() and str(out_info.get("publish_year") or "").strip():
        _store_slims_cover_cache(cover_dhash, out_info)
    _LOG.info(
        "[SLiMS] title=%r curr=%s ct2006=%s inv=%s auth=%r price=%s via=%s",
        _sanitize_log_value(out_info["title"]),
        _sanitize_log_value(eff_curriculum),
        bool(is_ct2006),
        bool(out_info["matched_invoice"]),
        _sanitize_log_value(out_info["author"]),
        _sanitize_log_value(out_info["price_vnd"]),
        _sanitize_log_value(vision_via),
    )
    return out_info


def merge_slims_scans(
    base_info: dict,
    patch_info: dict,
    so_so_dktq: str = "",
    dkcb_code: str = "",
    copy_count: int = 1,
) -> dict:
    """
    Gộp kết quả quét bổ sung (vd: bìa sau có ISBN/giá bìa hoặc trang lưu chiểu CIP có tác giả/số trang)
    vào hồ sơ sách đang mở và dựng lại SLiMS 37 trường + ISBD + MARC21.
    """
    from booksort.library import standards as lstd
    base = dict(base_info or {})
    patch = dict(patch_info or {})
    if not base:
        return patch
    if not patch:
        return base

    merged = dict(base)
    # Ưu tiên giữ nhan đề từ lần quét gốc nếu đã có, chỉ điền nếu gốc còn thiếu
    for k in (
        "title", "parallel_title", "subtitle", "volume", "volume_name", "series",
        "subject", "grade", "category", "ddc", "edition", "edition_detail",
        "illustration", "accompanying_material", "note1", "note2",
        "translator", "invoice_code", "invoice_no", "invoice_date", "supplier", "supply_source",
    ):
        if not merged.get(k) and patch.get(k):
            merged[k] = patch[k]

    # Các trường hay nằm ở bìa sau / trang CIP: ưu tiên giá trị mới xác thực nếu gốc thiếu hoặc patch có nguồn tốt hơn
    if patch.get("isbn") and not merged.get("isbn"):
        merged["isbn"] = patch["isbn"]
    if patch.get("barcode_raw") and not merged.get("barcode_raw"):
        merged["barcode_raw"] = patch["barcode_raw"]
        merged["barcode_type"] = patch.get("barcode_type", "")

    p_price = _parse_price_vnd_safe(patch.get("price_vnd"))
    b_price = _parse_price_vnd_safe(merged.get("price_vnd"))
    if p_price > 0 and (b_price <= 0 or patch.get("price_source") == "cover"):
        merged["price_vnd"] = p_price
        merged["price_source"] = patch.get("price_source") or "cover"

    # Tác giả: nguồn cip/ct2006_sgk/kntt_ct2018/cover ưu tiên hơn ai_web_search/catalog_lookup/ai_cover_match
    _auth_rank = {
        "cip": 5,
        "ct2006_sgk": 4,
        "kntt_ct2018": 4,
        "cover": 3,
        "ai_web_search": 2,
        "catalog_lookup": 2,
        "ai_cover_match": 1,
        "": 0,
    }
    b_rank = _auth_rank.get(str(merged.get("author_source") or ""), 0)
    p_rank = _auth_rank.get(str(patch.get("author_source") or ""), 0)
    if patch.get("author") and (not merged.get("author") or p_rank > b_rank):
        merged["author"] = patch["author"]
        merged["author_source"] = patch.get("author_source", "")
        if patch.get("co_authors"):
            merged["co_authors"] = patch["co_authors"]
    elif patch.get("co_authors") and not merged.get("co_authors"):
        merged["co_authors"] = patch["co_authors"]

    patch_is_cip = str(patch.get("author_source") or "") == "cip"
    for k in ("publisher", "publish_place", "publish_year", "page_count", "size_cm"):
        pv = patch.get(k)
        if not pv:
            continue
        bv = merged.get(k)
        # Bản quét trang CIP được phép sửa đè thông tin cũ hoặc năm sai (<2006)
        if not bv or patch_is_cip:
            merged[k] = pv
        elif k == "publish_year" and str(bv).isdigit() and int(bv) < 2006 and str(pv).isdigit() and int(pv) >= 2006:
            merged[k] = pv

    clean_title = str(merged.get("title") or "").strip()
    if clean_title:
        merged["title_cutter"] = sx.make_title_cutter(clean_title)
    if merged.get("author"):
        author_info = lstd.format_aacr2_author(str(merged["author"]))
        merged["author_cutter"] = author_info.get("cutter", "")
        is_foreign = bool(merged.get("foreign_author")) or bool(author_info.get("is_foreign"))
        merged["foreign_author"] = is_foreign
        merged["foreign_author_code"] = author_info["formatted"] if is_foreign else ""
    if merged.get("size_cm"):
        merged["book_size_class"] = lstd.classify_book_size(str(merged["size_cm"]))

    ddc_eff = str(merged.get("ddc") or sx.infer_ddc_code(clean_title, str(merged.get("subject") or ""), str(merged.get("category") or ""))).strip()
    merged["ddc"] = ddc_eff
    merged["shelf_location"] = f"Kệ DDC {ddc_eff}" if ddc_eff else "Kệ tổng hợp"
    merged["standard_bin_13"] = sx.classify_standard_13_bins(
        clean_title,
        subject=str(merged.get("subject") or ""),
        category=str(merged.get("category") or ""),
        ddc=ddc_eff,
        is_textbook=merged.get("is_textbook") if isinstance(merged.get("is_textbook"), bool) else None,
    )
    row_19 = lstd.classify_19_rows(
        clean_title,
        subject=str(merged.get("subject") or ""),
        category=str(merged.get("category") or ""),
        ddc=ddc_eff,
        author=str(merged.get("author") or ""),
    )
    merged["standard_row_19"] = row_19
    merged["bbk_code"] = row_19["bbk_code"]
    merged["lcc_code"] = row_19["lcc_code"]
    merged["edition_warning"] = "" if (merged.get("publish_year") and merged.get("price_vnd")) else merged.get("edition_warning", "")

    dkcb_eff = str(dkcb_code or merged.get("dkcb_scanned") or "").strip()
    dktq_eff = str(so_so_dktq or (merged.get("slims_record") or {}).get("Số sổ ĐKTQ") or "").strip()
    slims_rec = sx.build_single_slims_record(
        merged,
        dkcb_code=dkcb_eff,
        so_so_dktq=dktq_eff,
        copy_count=copy_count,
    )
    merged["slims_record"] = slims_rec
    merged["isbd_card"] = lstd.format_isbd_card(slims_rec, isbn=str(merged.get("isbn") or ""))
    merged["marc21_mrk"] = lstd.build_marc21_text(
        slims_rec,
        isbn=str(merged.get("isbn") or ""),
        bbk_code=row_19["bbk_code"],
        row_19_id=row_19["row_id"],
    )
    return merged


# ==============================================================================
# TRỤ CỘT 3: CODE128-B THUẦN PYTHON & XUẤT PDF A4 IN NHÃN GÁY / MÃ VẠCH ĐKCB
# ==============================================================================
# Bảng mẫu 107 ký hiệu chuẩn ISO/IEC 15417 Code128 (mỗi phần tử là 6 độ rộng bar-space-bar-space-bar-space)
_CODE128_PATTERNS = [
    "212222", "222122", "222221", "121223", "121322", "131222", "122213", "122312", "132212", "221213",
    "221312", "231212", "112232", "122132", "122231", "113222", "123122", "123221", "223211", "221132",
    "221231", "213212", "223112", "312131", "311222", "321122", "321221", "312212", "322112", "322211",
    "212123", "212321", "232121", "111323", "131123", "131321", "112313", "132113", "132311", "211313",
    "231113", "231311", "112133", "112331", "132131", "113123", "113321", "133121", "313121", "211331",
    "231131", "213113", "213311", "213131", "311123", "311321", "331121", "312113", "312311", "332111",
    "314111", "221411", "431111", "111224", "111422", "121124", "121421", "141122", "141221", "112214",
    "112412", "122114", "122411", "142112", "142211", "241211", "221114", "413111", "241112", "134111",
    "111242", "121142", "121241", "114212", "124112", "124211", "411212", "421112", "421211", "212141",
    "214121", "412121", "111143", "111341", "131141", "114113", "114311", "411113", "411311", "113141",
    "114131", "311141", "411131", "211412", "211214", "211232", "2331112",
]


def _widths_to_bits(pattern: str) -> str:
    bits = []
    for idx, ch in enumerate(pattern):
        bits.append(("1" if idx % 2 == 0 else "0") * int(ch))
    return "".join(bits)


def encode_code128b(text: str) -> str:
    """Mã hóa chuỗi ASCII (32..126) sang chuỗi bit ('1'=vạch đen, '0'=khoảng trắng) chuẩn Code128-B."""
    clean = "".join(ch for ch in str(text or "") if 32 <= ord(ch) <= 126)
    if not clean:
        return ""
    start_val = 104  # Start Code B
    checksum = start_val
    codes = [start_val]
    for pos, ch in enumerate(clean, start=1):
        val = ord(ch) - 32
        codes.append(val)
        checksum += pos * val
    codes.append(checksum % 103)
    codes.append(106)  # Stop
    return "".join(_widths_to_bits(_CODE128_PATTERNS[c]) for c in codes)


def _ascii_safe(s: str) -> str:
    n = unicodedata.normalize("NFKD", str(s or "").replace("Đ", "D").replace("đ", "d"))
    return "".join(ch for ch in n if not unicodedata.combining(ch))


def generate_spine_labels_pdf(
    dkcb_rows: list[dict],
    school_name: str = "",
    cols: int = 4,
    rows_per_page: int = 10,
    max_labels: int = 200,
) -> bytes:
    """
    Xuất tệp PDF khổ A4 (595 x 842 pt) chia lưới nhãn gáy + mã vạch Code128-B Số ĐKCB
    sẵn sàng in ra giấy decal A4 (mặc định 4x10 = 40 nhãn/trang).
    """
    import pymupdf as fitz

    items = list(dkcb_rows or [])
    if max_labels and max_labels > 0:
        items = items[:int(max_labels)]

    doc = fitz.open()
    page_w, page_h = 595.0, 842.0
    margin_x, margin_y = 20.0, 22.0
    gap_x, gap_y = 6.0, 4.0
    cell_w = (page_w - 2 * margin_x - (cols - 1) * gap_x) / cols
    cell_h = (page_h - 2 * margin_y - (rows_per_page - 1) * gap_y) / rows_per_page
    per_page = max(1, cols * rows_per_page)

    font_reg_path = r"C:\Windows\Fonts\arial.ttf"
    font_bld_path = r"C:\Windows\Fonts\arialbd.ttf"
    use_ttf = os.path.isfile(font_reg_path) and os.path.isfile(font_bld_path)

    if not items:
        items = [{"Số ĐKCB": "GK00001", "Tên Sách": "Chưa có dữ liệu", "Mã P.Loại": "000", "Tập": ""}]

    for page_idx in range(0, len(items), per_page):
        page = doc.new_page(width=page_w, height=page_h)
        if use_ttf:
            page.insert_font(fontname="FReg", fontfile=font_reg_path)
            page.insert_font(fontname="FBld", fontfile=font_bld_path)
            f_reg, f_bld = "FReg", "FBld"
        else:
            f_reg, f_bld = "helv", "hebo"

        chunk = items[page_idx:page_idx + per_page]
        for local_i, row in enumerate(chunk):
            r_idx = local_i // cols
            c_idx = local_i % cols
            x0 = margin_x + c_idx * (cell_w + gap_x)
            y0 = margin_y + r_idx * (cell_h + gap_y)
            rect = fitz.Rect(x0, y0, x0 + cell_w, y0 + cell_h)

            # Viền nhãn bo nhẹ & dải tiêu đề trường
            page.draw_rect(rect, color=(0.55, 0.62, 0.72), width=0.55)
            hdr_rect = fitz.Rect(x0, y0, x0 + cell_w, y0 + 11.5)
            page.draw_rect(hdr_rect, color=None, fill=(0.11, 0.21, 0.36))

            sch_txt = school_name if use_ttf else _ascii_safe(school_name)
            page.insert_text((x0 + 4, y0 + 8.5), sch_txt[:24], fontname=f_bld, fontsize=5.6, color=(1, 1, 1))

            ddc = str(row.get("Mã P.Loại") or "---").strip() or "---"
            title = str(row.get("Tên Sách") or "").strip()
            cutter = sx.make_title_cutter(title)
            vol = str(row.get("Tập") or "").strip()
            call_no = f"{ddc}  {cutter}" + (f" ({vol})" if vol else "")
            if not use_ttf:
                call_no = _ascii_safe(call_no)
                title = _ascii_safe(title)
            page.insert_text((x0 + 5, y0 + 22.0), call_no[:22], fontname=f_bld, fontsize=8.4, color=(0.06, 0.09, 0.16))

            # Vẽ mã vạch Code128-B vector sắc nét
            dkcb_code = str(row.get("Số ĐKCB") or "GK00001").strip()
            bits = encode_code128b(dkcb_code)
            bc_margin = 10.0
            bc_w_avail = cell_w - 2 * bc_margin
            mod_w = bc_w_avail / max(1, len(bits))
            bc_top = y0 + 25.5
            bc_bot = y0 + 50.5
            shape = page.new_shape()
            run_start = None
            for bi, bit in enumerate(bits + "0"):
                if bit == "1" and run_start is None:
                    run_start = bi
                elif bit == "0" and run_start is not None:
                    bx0 = x0 + bc_margin + run_start * mod_w
                    bx1 = x0 + bc_margin + bi * mod_w
                    shape.draw_rect(fitz.Rect(bx0, bc_top, bx1, bc_bot))
                    run_start = None
            shape.finish(color=None, fill=(0, 0, 0))
            shape.commit()

            # Số ĐKCB & Nhan đề rút gọn phía dưới
            page.insert_text((x0 + cell_w / 2 - len(dkcb_code) * 2.5, y0 + 60.0), dkcb_code, fontname=f_bld, fontsize=8.5, color=(0.06, 0.09, 0.16))
            short_t = (title[:24] + "...") if len(title) > 26 else title
            page.insert_text((x0 + 5, y0 + 70.5), short_t, fontname=f_reg, fontsize=6.0, color=(0.30, 0.36, 0.45))

    out = doc.tobytes()
    doc.close()
    return out


def save_slims_book_to_db(
    db: Any,
    info: dict,
    dkcb_alloc: dict | None = None,
    source: str = "desktop_slims_scan",
    copy_count: int = 1,
    save_uid: str = "",
) -> dict | None:
    """Chuẩn hóa hồ sơ SLiMS, đồng bộ ĐKCB/Cutter/DDC và lưu qua `LibraryDB.upsert_slims_book`."""
    if db is None or not isinstance(info, dict) or not str(info.get("title") or "").strip():
        return None

    from booksort.library import standards as lstd

    title = str(info["title"]).strip()
    author = str(info.get("author") or "").strip()
    co_authors = str(info.get("co_authors") or "").strip()
    publisher = str(info.get("publisher") or "").strip()
    pub_year_raw = str(info.get("publish_year") or "").strip()
    page_raw = str(info.get("page_count") or "").strip()
    ddc = str(info.get("ddc") or "").strip()
    price_parsed = _parse_price_vnd_safe(info.get("price_vnd"))
    price_val = price_parsed if price_parsed > 0 else None
    cnt = max(1, int(copy_count or 1))
    allocation = dkcb_alloc if isinstance(dkcb_alloc, dict) else {}
    alloc_codes = collect_dkcb_codes(allocation.get("dkcb_first"), allocation.get("dkcb_list"))
    if not alloc_codes:
        alloc_codes = collect_dkcb_codes(info.get("dkcb_scanned"))
    dkcb_first = alloc_codes[0] if alloc_codes else ""
    if dkcb_first:
        info["dkcb_scanned"] = dkcb_first
        parsed_dk = parse_dkcb_code(dkcb_first)
        if parsed_dk and cnt > 1 and len(alloc_codes) == 1:
            prefix, start_num, width = parsed_dk
            alloc_codes = [format_dkcb_code(prefix, start_num + i, width) for i in range(cnt)]
        cnt = max(cnt, len(alloc_codes))

    rec = info.get("slims_record")
    if dkcb_first and not isinstance(rec, dict):
        rec = info["slims_record"] = {}
    rec_payload = dict(rec) if isinstance(rec, dict) else {}
    if isinstance(rec, dict) or dkcb_first:
        if dkcb_first:
            rec_payload["Mã ĐKCB"] = dkcb_first
            if len(alloc_codes) > 1:
                rec_payload["Mã ĐKCB bổ sung"] = ", ".join(alloc_codes[1:])
                rec_payload["Mã Đoạn"] = format_dkcb_segments(alloc_codes)
            else:
                rec_payload["Mã Đoạn"] = str(allocation.get("dkcb_range") or sx.format_dkcb_range(dkcb_first, cnt)).strip()
        rec_payload["Nhan đề (Tên sách)"] = title
        rec_payload["Mã hóa tên sách"] = sx.make_title_cutter(title)
        rec_payload["Tác giả chính"] = author
        rec_payload["Đồng tác giả"] = co_authors
        rec_payload["Mã hóa T.Giả"] = lstd.vn_cutter_code(author, mode="author") if author else ""
        rec_payload["Nhà XB"] = publisher
        rec_payload["Năm XB"] = pub_year_raw
        rec_payload["Số trang"] = page_raw
        if ddc:
            rec_payload["Mã P.Loại"] = ddc
        rec_payload["Giá Bìa"] = price_val if price_val is not None else ""
        rec_payload["Số bản"] = cnt

    isbn_clean = normalize_isbn(info.get("isbn")) or None
    op_key = str(save_uid or info.get("save_uid") or "").strip()

    book_data: dict[str, Any] = {
        "isbn": isbn_clean,
        "title": title,
        "shelf_location": str(info.get("shelf_location_detail") or info.get("shelf_location") or "").strip(),
        "source": source,
    }
    if "author" in info:
        book_data["author"] = author
    if "publisher" in info:
        book_data["publisher"] = publisher
    if "publish_year" in info:
        book_data["publish_year"] = int(pub_year_raw) if pub_year_raw.isdigit() else None
    if "price_vnd" in info:
        book_data["price_vnd"] = price_val
    if "page_count" in info:
        book_data["page_count"] = int(page_raw) if page_raw.isdigit() else None

    res = db.upsert_slims_book(
        book_data,
        slims_record=rec_payload,
        copy_count=cnt,
        copy_mode="add" if alloc_codes else "preserve_or_grow",
        dkcb_codes=alloc_codes or None,
        save_uid=op_key,
        source=source,
    )
    saved_book = res["book"]
    final_sj = res["slims_record"]
    if isinstance(rec, dict) or final_sj:
        info["slims_record"] = final_sj
        eff_isbn = normalize_isbn(saved_book.get("isbn") or info.get("isbn"))
        info["isbd_card"] = lstd.format_isbd_card(final_sj, isbn=eff_isbn)
        row19 = info.get("standard_row_19") or {}
        info["marc21_mrk"] = lstd.build_marc21_text(
            final_sj,
            isbn=eff_isbn,
            bbk_code=row19.get("bbk_code", ""),
            row_19_id=row19.get("row_id", 19),
        )
    if res["replayed"] and final_sj.get("Mã ĐKCB"):
        info["dkcb_scanned"] = final_sj["Mã ĐKCB"]
    else:
        info["dkcb_scanned"] = dkcb_first or final_sj.get("Mã ĐKCB", "")
    info["dkcb_extra"] = final_sj.get("Mã ĐKCB bổ sung", "")
    return saved_book


if __name__ == "__main__":
    _, dkcb = sx.build_slims_from_invoice()
    pdf_bytes = generate_spine_labels_pdf(dkcb, max_labels=80)
    out_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "slims_exports")
    os.makedirs(out_dir, exist_ok=True)
    out_pdf = os.path.join(out_dir, "NhanGay_MaVach_HD_DEMO0001_Mau80.pdf")
    with open(out_pdf, "wb") as f:
        f.write(pdf_bytes)
    print(f"Generated 80 spine labels (2 A4 pages): {out_pdf} ({len(pdf_bytes):,} bytes)")
