# -*- coding: utf-8 -*-
"""Self-learning correction memory (LearnStore), synonyms, and offline ML classifier."""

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
from booksort.ocr.core import (
    AUTO_WEIGHT,
    FUZZY_CUTOFF,
    MIN_KEY_LEN,
    ML_MIN_SAMPLES,
    SKLEARN_OK,
    _LOG,
    atomic_save_json,
    normalize,
    text_compact,
)

if SKLEARN_OK:
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import Pipeline

# ============================ BỘ NHỚ TỰ HỌC ============================
# Bảng từ đồng nghĩa & mở rộng ngữ nghĩa cho AI Tiêu Chí Cục Bộ (Mode 3)
SEMANTIC_SYNONYMS = {
    "tu nhien": [
        "toan", "toan hoc", "dai so", "hinh hoc", "giai tich",
        "vat li", "vat ly", "physics", "hoa hoc", "chemistry",
        "sinh hoc", "biology", "tin hoc", "cong nghe", "khoa hoc tu nhien", "khtn",
    ],
    "khoa hoc tu nhien": [
        "toan", "toan hoc", "vat li", "vat ly", "hoa hoc", "sinh hoc", "tin hoc", "cong nghe", "khtn",
    ],
    "xa hoi": [
        "ngu van", "van hoc", "tap lam van", "lich su", "dia li", "dia ly", "atlat",
        "giao duc kinh te", "kinh te va phap luat", "kinh te", "phap luat", "gdktpl", "gdcd", "giao duc cong dan",
        "giao duc quoc phong", "quoc phong va an ninh", "gdqp", "khoa hoc xa hoi", "khxh",
    ],
    "khoa hoc xa hoi": [
        "ngu van", "van hoc", "lich su", "dia li", "dia ly", "kinh te", "phap luat", "gdktpl", "gdcd", "giao duc cong dan",
        "giao duc quoc phong", "quoc phong va an ninh", "khxh",
    ],
    "ngon ngu khac": [
        "tieng anh", "english", "tieng phap", "french", "tieng trung", "chinese",
        "tieng nhat", "japanese", "tieng han", "korean", "tieng duc", "german",
        "tieng nga", "russian", "ngoai ngu", "ngoai van",
    ],
    "tieng anh": ["english", "grammar", "vocabulary", "oxford", "cambridge", "ielts", "toeic", "toefl"],
    "ngoai ngu": [
        "tieng anh", "english", "tieng phap", "french", "tieng trung", "chinese",
        "tieng nhat", "japanese", "tieng han", "korean", "ielts", "toeic", "ngoai van",
    ],
    "truyen": [
        "truyen ngan", "truyen dai", "truyen tranh", "tieu thuyet", "truyen cuoi",
        "co tich", "truyen thieu nhi", "manga", "comic", "doraemon", "conan",
        "nguyen nhat anh", "toi thay hoa vang", "cho toi xin mot ve",
        "mat biec", "kinh van hoa", "co gai den tu hom qua", "de men phieu luu ky",
        "one piece", "naruto", "shin cau be", "harry potter", "sherlock holmes",
    ],
    "tieu thuyet": [
        "truyen", "novel", "fiction", "nguyen nhat anh", "nha gia kim", "cay cam ngot",
        "ernest hemingway", "the old man and the sea", "mikhail bulgakov", "master and margarita",
    ],
    "van hoc": [
        "ngu van", "tieu thuyet", "truyen ngan", "truyen dai", "tho", "nguyen nhat anh",
        "nam cao", "to hoai", "vu trong phung", "ngo tat to", "nguyen ngoc tu",
        "paulo coelho", "nha gia kim", "haruki murakami",
    ],
    "ky nang": [
        "tam ly", "ky nang song", "dac nhan tam", "hat giong tam hon", "quang ganh lo di",
        "tuoi tre dang gia", "atomic habits", "thoi quen nguyen tu", "cach nghi de thanh cong",
    ],
    "tam ly": [
        "ky nang", "ky nang song", "tam ly hoc", "dac nhan tam", "hat giong tam hon", "chua lanh",
    ],
    "kinh doanh": [
        "kinh te", "quan tri", "khoi nghiep", "marketing", "tai chinh", "cha giau cha ngheo", "day con lam giau",
    ],
    "thieu nhi": [
        "kim dong", "co tich", "truyen tranh", "doraemon", "conan", "de men",
        "hoang tu be", "than dong dat viet", "shin",
    ],
    "tin hoc": ["lap trinh", "python", "java", "c++", "cntt", "computer", "coding", "html", "javascript"],
    "lap trinh": ["python", "java", "c++", "pascal", "code", "coding", "software", "lap trinh", "program"],
    "toan": ["toan hoc", "dai so", "hinh hoc", "giai tich", "math", "mathematics"],
    "vat li": ["vat ly", "vatli", "vatly", "physics", "co hoc", "quang hoc", "dien tu"],
    "vat ly": ["vat li", "vatli", "vatly", "physics", "co hoc", "quang hoc", "dien tu"],
    "hoa hoc": ["chemistry", "huu co", "vo co"],
    "sinh hoc": ["biology", "di truyen", "te bao"],
    "ngu van": ["van hoc", "tac pham", "ngu van"],
    "lich su": ["su hoc", "lich su viet nam", "lich su the gioi"],
    "dia li": ["dia ly", "diali", "dialy", "atlat", "atlas"],
    "dia ly": ["dia li", "diali", "dialy", "atlat", "atlas"],
    "luyen thi": ["de thi", "thi thu", "on thi", "thpt", "de minh hoa", "tuyen chon", "danh gia nang luc"],
    "nang cao": ["chuyen sau", "boi duong", "hoc sinh gioi", "hsg", "chuyen de"],
    "truyen tranh": ["manga", "comic", "doraemon", "conan", "anime", "truyen"],
    "giao duc": ["gdvn", "nha xuat ban giao duc", "giao duc viet nam", "ket noi tri thuc", "chan troi sang tao", "canh dieu", "chuyen de hoc tap", "sach giao khoa", "sgk", "sach bai tap"],
    "gdvn": ["giao duc", "nha xuat ban giao duc", "ket noi tri thuc", "chan troi sang tao", "canh dieu", "chuyen de hoc tap", "sgk"],
    "kim dong": ["nha xuat ban kim dong", "nxb kim dong", "doraemon", "conan", "shin"],
    "nxb tre": ["nha xuat ban tre", "nxbtre"],
    "nha nam": ["nha nam", "cay cam ngot cua toi", "nha gia kim", "rung na uy"],
    "first news": ["tri viet", "hat giong tam hon", "dac nhan tam"],
    "ket noi tri thuc": ["ket noi", "ketnoitrithuc", "voi cuoc song", "kntt"],
    "chan troi sang tao": ["chan troi", "chantroisangtao", "ctst"],
    "canh dieu": ["canhdieu", "sach canh dieu"],
    "sbt": ["sach bai tap", "bai tap"],
    "sgk": ["sach giao khoa", "giao khoa"],
    "chuyen de": ["chuyen de hoc tap", "chuyendehoctap"],
    "tap 1": ["tap mot", "tap i"],
    "tap 2": ["tap hai", "tap ii"],
}


class LearnStore:
    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self.known = {}
        self._user_by_digits = {}
        self._last_mtime = 0.0
        self._load()

    def _read_mtime(self) -> float:
        try:
            return os.path.getmtime(self.path) if os.path.exists(self.path) else 0.0
        except OSError:
            return 0.0

    def __len__(self):
        with self.lock:
            return len(self.known)

    @staticmethod
    def _split_storage_key(raw_key: str, val: dict) -> tuple[str, str]:
        rec_mode = str((val or {}).get("mode") or "").strip().lower()
        if "::" in str(raw_key):
            mk, ck = str(raw_key).split("::", 1)
            return (rec_mode or mk.strip().lower()), ck.strip()
        return rec_mode, str(raw_key)

    @staticmethod
    def _is_trusted_src(val: dict) -> bool:
        return isinstance(val, dict) and str(val.get("src") or "user") in ("user", "web", "web_verify")

    def _rebuild_index(self):
        by_d = {}
        for k, val in self.known.items():
            if not self._is_trusted_src(val):
                continue
            bcode = val.get("bin")
            if not bcode:
                continue
            rec_mode, ckey = self._split_storage_key(k, val)
            d = re.sub(r"\D", "", ckey)
            by_d.setdefault(d, []).append((ckey, bcode, rec_mode))
        self._user_by_digits = by_d

    def _load(self):
        self.known = {}
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                loaded = json.load(f).get("known", {})
            if isinstance(loaded, dict):
                self.known = loaded
            self._migrate_to_2servo()
        except FileNotFoundError:
            _LOG.debug("Bỏ qua lỗi (%s:1681)", __name__, exc_info=True)
        except (OSError, json.JSONDecodeError, ValueError, TypeError, AttributeError, KeyError) as e:
            try:
                os.replace(self.path, self.path + ".bak")
            except OSError:
                _LOG.debug("Bỏ qua lỗi (%s:1686)", __name__, exc_info=True)
            try:
                dbglog.log_debug_error(
                    "ERR_LEARN_STORE_CORRUPT",
                    "Tệp dữ liệu đã dạy bị hỏng, đã sao lưu sang .bak và khởi tạo mới",
                    level="WARNING",
                    path=self.path,
                    err=e,
                )
            except (OSError, ValueError, TypeError, AttributeError, RuntimeError):
                _LOG.debug("Bỏ qua lỗi (%s:1696)", __name__, exc_info=True)
        self._last_mtime = self._read_mtime()
        self._rebuild_index()

    def reload_if_changed(self) -> bool:
        """Tải lại bộ nhớ tự học từ learned_books.json khi Web vừa xác nhận/xóa mẫu."""
        with self.lock:
            cur_mt = self._read_mtime()
            if cur_mt > (self._last_mtime + 1e-6):
                self._load()
                return True
            return False

    def _migrate_to_2servo(self):
        for v in self.known.values():
            if not isinstance(v, dict):
                continue
            old_cat = v.pop("cat", None)
            if old_cat is not None:
                if old_cat in ("1L", "LOP10"):
                    v["bin"] = "1R"
                elif old_cat in ("1R", "LOP11"):
                    v["bin"] = "2R"
                elif old_cat in ("2R", "LOP12", "PASS", "KHAC", "ATLAT"):
                    v["bin"] = "PASS"
            else:
                code = v.get("bin", "")
                if code in ("1L", "LOP10"):
                    v["bin"] = "1R"
                elif code == "LOP11":
                    v["bin"] = "2R"
                elif code in ("LOP12", "KHAC", "ATLAT"):
                    v["bin"] = "PASS"
            v.setdefault("src", "user")

    def _save(self):
        if len(self.known) > 200:
            from booksort.core.io_utils import atomic_write_json
            ok = atomic_write_json(self.path, {"known": self.known}, separators=(",", ":"), ensure_ascii=False)
        else:
            ok = atomic_save_json(self.path, {"known": self.known})
        if ok:
            self._last_mtime = self._read_mtime()
        else:
            _LOG.warning("Không thể lưu bộ nhớ tự học vào %s", self.path)

    def retract_user_pattern(self, text, previous, mode_key):
        compact = text_compact(text)
        raw_mk = str(mode_key or "")
        mk = raw_mk.strip().lower()
        candidates = []
        if mk:
            candidates.append(f"{mk}::{compact}")
        raw_stripped = raw_mk.strip()
        if raw_stripped and raw_stripped != mk:
            candidates.append(f"{raw_stripped}::{compact}")
        if raw_mk and raw_mk not in (mk, raw_stripped):
            candidates.append(f"{raw_mk}::{compact}")
        if not mk:
            candidates.append(compact)
        with self.lock:
            removed = False
            for key in candidates:
                record = self.known.get(key)
                if isinstance(record, dict) and record.get("src", "user") == "user" and record.get("bin") == previous:
                    del self.known[key]
                    removed = True
            if not removed and mk:
                for k in list(self.known.keys()):
                    rec = self.known.get(k)
                    if not isinstance(rec, dict) or rec.get("src", "user") != "user" or rec.get("bin") != previous:
                        continue
                    rec_mode, ckey = self._split_storage_key(k, rec)
                    if ckey == compact and rec_mode == mk:
                        del self.known[k]
                        removed = True
            if removed:
                self._rebuild_index()
                self._save()

    def add(self, text: str, bin_code: str, src: str = "user", mode_key: str = "") -> bool:
        key = text_compact(text)
        if len(key) < MIN_KEY_LEN:
            return False
        mk = str(mode_key or "").strip().lower()
        store_key = f"{mk}::{key}" if mk else key
        new_rec = {"bin": bin_code, "text": text.strip()[:140], "src": src}
        if mk:
            new_rec["mode"] = mk
        with self.lock:
            old = self.known.get(store_key)
            if src == "auto" and old and old.get("src") == "user":
                return False
            if old == new_rec:
                return True
            self.known[store_key] = new_rec
            self._rebuild_index()
            self._save()
        return True

    def counts(self):
        with self.lock:
            n_user = sum(1 for v in self.known.values() if self._is_trusted_src(v))
            return n_user, len(self.known) - n_user

    def samples(self, src=None, mode_key: str = None):
        mk = str(mode_key or "").strip().lower() if mode_key is not None else None
        with self.lock:
            out = []
            for k, v in self.known.items():
                rec_src = v.get("src", "user")
                if src == "user":
                    if not self._is_trusted_src(v):
                        continue
                elif src is not None and rec_src != src:
                    continue
                if mk is not None:
                    rec_mode, _ = self._split_storage_key(k, v)
                    if rec_mode:
                        if rec_mode != mk:
                            continue
                    elif mk not in ("", "mode1", "mode4"):
                        continue
                norm_src = "user" if rec_src in ("web", "web_verify") else rec_src
                if not v.get("bin"):
                    continue
                out.append((v.get("text", ""), v["bin"], norm_src))
            return out

    def lookup(self, text: str, mode_key: str = ""):
        key = text_compact(text)
        if len(key) < MIN_KEY_LEN:
            return None
        mk = str(mode_key or "").strip().lower()
        with self.lock:
            if mk:
                v_scoped = self.known.get(f"{mk}::{key}")
                if self._is_trusted_src(v_scoped) and v_scoped.get("bin"):
                    return v_scoped["bin"], 1.0
            if mk in ("", "mode1", "mode4"):
                v_legacy = self.known.get(key)
                if self._is_trusted_src(v_legacy) and v_legacy.get("bin") and str(v_legacy.get("mode") or "") in ("", mk):
                    return v_legacy["bin"], 1.0
            digits = re.sub(r"\D", "", key)
            cands = self._user_by_digits.get(digits, ())
            best, best_r = None, 0.0
            k_len = len(key)
            for cand in cands:
                if len(cand) >= 3:
                    ckey, bcode, rec_mode = cand[0], cand[1], cand[2]
                else:
                    ckey, bcode, rec_mode = cand[0], cand[1], ""
                if mk:
                    if rec_mode:
                        if rec_mode != mk:
                            continue
                    elif mk not in ("mode1", "mode4"):
                        continue
                elif rec_mode:
                    continue
                clen = len(ckey)
                if clen == 0 or (min(k_len, clen) / float(max(k_len, clen))) < FUZZY_CUTOFF:
                    continue
                r = difflib.SequenceMatcher(None, key, ckey).ratio()
                if r > best_r:
                    best, best_r = bcode, r
        return (best, best_r) if best_r >= FUZZY_CUTOFF else None


# ============================ MACHINE LEARNING ============================
class MLClassifier:
    def __init__(self):
        self.available = SKLEARN_OK
        self.lock = threading.Lock()
        self.model = None
        self.n_user = 0
        self.n_auto = 0

    @staticmethod
    def _pipeline():
        return Pipeline([
            ("tfidf", TfidfVectorizer(analyzer="char_wb", ngram_range=(2, 4), sublinear_tf=True)),
            ("clf", LogisticRegression(C=12.0, max_iter=1500, class_weight="balanced")),
        ])

    def train(self, samples) -> bool:
        if not self.available:
            return False
        texts = [normalize(t) for t, _, _ in samples]
        ys = [b for _, b, _ in samples]
        n_user = sum(1 for _, _, src in samples if src == "user")
        model = None
        if len(samples) >= ML_MIN_SAMPLES and len(set(ys)) >= 2:
            weights = [1.0 if src == "user" else AUTO_WEIGHT for _, _, src in samples]
            try:
                model = self._pipeline().fit(texts, ys, clf__sample_weight=weights)
            except (ValueError, TypeError, RuntimeError):
                model = None
        with self.lock:
            self.model, self.n_user, self.n_auto = model, n_user, len(samples) - n_user
        return model is not None

    def predict(self, text: str):
        with self.lock:
            model = self.model
        if model is None or not text.strip():
            return None
        try:
            probs = model.predict_proba([normalize(text)])[0]
            i = int(probs.argmax())
            return str(model.classes_[i]), float(probs[i])
        except (ValueError, TypeError, AttributeError, IndexError, RuntimeError):
            return None

