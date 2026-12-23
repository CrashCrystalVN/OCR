# -*- coding: utf-8 -*-
"""
app_gui_ocr.py - Lõi xử lý thị giác máy tính, OCR (EasyOCR GPU/CPU), sửa lỗi tiếng Việt & phân loại sách
cho Hệ thống Băng Tải 2-SERVO BookSort AI.

Thành phần chính:
  - Phát hiện khung bìa sách (find_book_roi, find_book_roi_fast, locate_book) & nắn thẳng góc nghiêng (estimate_skew_angle, rotate_bound_bgr).
  - Nhận diện chữ đa góc tối ưu ngân sách thời gian (ocr_book_crop, enhance_for_ocr, _extract_ocr_layout).
  - Sửa lỗi dấu tiếng Việt & nhiễu ký tự OCR (fix_ocr_typos, is_meaningful_ocr_text).
  - Bộ luật phân loại nhanh 4 chế độ (fast_rule, fast_rule_2servo, detect_subject_and_grade, MLClassifier, LearnStore, InventoryManager).
"""

import copy
import csv
import difflib
import json
import math
import os
import queue  # noqa: F401
import re
import sys
import threading
import time
import unicodedata

import cv2
import numpy as np
import requests
from booksort.core import debug_logger as dbglog
import logging

_LOG = logging.getLogger(__name__)

try:
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import Pipeline
    SKLEARN_OK = True
except ImportError:
    SKLEARN_OK = False

# ============================ CẤU HÌNH HỆ THỐNG ============================
BAUD = 115200
CAM_W, CAM_H = 1280, 720
MAX_FRAME_W = 1920
DETECT_W = 640
PREVIEW_W = 480
WARMUP_FRAMES = 8

DEFAULT_BIN = "PASS"
DEFAULT_MODE = "mode1"

USE_FAST_RULE = True
ROI_PAD = 25

from booksort.core.paths import project_root as _project_root
BASE_DIR = os.environ.get("BOOKSORT_DATA_DIR") or _project_root()
CONFIG_FILE = os.path.join(BASE_DIR, "config.json")
LEARN_FILE = os.path.join(BASE_DIR, "learned_books.json")
SCAN_LOG_FILE = os.path.join(BASE_DIR, "scan_log.csv")
SCANS_DIR = os.path.join(BASE_DIR, "scans")
INVENTORY_FILE = os.path.join(BASE_DIR, "inventory.json")

FUZZY_CUTOFF = 0.88
FEWSHOT_K = 5
MIN_KEY_LEN = 4

ML_MIN_SAMPLES = 8
AUTO_WEIGHT = 0.5
STAT_KEYS = ("ok", "fix", "ocr_bad", "cls_bad", "ml_n", "ml_ok", "llm_n", "llm_ok", "ag_n", "ag_ok", "cf_n", "cf_ok")
CSV_HEADER = ["time", "event", "scan_id", "ocr_text", "bin", "via", "ai_note", "ml_bin", "ml_conf", "llm_bin",
              "agree", "ocr_conf", "ocr_frames", "ocr_agree", "t_ocr_ms", "t_cls_ms", "t_cmd_ms", "ocr_bad", "image",
              "mode_key", "engine"]

OCR_MAX_FRAMES = 3
OCR_MIN_WORD_CONF = 0.18


# ============================ TIỆN ÍCH AN TOÀN FILE ============================
def atomic_save_json(path: str, data: dict) -> bool:
    """Ghi JSON nguyên tử + khóa liên tiến trình (xem booksort.core.io_utils)."""
    try:
        from booksort.core.io_utils import atomic_write_json
        return atomic_write_json(path, data, indent=2, ensure_ascii=False)
    except (ImportError, OSError, ValueError, TypeError):
        _LOG.warning("Không ghi được JSON: %s", path, exc_info=True)
        return False



from booksort.ocr.inventory import InventoryManager  # noqa: E402,F401

# ============================ CHUẨN HÓA & SỬA LỖI OCR ============================
def strip_accents(text: str) -> str:
    text = text.replace("Đ", "D").replace("đ", "d")
    text = unicodedata.normalize("NFD", text)
    return "".join(ch for ch in text if unicodedata.category(ch) != "Mn")


def normalize(text: str) -> str:
    return re.sub(r"\s+", " ", strip_accents(text).lower()).strip()


def text_compact(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", normalize(text))


_SUBJ_TYPO_REGEX = (
    r"toan|toán|van|văn|ngu van|ngữ văn|hoa|hóa|hoa hoc|hóa học|"
    r"sinh|sinh hoc|sinh học|vat li|vật lí|vat ly|vật lý|"
    r"su|sử|lich su|lịch sử|dia|địa|dia li|địa lí|dia ly|địa lý|"
    r"anh|tieng anh|tiếng anh|english|tin|tin hoc|tin học|"
    r"cong nghe|công nghệ|gdktpl|phap luat|pháp luật"
)


def _has_kw(norm: str, compact: str, kw: str) -> bool:
    """Khớp từ khóa an toàn: tránh bắt nhầm từ ngắn ('hoa' trong 'giao khoa') và phần trong âm tiết ('hoa hoc' trong 'khoa hoc')."""
    if not kw:
        return False
    if " " not in kw and len(kw) <= 4:
        return bool(re.search(rf"\b{re.escape(kw)}\b", norm))
    parts = [re.escape(p) for p in kw.split() if p]
    if parts:
        pat_spaced = r"(?<![a-z])(?:sgk|sbt|sach|mon)?" + r"[\s\-_/.,]*".join(parts) + r"(?![a-z])"
        if re.search(pat_spaced, norm):
            return True
    tc = text_compact(kw)
    if not tc or tc not in compact:
        return False
    if parts:
        joined_pat = r"(?<![a-z])(?:sgk|sbt|sach|mon)?" + r"\s*".join(parts) + r"(?![a-z])"
        norm_nopunct = re.sub(r"[^a-z0-9\s]", "", norm)
        if re.search(joined_pat, norm_nopunct):
            return True
    return False


_SPLIT_SUBJECT_PAIRS = [
    ("ngu", "van"), ("vat", "li"), ("vat", "ly"), ("lich", "su"),
    ("dia", "li"), ("dia", "ly"), ("hoa", "hoc"), ("sinh", "hoc"),
    ("tin", "hoc"), ("cong", "nghe"), ("giao", "khoa"), ("ket", "noi"),
    ("chan", "troi"), ("canh", "dieu"), ("chuyen", "de"),
]


def _has_subject_cue(norm: str, compact: str) -> bool:
    if any(_has_kw(norm, compact, kw) for kw in _SUBJECT_KEYWORDS):
        return True
    for a, b in _SPLIT_SUBJECT_PAIRS:
        if _has_kw(norm, compact, a) and _has_kw(norm, compact, b):
            return True
    return False


def fix_ocr_typos(text: str) -> str:
    if not text:
        return text
    t = text.lower()
    # Chuẩn hóa viết tắt tiếng Anh ('ll) trước khi bỏ dấu nháy để tránh 'll' -> '11'
    t = re.sub(r"\b(i|we|he|she|you|they|it|that|there|who)['’]ll\b", r"\g<1> will", t, flags=re.I)
    # Loại bỏ ký tự rác OCR thường gặp (@, #, ~, ^, _, \, |, ngoặc, nháy...) mà vẫn giữ dấu tiếng Việt À-ỹ
    t = re.sub(r"[\{\}\(\)\[\]\|'\"`@#~^_\\=<>•★☆]+", " ", t)
    t = re.sub(r"\s+", " ", t).strip()

    # Sửa lỗi OCR phổ biến trên tên môn SGK & NXB tiếng Việt (vd: 'ioáhọc' -> 'hóa học', 'lịchsử' -> 'lịch sử', 'hịch sử' -> 'lịch sử')
    t = re.sub(r"\b[il1]o[aá]\s*h[oọ]c\b", "hóa học", t, flags=re.I)
    t = re.sub(r"\b[il1]oahoc\b", "hóa học", t, flags=re.I)
    t = re.sub(r"\bo[aá]n\s*(10|11|12)\b", r"toán \g<1>", t, flags=re.I)
    t = re.sub(
        r"\b[hl41u][iị]ch\s*s[ửủùúu]\b|\b[hl41u][iị]chs[ửủùúu]\b|\blich\s+is[ửủùúu]\b|\b(?:l|u)ch\s*s[ửủùúu]\b|\b(?:l|u)chs[ửủùúu]\b",
        "lịch sử", t, flags=re.I,
    )
    t = re.sub(r"\bngữvăn\b|\bnguvan\b|\bn[gc][ữứừửựưủùúu]\s*v[ăaằắẳẵặâầấẩẫậ]n\b", "ngữ văn", t, flags=re.I)
    t = re.sub(
        r"\bv[aăâậàáảãạ][tr]\s*l[íìỉĩịiy1u]\b|\bv[aăâậàáảãạ][tr]l[íìỉĩịiy1u]\b|\bv[aăâậ]t\s*v\b|\bv[aăâậ]tv\b|\bv[ậâ]t\s*u\b|\bv[ậâ]tu\b",
        "vật lí", t, flags=re.I,
    )
    t = re.sub(r"\bh+o[aáàảãạ]\s*h[oọòóỏõôộ]c\b|\bh+o[aáàảãạ]h[oọòóỏõôộ]c\b", "hóa học", t, flags=re.I)
    t = re.sub(r"\bt[il1][ếeêéèẻẽệẩầấ]n[gq]\s*an[hkil1]2\b", "tiếng anh 12", t, flags=re.I)
    t = re.sub(r"\bt[il1][ếeêéèẻẽệẩầấ]n[gq]\s*an[hkil1]\b", "tiếng anh", t, flags=re.I)
    t = re.sub(r"\bsinhhọc\b|\bsinhhoc\b", "sinh học", t, flags=re.I)
    t = re.sub(r"\bđịal[íiy]\b|\bdial[iy]\b", "địa lí", t, flags=re.I)
    t = re.sub(r"\btinhọc\b|\btinhoc\b", "tin học", t, flags=re.I)
    t = re.sub(
        r"\bcôngnghệ\b|\bcongnghe\b|\bconong(?:\s*noka)?\b|\bc[o0][nm][o0]\s*n[o0][hk][an]\b|\bg[o0]n[o0]\s*n[o0]hn\b|\bc[o0][nm][o0]w[o0][mh][ae]t?\b|\bc[o0][nm]g?nch[eê]\b",
        "công nghệ", t, flags=re.I,
    )
    t = re.sub(r"\b(?:[g]?iao\s*d[uụ]c\s*k[il]nh\s*t[eếd]|duck[il]nk?t[eếd])\b", "giáo dục kinh tế", t, flags=re.I)
    t = re.sub(r"\bph[il]?[aá]p\s*lu[aậ]t\b|\bphi?apluat\b", "pháp luật", t, flags=re.I)
    t = re.sub(r"\bnhaxuatbangiao(?:duc)?\b", "nhà xuất bản giáo dục", t, flags=re.I)
    t = re.sub(r"\bnh[àa]xu[ấa]tb[ảa]n\b|\bnhaxuatban\b", "nhà xuất bản", t, flags=re.I)
    t = re.sub(r"\bgi[áa]od[ụu]c\b|\bgiaoduc\b", "giáo dục", t, flags=re.I)
    t = re.sub(r"\bdao[tu]ao\b|\bdaotao\b", "đào tạo", t, flags=re.I)
    t = re.sub(r"\b(?:don|đơn)\s+xin\s*(?:ph|p[il1])[eê]p\b", "đơn xin phép", t, flags=re.I)

    # Khôi phục dấu tiếng Việt cho các cụm từ bìa sách/NXB/tác giả hay bị EasyOCR mất dấu
    vn_accent_fixes = (
        (r"\bnha\s+xuat\s+ban\b", "nhà xuất bản"),
        (r"\bxuat\s+ban\s+gi[áa]o\s+d[ụu]c\b", "xuất bản giáo dục"),
        (r"\bgiao\s+duc\s+viet\s+nam\b", "giáo dục việt nam"),
        (r"\bbo\s+giao\s+duc\s+va\s+dao\s+tao\b", "bộ giáo dục và đào tạo"),
        (r"\btong\s+chu\s+bien\b", "tổng chủ biên"),
        (r"\bdong\s+chu\s+bien\b", "đồng chủ biên"),
        (r"\bchu\s+bien\b", "chủ biên"),
        (r"\btac\s+gia\b", "tác giả"),
        (r"\bngu\s+van\b", "ngữ văn"),
        (r"\bvat\s+l[iy]\b", "vật lí"),
        (r"\bhoa\s+hoc\b", "hóa học"),
        (r"\bsinh\s+hoc\b", "sinh học"),
        (r"\blich\s+su\b", "lịch sử"),
        (r"\bdia\s+l[iy]\b", "địa lí"),
        (r"\btieng\s+anh\b", "tiếng anh"),
        (r"\btin\s+hoc\b", "tin học"),
        (r"\bcong\s+nghe\b", "công nghệ"),
        (r"\btap\s+mot\b", "tập một"),
        (r"\btap\s+hai\b", "tập hai"),
        (r"\bsach\s+giao\s+khoa\b", "sách giáo khoa"),
        (r"\bket\s+noi\s+tri\s+thuc\b", "kết nối tri thức"),
        (r"\bchan\s+troi\s+sang\s+tao\b", "chân trời sáng tạo"),
        (r"\bcanh\s+dieu\b", "cánh diều"),
    )
    for pat, rep in vn_accent_fixes:
        t = re.sub(pat, rep, t, flags=re.I)

    # 1. Sửa lớp/khối (có dấu lẫn không dấu): 'lop ll', 'lớp 1l', 'lop l0', 'lớp 1o', 'khối xi', etc.
    t = re.sub(r"\b(lop|lớp|khoi|khối)\s*(?:so\s*)?(1[o0q]|l[o0]|i[o0]|x)\b", r"\g<1> 10", t, flags=re.I)
    t = re.sub(r"\b(lop|lớp|khoi|khối)\s*(?:so\s*)?([1l]{2}|[1l]i|i[1l]|ii|xi)\b", r"\g<1> 11", t, flags=re.I)
    t = re.sub(r"\b(lop|lớp|khoi|khối)\s*(?:so\s*)?([1li]2|1z|iz|xii)\b", r"\g<1> 12", t, flags=re.I)

    # 2. Với các môn học: sửa theo ngữ cảnh sau tên môn (Toán 1O, Lịch sử ll, Vật lí 12, etc.)
    t = re.sub(rf"\b({_SUBJ_TYPO_REGEX})\s*(?:tap\s*\d+\s*)?(?:chuyen de\s*)?(?:lop\s*|lớp\s*)?(1[o0q]|l[o0]|i[o0]|x)\b", r"\g<1> 10", t, flags=re.I)
    t = re.sub(rf"\b({_SUBJ_TYPO_REGEX})\s*(?:tap\s*\d+\s*)?(?:chuyen de\s*)?(?:lop\s*|lớp\s*)?([1l]{{2}}|[1l]i|i[1l]|ii|xi)\b", r"\g<1> 11", t, flags=re.I)
    t = re.sub(rf"\b({_SUBJ_TYPO_REGEX})\s*(?:tap\s*\d+\s*)?(?:chuyen de\s*)?(?:lop\s*|lớp\s*)?([1li]2|1z|iz|xii)\b", r"\g<1> 12", t, flags=re.I)
    t = re.sub(rf"\b({_SUBJ_TYPO_REGEX})\s*(?:tap\s*\d+\s*|tập\s*\d+\s*)?(?:lop\s*|lớp\s*)?0\b", r"\g<1> 10", t, flags=re.I)

    # 3. Ký tự đứng riêng lẻ hoặc sau các bộ sách phổ biến (hỗ trợ cả có dấu & không dấu)
    t = re.sub(r"\b(kết nối|ket noi|chân trời|chan troi|cánh diều|canh dieu|sgk|sbt)\s*([1l]{2}|ii)\b", r"\g<1> 11", t, flags=re.I)
    t = re.sub(r"\b(kết nối|ket noi|chân trời|chan troi|cánh diều|canh dieu|sgk|sbt)\s*(1[o0q]|l[o0]|x)\b", r"\g<1> 10", t, flags=re.I)
    t = re.sub(r"\b(kết nối|ket noi|chân trời|chan troi|cánh diều|canh dieu|sgk|sbt)\s*([1li]2|1z|xii)\b", r"\g<1> 12", t, flags=re.I)
    t = re.sub(r"\b1[oOqQọỏòóõôơ]\b", "10", t)
    t = re.sub(r"\b[li]2\b", "12", t)
    t = re.sub(r"\b[1l]{2}\b", "11", t)

    # 4. Khi sách nghiêng mạnh (-30°), số '10' hay bị OCR đọc nhầm thành '70' và '11' tách thành '1 1'
    # Chỉ sửa khi câu có dấu hiệu rõ ràng của SGK Việt Nam (không ảnh hưởng sách ngoại văn/giá tiền)
    norm_chk = normalize(t)
    comp_chk = text_compact(t)
    if _has_subject_cue(norm_chk, comp_chk):
        t = re.sub(r"(?<!\d)(?<!/)(?<!\.)70(?!\d|[\.,]000)", "10", t)
        t = re.sub(r"(?<!\d)(?<!/)(?<!\.)71(?!\d|[\.,]000)", "11", t)
        t = re.sub(r"(?<!\d)(?<!/)(?<!\.)77(?!\d|[\.,]000)", "11", t)
        t = re.sub(r"(?<!\d)(?<!/)(?<!\.)72(?!\d|[\.,]000)", "12", t)
        t = re.sub(r"(?<!\d)1\s+1(?!\d)", "11", t)
    return t


_SUBJECT_KEYWORDS = [
    "toan", "hinh hoc", "dai so", "giai tich", "toan hoc", "toanhoc",
    "ngu van", "nguvan", "van hoc", "vanhoc", "tieng viet", "tiengviet", "tap lam van",
    "tieng anh", "tienganh", "english", "global success", "friends global", "bright", "ilearn", "smart world", "macmillan", "pearson",
    "vat li", "vat ly", "vatli", "vatly", "vat li hoc", "vat ly hoc", "physics",
    "hoa hoc", "hoahoc", "hoa", "chemistry", "sinh hoc", "sinhhoc", "sinh", "biology",
    "lich su", "lichsu", "su", "dia li", "dia ly", "diali", "dialy", "dia",
    "kinh te va phap luat", "kinh te phap luat", "gdktpl", "phap luat", "gdcd", "cong dan", "giao duc kinh te",
    "tin hoc", "tinhoc", "cong nghe", "congnghe",
    "hoat dong trai nghiem", "trai nghiem huong nghiep", "hdtn", "trai nghiem", "giao duc quoc phong", "quoc phong", "gdqp",
    "giao duc the chat", "the chat", "am nhac", "my thuat",
    "sach giao khoa", "sach bai tap", "chuyen de hoc tap", "sgk", "sbt", "chuyen de", "hoc tap", "chuyendehoctap", "bai tap",
    "ket noi tri thuc", "ketnoitrithuc", "chan troi sang tao", "chantroisangtao", "canh dieu", "canhdieu", "cung kham pha"
]

# Các mẫu nhận diện lớp học (chỉ chạy mẫu số trần trên norm để tránh bắt nhầm giá tiền 10.000, ngày 10/11, ISBN)
_GRADE_PATTERNS_STRICT = [
    (re.compile(r"\b(?:lop|khoi)\s*(?:so\s*)?(10|x)\b", re.I), "10"),
    (re.compile(r"\b(?:lop|khoi)\s*(?:so\s*)?(11|xi)\b", re.I), "11"),
    (re.compile(r"\b(?:lop|khoi)\s*(?:so\s*)?(12|xii)\b", re.I), "12"),
    (re.compile(r"\b(?:toan|toanhoc|nguvan|van|tienganh|english|vatli|vatly|ly|li|hoahoc|hoa|sinhhoc|sinh|lichsu|su|dialy|diali|dia|gdktpl|phapluat|tinhoc|congnghe|hdtn|gdqp|gdtc|amnhac|mythuat|chuyende|sbt|sgk)\s*(?:lop|khoi)?\s*(10|11|12)\b(?!\s*(?:[.,]\d{3}|đ|d\b|vnđ|vnd|nghìn|nghin|k\b))", re.I), None),
    (re.compile(r"(?:toan|van|vatli|vatly|ly|li|hoahoc|hoa|sinhhoc|sinh|lichsu|su|dialy|diali|dia|tinhoc|congnghe|tienganh)(10|11|12)(?![\d.,]|\s*(?:đ|d\b|vnđ|vnd))", re.I), None),
]
_GRADE_BARE_PATTERN = re.compile(r"(?<!\d)(?<!/)(?<!\.)(10|11|12)(?!\d|[\.,]000|/\d|:\d)")


def _extract_grade(norm: str, compact: str):
    for pat, gr in _GRADE_PATTERNS_STRICT:
        m = pat.search(norm) or pat.search(compact)
        if m:
            return gr if gr is not None else m.group(1)
    # Số trần chỉ kiểm tra trên norm (giữ nguyên dấu chấm/gạch chéo để loại trừ giá tiền, ngày tháng)
    m_bare = _GRADE_BARE_PATTERN.search(norm)
    if m_bare:
        return m_bare.group(1)
    return None


def _extract_other_grade(norm: str, compact: str):
    """Phát hiện sách lớp 1..9 (Tiểu học / THCS) để phân biệt với sách THPT 10/11/12."""
    if not norm:
        return None
    norm_no_vol = re.sub(r"\b(?:tap|phan|quyen|chuong|bai|so)\s*(?:so\s*)?\d+\b", " ", norm)
    m_lk = re.search(r"\b(?:lop|khoi)\s*(?:so\s*)?([1-9])\b", norm_no_vol)
    if m_lk:
        return m_lk.group(1)
    m_sub = re.search(
        r"\b(?:toan|ngu van|van|tieng viet|tieng anh|english|vat li|vat ly|hoa hoc|hoa|sinh hoc|sinh|lich su|su|dia li|dia ly|dia|khtn|khoa hoc tu nhien|tin hoc|cong nghe|gdcd|dao duc|tu nhien va xa hoi|am nhac|my thuat)\s*(?:lop|khoi)?\s*([1-9])\b",
        norm_no_vol,
    )
    if m_sub:
        return m_sub.group(1)
    return None


# ============================ PHÁT HIỆN MÔN & LỚP (KIỂM KÊ) ============================
SUBJECT_PATTERNS = [
    ("Toán", ["toan", "hinh hoc", "dai so", "giai tich", "toanhoc"]),
    ("Ngữ Văn", ["ngu van", "van hoc", "tieng viet", "tap lam van", "nguvan", "van"]),
    ("Tiếng Anh", ["tieng anh", "tienganh", "english", "global success", "friends global", "bright", "smart world", "ilearn", "macmillan"]),
    ("Vật Lí", ["vat li", "vat ly", "vatli", "vatly", "physics"]),
    ("Hóa Học", ["hoa hoc", "hoahoc", "chemistry", "hoa"]),
    ("Sinh Học", ["sinh hoc", "sinhhoc", "biology", "sinh"]),
    ("Lịch Sử", ["lich su", "lichsu", "su"]),
    ("Địa Lí", ["dia li", "dia ly", "diali", "dialy", "atlat", "atlas", "dia"]),
    ("GDKT & PL", ["kinh te", "phap luat", "gdktpl", "gdcd", "cong dan"]),
    ("Tin Học", ["tin hoc", "tinhoc", "lap trinh", "tin"]),
    ("Công Nghệ", ["cong nghe", "congnghe"]),
    ("HĐTN & HN", ["hoat dong trai nghiem", "trai nghiem", "hdtn"]),
    ("GDQP & AN", ["quoc phong", "an ninh", "gdqp"]),
]


STORY_BOOK_KEYWORDS = (
    "truyen tranh", "truyen", "comic", "manga", "doraemon", "conan", "tieu thuyet",
    "hoa vang", "tuoi tho", "nguyen nhat anh", "nha gia kim", "dac nhan tam",
    "hat giong tam hon", "tuoi tre dang gia", "to hoai", "harry potter", "sherlock holmes",
    "one piece", "naruto", "shin cau be", "de men phieu luu", "cay cam ngot", "mat biec",
    "kinh van hoa", "co gai den tu hom qua", "cho toi xin mot ve", "quang ganh lo di",
    "atomic habits", "thoi quen nguyen tu", "cha giau cha ngheo", "day con lam giau",
    "hoang tu be", "than dong dat viet", "tap tho",
    "mikhail bulgakov", "bulgakov", "master and margarita", "margarita", "ernest hemingway",
    "haruki murakami", "paulo coelho",
)


def _match_story_keywords(norm: str, compact: str) -> bool:
    if not norm:
        return False
    norm_s = re.sub(r"\b(?:di truyen|truyen tai|truyen thong|truyen tin|truyen hinh|truyen nhiem)\b", " ", norm)
    comp_s = text_compact(norm_s)
    return any(_has_kw(norm_s, comp_s, kw) for kw in STORY_BOOK_KEYWORDS)


_NON_BOOK_DOC_KEYWORDS = (
    "don xin phep",
    "giay xin phep",
    "giay nghi phep",
    "cong hoa xa hoi chu nghia",
    "doc lap tu do hanh phuc",
)


def _is_non_book_document(norm: str, compact: str) -> bool:
    """Phát hiện văn bản / giấy tờ hành chính rời rạc không phải sách (vd: đơn xin phép)."""
    if not norm:
        return False
    return any(_has_kw(norm, compact, kw) for kw in _NON_BOOK_DOC_KEYWORDS)


def detect_subject_and_grade(text: str):
    fixed = fix_ocr_typos(text)
    norm = normalize(fixed)
    compact = text_compact(fixed)

    grade = _extract_grade(norm, compact)
    subj = _detect_subject_scored(norm, compact) or "Khác & Truyện"
    return subj, grade or "Khác"


def _detect_subject_scored(norm: str, compact: str):
    """Nhận diện môn học có chấm điểm & chống nhầm từ đơn ('hoa' trong hoa vàng, 'sinh' trong học sinh)."""
    if not norm:
        return None
    has_strong_subj = any(
        any(_has_kw(norm, compact, kw) for kw in kws if (" " in kw or len(kw) >= 6))
        for _, kws in SUBJECT_PATTERNS
    )
    if (not has_strong_subj) and _match_story_keywords(norm, compact):
        return "Khác & Truyện"

    norm_clean = re.sub(
        r"\b(?:hoc sinh|thi sinh|sinh vien|hoa vang|bong hoa|van phong|thong tin|su dung|dia chi|dia diem|gia dinh)\b",
        " ",
        norm,
    )
    comp_clean = text_compact(norm_clean)
    has_sgk_cue = (_extract_grade(norm, compact) in ("10", "11", "12")) or any(
        _has_kw(norm, compact, c)
        for c in ("lop", "khoi", "sgk", "sbt", "sach giao khoa", "sach bai tap", "chuyen de", "ket noi", "chan troi", "canh dieu")
    )
    ambiguous_single = {"hoa", "van", "sinh", "su", "dia", "tin"}
    best_sc = 0
    best_names = []
    for name, kws in SUBJECT_PATTERNS:
        sc = 0
        for kw in kws:
            if " " in kw or len(kw) >= 5 or kw in ("toan", "gdcd", "gdqp", "hdtn"):
                if _has_kw(norm_clean, comp_clean, kw):
                    sc += 4
            elif kw in ambiguous_single:
                if has_sgk_cue and _has_kw(norm_clean, comp_clean, kw):
                    sc += 1
            elif _has_kw(norm_clean, comp_clean, kw):
                sc += 2
        if sc > best_sc:
            best_sc = sc
            best_names = [name]
        elif sc > 0 and sc == best_sc:
            best_names.append(name)
    if best_sc <= 0 or len(best_names) != 1:
        return None
    return best_names[0]


_EXTRA_OTHER_SUBJECTS = [
    ("Khoa Học Tự Nhiên", ("khoa hoc tu nhien", "khtn")),
    ("Tự Nhiên & Xã Hội", ("tu nhien va xa hoi", "tu nhien xa hoi")),
    ("Đạo Đức", ("dao duc",)),
    ("Khoa Học", ("khoa hoc",)),
    ("Âm Nhạc", ("am nhac",)),
    ("Mĩ Thuật", ("mi thuat", "my thuat")),
    ("GDTC", ("giao duc the chat", "the chat", "gdtc")),
]


def _detect_mode5_other_subject(norm: str, compact: str, active_subjects: set = None):
    """Nhận diện môn tiểu học/THCS hoặc liên môn ('Lịch sử và Địa lí') để Mode 5 định tuyến rõ ràng thay vì 'Mặc định'."""
    if not norm:
        return None
    act = set(active_subjects or ())
    if ("Lịch Sử" not in act) and ("Địa Lí" not in act):
        if _has_kw(norm, compact, "lich su") and _has_kw(norm, compact, "dia li"):
            return "Lịch Sử & Địa Lí"
    for label, kws in _EXTRA_OTHER_SUBJECTS:
        if any(_has_kw(norm, compact, kw) for kw in kws):
            return label
    return None


def analyze_mode3_prompt(custom_rules: dict = None) -> dict:
    """Phân tích quy tắc Mode 3 để biết có tiêu chí thị giác hoặc chỉ thị phân ngăn tự do cần Cloud AI trực tiếp hay không."""
    cr = custom_rules if isinstance(custom_rules, dict) else {}
    all_txt = normalize(" ".join(
        str(cr.get(k) or "")
        for k in ("bin1_name", "bin1_desc", "bin2_name", "bin2_desc", "bin3_name", "bin3_desc", "extra_prompt")
    ))
    ep = normalize(str(cr.get("extra_prompt") or ""))
    visual_kws = (
        "mau do", "mau xanh", "mau vang", "mau cam", "mau tim", "mau hong", "mau den",
        "mau trang", "mau nau", "mau xam", "mau sac", "bia do", "bia xanh", "bia vang",
        "bia cung", "bia mem", "hinh ve", "hinh anh", "minh hoa", "dong vat", "phong canh",
        "bia cu", "sach cu", "sach moi", "rach", "day", "mong", "logo",
    )
    is_visual = any(_has_kw(all_txt, text_compact(all_txt), vk) for vk in visual_kws)
    has_freeform_routing = (
        any(tok in ep for tok in ("ngan 1", "ngan 2", "ngan 3", "1r", "2r", "r1", "r2", "di thang", "gat 1", "gat 2"))
        or (len(ep) >= 120 and ((";" in ep) or ("." in ep) or ep.count("neu") >= 2))
    )
    return {
        "is_visual": is_visual,
        "has_freeform_routing": has_freeform_routing,
        "needs_semantic_ai": bool(is_visual or has_freeform_routing),
    }


def fast_rule(raw_text: str, mode_key: str = "mode1", custom_rules: dict = None, subject_rules: dict = None, class_rules: dict = None):
    """
    Luật nhanh cho 6 Chế Độ:
      - mode1: Khối Lớp nghiêm ngặt (10 -> 1R, 11 -> 2R, 12 -> PASS, lớp 1–9/truyện/khác -> REJECT)
      - mode2: Khối Môn (Tự nhiên -> 1R, Xã hội -> 2R, Khác/Truyện -> PASS)
      - mode3: Tùy Chỉnh (Theo tiêu chí người dùng)
      - mode4: Kiểm Kê (10 -> 1R, 11 -> 2R, 12 & Khác -> PASS)
      - mode5: Theo Môn học (Gộp lớp 10, 11, 12 của cùng một môn vào 1 ngăn; ngoài 3 môn -> REJECT)
      - mode6: Chia theo Từng Lớp (10/1, 10/2, 10/3... theo định mức số cuốn mỗi môn vào 3 ngăn; đủ định mức/sai lớp -> REJECT)
    """
    if not USE_FAST_RULE or not raw_text:
        return None
    fixed = fix_ocr_typos(raw_text)
    norm = normalize(fixed)
    compact = text_compact(fixed)

    if mode_key == "mode4":
        if "atlat" in norm or "atlat" in compact:
            return "PASS", "Atlat Địa lí (PASS)"

        has_subject = _has_subject_cue(norm, compact)
        found_grade = _extract_grade(norm, compact)

        if has_subject and found_grade:
            if found_grade == "10":
                return "1R", "Lớp 10"
            elif found_grade == "11":
                return "2R", "Lớp 11"
            elif found_grade == "12":
                return "PASS", "Lớp 12"

        m_exp = re.search(r"\b(?:lop|khoi)\s*(10|11|12)\b", norm)
        if m_exp:
            g = m_exp.group(1)
            if g == "10":
                return "1R", "Lớp 10"
            elif g == "11":
                return "2R", "Lớp 11"
            elif g == "12":
                return "PASS", "Lớp 12"
        return None

    elif mode_key == "mode1":
        if _is_non_book_document(norm, compact):
            return "REJECT", "Giấy tờ / Không phải sách → Đi lùi"
        # Kiểm tra loại sách/khối ngoài 10–12 TRƯỚC khi bắt cặp môn + lớp để không bị
        # các cuốn như "Atlat Địa lí 10" hay "Truyện tranh Vật lí 12" lọt vào 1R/2R/PASS.
        if (
            "atlat" in norm
            or "atlat" in compact
            or "atlas" in norm
            or _match_story_keywords(norm, compact)
            or any(
                _has_kw(norm, compact, kw)
                for kw in (
                    "tieu hoc", "mau giao", "mam non", "trung hoc co so", "thcs",
                    "giao trinh dai hoc", "cam nang", "nau an", "am thuc",
                )
            )
        ):
            return "REJECT", "Sách ngoài lớp 10–12 → Đi lùi"
        other_gr = _extract_other_grade(norm, compact)
        if other_gr:
            return "REJECT", f"Lớp {other_gr} (ngoài 10–12) → Đi lùi"
        has_subject = _has_subject_cue(norm, compact)
        found_grade = _extract_grade(norm, compact)

        if has_subject and found_grade:
            if found_grade == "10":
                return "1R", "Lớp 10"
            elif found_grade == "11":
                return "2R", "Lớp 11"
            elif found_grade == "12":
                return "PASS", "Lớp 12"

        m_exp = re.search(r"\b(?:lop|khoi)\s*(10|11|12)\b", norm)
        if m_exp:
            g = m_exp.group(1)
            if g == "10":
                return "1R", "Lớp 10"
            elif g == "11":
                return "2R", "Lớp 11"
            elif g == "12":
                return "PASS", "Lớp 12"
        return None

    elif mode_key == "mode2":
        if _is_non_book_document(norm, compact):
            return "REJECT", "Giấy tờ / Không phải sách → Đi lùi"
        # Kiểm tra truyện tranh / tiểu thuyết / sách kỹ năng phổ thông trước để không bị nhiễu bởi từ đơn
        if _match_story_keywords(norm, compact):
            return "PASS", "Khác & Truyện"

        # Khối Tự Nhiên (1R) vs Xã Hội (2R) — chấm điểm theo độ rõ ràng của từ khóa để không bị nhầm
        natural_kw = ["toan hoc", "toanhoc", "toan", "hinh hoc", "dai so", "giai tich",
                      "vat li", "vat ly", "vatli", "vatly", "physics",
                      "hoa hoc", "hoahoc", "hoa", "chemistry",
                      "sinh hoc", "sinhhoc", "sinh", "biology",
                      "tin hoc", "tinhoc", "lap trinh", "cong nghe", "congnghe",
                      "khoa hoc tu nhien", "khoa hoc", "khtn"]
        social_kw = ["ngu van", "nguvan", "van hoc", "van",
                     "lich su", "lichsu", "su",
                     "dia li", "dia ly", "diali", "dialy", "dia", "atlat", "atlas",
                     "kinh te", "phap luat", "gdktpl", "gdcd",
                     "giao duc quoc phong", "quoc phong", "an ninh", "gdqp",
                     "tieng anh", "tienganh", "english", "global success", "friends global", "bright", "ilearn", "smart world"]

        nat_score = sum((3 if " " in kw or len(kw) >= 5 else 1) for kw in natural_kw if _has_kw(norm, compact, kw))
        soc_score = sum((3 if " " in kw or len(kw) >= 5 else 1) for kw in social_kw if _has_kw(norm, compact, kw))

        if nat_score > 0 and nat_score > soc_score:
            return "1R", "Khối Tự Nhiên"
        if soc_score > 0 and soc_score > nat_score:
            return "2R", "Khối Xã Hội"
        if any(_has_kw(norm, compact, kw) for kw in ("hoat dong trai nghiem", "trai nghiem", "huong nghiep", "hdtn")):
            return "PASS", "Khác & Hoạt động trải nghiệm"
        return None

    elif mode_key == "mode3":
        # Mode 3: Phân loại Tùy Chỉnh theo ý người dùng
        # Trích xuất từ khóa tích cực (bỏ mệnh đề phủ định 'không phải/ngoại trừ/trừ'), hỗ trợ mọi ngăn 1R/2R/PASS
        if isinstance(custom_rules, dict) and custom_rules:
            b1_name = custom_rules.get("bin1_name") or "Ngăn 1"
            desc1 = custom_rules.get("bin1_desc") or ""
            b2_name = custom_rules.get("bin2_name") or "Ngăn 2"
            desc2 = custom_rules.get("bin2_desc") or ""
            b3_name = custom_rules.get("bin3_name") or "Ngăn 3"
            desc3 = custom_rules.get("bin3_desc") or ""
            bins = {"1R": (b1_name, desc1), "2R": (b2_name, desc2), "PASS": (b3_name, desc3)}
        else:
            cfg = MODES.get("mode3", {})
            bins = cfg.get("bins", {})
            b1_name, desc1 = bins.get("1R", ("", ""))
            b2_name, desc2 = bins.get("2R", ("", ""))
            b3_name, desc3 = bins.get("PASS", ("", ""))

        def _strip_neg_clauses(raw_s: str) -> tuple[str, list[str]]:
            ns = normalize(raw_s)
            neg_kws = []
            m_neg = re.search(r"\b(?:khong phai|khong thuoc|ngoai tru|loai tru|tru)\b(.*)$", ns)
            if m_neg:
                neg_tail = m_neg.group(1).strip()
                ns = ns[:m_neg.start()].strip()
                for np_part in re.split(r"[,;•\(\)\n/&+|–-]", neg_tail):
                    nc = re.sub(r"^(?:sach|an pham|cac|loai|nhom)\s+(?:cua\s+)?", "", np_part.strip()).strip()
                    if len(nc) >= 3:
                        neg_kws.append(nc)
                        if nc.startswith("nxb "):
                            neg_kws.append(nc[4:].strip())
            return ns, neg_kws

        def _extract_req_grades(pos_txt: str) -> set:
            s_norm = normalize(pos_txt)
            req = set()
            for m in re.finditer(r"(?:lop|khoi)\s*(\d{1,2})\s*(?:-|den|toi)\s*(\d{1,2})\b", s_norm):
                lo, hi = int(m.group(1)), int(m.group(2))
                if 1 <= lo <= hi <= 12:
                    req.update(str(g) for g in range(lo, hi + 1))
            for m in re.finditer(r"(?:duoi|<)\s*(?:lop\s*)?(\d{1,2})\b", s_norm):
                hi = int(m.group(1))
                if 2 <= hi <= 12:
                    req.update(str(g) for g in range(1, hi))
            for m in re.finditer(r"(?:tren|>)\s*(?:lop\s*)?(\d{1,2})\b", s_norm):
                lo = int(m.group(1))
                if 1 <= lo <= 11:
                    req.update(str(g) for g in range(lo + 1, 13))
            for m in re.finditer(r"tu\s*(?:lop\s*)?(\d{1,2})\s*tro\s*len\b", s_norm):
                lo = int(m.group(1))
                if 1 <= lo <= 12:
                    req.update(str(g) for g in range(lo, 13))
            for m in re.finditer(r"tu\s*(?:lop\s*)?(\d{1,2})\s*tro\s*xuong\b", s_norm):
                hi = int(m.group(1))
                if 1 <= hi <= 12:
                    req.update(str(g) for g in range(1, hi + 1))
            for m in re.finditer(r"\b(?:lop|khoi)\s*(?:so\s*)?((?:\d{1,2}\s*(?:,|va|&|/|\s+)?)+)", s_norm):
                for num_s in re.findall(r"\b(1[0-2]|[1-9])\b", m.group(1)):
                    req.add(num_s)
            # Số lớp trần (vd "Toán 10") chỉ tính khi không phải số lượng/đơn vị/ngày tháng
            for m in re.finditer(r"\b(10|11|12)\b", s_norm):
                before = s_norm[max(0, m.start() - 14):m.start()]
                after = s_norm[m.end():m.end() + 16]
                if re.search(r"^\s*(?:cuon|quyen|bo|trang|tuoi|nam|thang|ngay|gio|phut|cm|mm|k|vnd|dong|d)\b", after):
                    continue
                if re.search(r"(?:trang|nam|thang|ngay|gio|phut|tiet|bai|de|muc|so)\s*$", before):
                    continue
                req.add(m.group(1))
            return req

        def extract_kws(name, desc):
            pos_name, neg1 = _strip_neg_clauses(name)
            pos_desc, neg2 = _strip_neg_clauses(desc)
            pos_all = f"{pos_name}, {pos_desc}"
            req_grades = _extract_req_grades(pos_all)
            raw_parts = re.split(r"[,;•\(\)\n/&+|–-]", pos_all)
            stop_prefixes = (r"^(?:sach|an pham|tap|chuyen|cac|loai|nhom)\s+(?:cua\s+)?", r"^(?:cua|ve|cho)\s+")
            res = set()
            req_subjs = set()
            short_subj_tokens = {
                "ly": "vat li", "li": "vat li", "hoa": "hoa hoc", "sinh": "sinh hoc",
                "van": "ngu van", "su": "lich su", "dia": "dia li", "anh": "tieng anh", "tin": "tin hoc",
            }
            for p in raw_parts:
                cleaned = normalize(p).strip()
                for sp in stop_prefixes:
                    cleaned = re.sub(sp, "", cleaned).strip()
                stop_kws = ("sach", "cac", "loai", "hoac", "cua", "nhom", "tat", "ca", "nhung", "chuyen", "tap", "ngan", "khac", "nxb")
                if len(cleaned) >= 3 and cleaned not in stop_kws:
                    res.add(cleaned)
                    if cleaned.startswith("nxb "):
                        sub = cleaned[4:].strip()
                        if len(sub) >= 3 and sub not in stop_kws:
                            res.add(sub)
                    base_no_gr = re.sub(r"\b(?:lop|khoi)?\s*(?:1[0-2]|[1-9])\b", "", cleaned).strip()
                    base_no_gr = re.sub(r"\b(?:va|den|toi|tro len|tro xuong|tu)\b", " ", base_no_gr).strip()
                    if base_no_gr and len(base_no_gr) >= 3 and base_no_gr not in stop_kws:
                        res.add(base_no_gr)
                    for syn_k, syn_list in SEMANTIC_SYNONYMS.items():
                        if syn_k in cleaned:
                            res.add(syn_k)
                            res.update(syn_list)
                p_norm = normalize(p)
                p_comp = text_compact(p_norm)
                for s_name, s_kws in SUBJECT_PATTERNS:
                    if any(_has_kw(p_norm, p_comp, sk) for sk in s_kws if len(sk) >= 3):
                        req_subjs.add(s_name)
                        res.update(sk for sk in s_kws if len(sk) >= 3)
                for sht, full_sk in short_subj_tokens.items():
                    if re.search(rf"\b{sht}\b", p_norm):
                        res.add(full_sk)
                        for s_name, s_kws in SUBJECT_PATTERNS:
                            if full_sk in s_kws:
                                req_subjs.add(s_name)
                                res.update(sk for sk in s_kws if len(sk) >= 3)
            return list(res), (neg1 + neg2), req_grades, req_subjs

        kw1, neg1, rg1, rs1 = extract_kws(b1_name, desc1)
        kw2, neg2, rg2, rs2 = extract_kws(b2_name, desc2)
        kw3, neg3, rg3, rs3 = extract_kws(b3_name, desc3)
        book_grade = _extract_grade(norm, compact)
        any_book_grade = book_grade or _extract_other_grade(norm, compact)
        book_subj = _detect_subject_scored(norm, compact)

        def _score_kws(kws, negs, req_grades=None, req_subjs=None):
            if req_grades and any_book_grade not in req_grades:
                return 0
            if any(_has_kw(norm, compact, nk) for nk in negs if nk):
                return 0
            sc = sum((3 if " " in kw or len(kw) >= 6 else 1) for kw in kws if _has_kw(norm, compact, kw))
            if req_grades and any_book_grade in req_grades:
                if (not req_subjs) or (book_subj in req_subjs):
                    sc += 2
            return sc

        scores = [
            (_score_kws(kw1, neg1, rg1, rs1), 0, "1R", bins.get("1R", ("Ngăn 1", ""))[0]),
            (_score_kws(kw2, neg2, rg2, rs2), 1, "2R", bins.get("2R", ("Ngăn 2", ""))[0]),
            (_score_kws(kw3, neg3, rg3, rs3), 2, "PASS", bins.get("PASS", ("Ngăn 3", ""))[0]),
        ]
        best_sc, _, best_code, best_lbl = max(scores, key=lambda it: (it[0], -it[1]))
        if best_sc > 0:
            return best_code, best_lbl

        # Nếu bất kỳ ngăn nào (1R/2R/PASS) cấu hình theo NXB Giáo dục / GDVN / SGK (và không bị phủ định/luật giá)
        # mà OCR đọc được môn + lớp SGK (vd: 'toán 10') -> nhận diện ngay đúng ngăn đó
        if _has_subject_cue(norm, compact) and any_book_grade:
            for kws, negs, code, lbl, desc_raw, req_gs in (
                (kw1, neg1, "1R", b1_name or "Ngăn 1", desc1, rg1),
                (kw2, neg2, "2R", b2_name or "Ngăn 2", desc2, rg2),
                (kw3, neg3, "PASS", b3_name or "Ngăn 3", desc3, rg3),
            ):
                if req_gs and any_book_grade not in req_gs:
                    continue
                if any(_has_kw(norm, compact, nk) for nk in negs if nk):
                    continue
                if re.search(r"(<|>|\bduoi\b|\btren\b|\d+\s*k\b|\d+[.,]\d{3})", normalize(desc_raw)):
                    continue
                if any(k in kws for k in ("giao duc", "gdvn", "nha xuat ban giao duc", "sgk", "sach giao khoa")):
                    return code, lbl
        return None

    elif mode_key == "mode5":
        if _is_non_book_document(norm, compact):
            return "REJECT", "Giấy tờ / Không phải sách → Đi lùi"
        sr_src = (
            subject_rules
            if isinstance(subject_rules, dict)
            else (
                custom_rules
                if (isinstance(custom_rules, dict) and ("bin1_subject" in custom_rules or "bin2_subject" in custom_rules or "bin3_subject" in custom_rules))
                else MODES.get("mode5", {}).get("subject_rules")
            )
        )
        sr = normalize_subject_rules(sr_src)
        s1, s2, s3 = sr["bin1_subject"], sr["bin2_subject"], sr["bin3_subject"]
        subj = _detect_subject_scored(norm, compact)
        if subj is None:
            extra_subj = _detect_mode5_other_subject(norm, compact, {s1, s2, s3})
            if extra_subj is None:
                return None
            if s3 == SUBJECT_MODE_PASS_OTHER:
                return "PASS", f"Môn khác ({extra_subj})"
            return "REJECT", f"Ngoài 3 môn ({extra_subj}) → Đi lùi"
        if subj == s1:
            return "1R", f"Môn {s1} (Gộp 10–12)"
        if subj == s2:
            return "2R", f"Môn {s2} (Gộp 10–12)"
        if s3 == SUBJECT_MODE_PASS_OTHER:
            return "PASS", f"Môn khác ({subj})"
        if subj == s3:
            return "PASS", f"Môn {s3} (Gộp 10–12)"
        return "REJECT", f"Ngoài 3 môn ({subj}) → Đi lùi"

    elif mode_key == "mode6":
        if _is_non_book_document(norm, compact):
            return "REJECT", "Giấy tờ / Không phải sách → Đi lùi"
        cr_eff = class_rules if isinstance(class_rules, dict) else MODES.get("mode6", {}).get("class_rules")
        return evaluate_mode6_decision(subject="", grade="", raw_text=fixed, class_rules=cr_eff)

    return None


def evaluate_mode6_decision(subject: str = "", grade: str = "", raw_text: str = "", class_rules: dict = None):
    """Định tuyến Mode 6 tự động qua 3 ngăn = 3 lớp (1R→2R→PASS): tự chuyển lớp kế tiếp khi lớp trước đủ định mức."""
    cr = normalize_class_quota_rules(class_rules)
    bc_map = cr.get("bin_classes") or {}
    bin_order = (("1R", bc_map.get("1R")), ("2R", bc_map.get("2R")), ("PASS", bc_map.get("PASS")))
    cls_labels = ", ".join(c for _, c in bin_order if c)

    fixed_all = fix_ocr_typos(f"{raw_text or ''} {subject or ''} {grade or ''}".strip())
    norm_all = normalize(fixed_all)
    comp_all = text_compact(fixed_all)

    det_subj = ""
    if subject:
        fx_s = fix_ocr_typos(str(subject))
        det_subj = _detect_subject_scored(normalize(fx_s), text_compact(fx_s)) or ""
    if not det_subj and raw_text:
        fx_t = fix_ocr_typos(str(raw_text))
        det_subj = _detect_subject_scored(normalize(fx_t), text_compact(fx_t)) or ""
    if not det_subj and fixed_all:
        det_subj = _detect_subject_scored(norm_all, comp_all) or ""

    det_grade = ""
    if grade:
        m_g = re.search(r"\b(1[0-2]|[1-9])\b", str(grade).strip())
        if m_g:
            det_grade = m_g.group(1)
    if not det_grade and raw_text:
        fx_t = fix_ocr_typos(str(raw_text))
        nm_t = normalize(fx_t)
        cp_t = text_compact(fx_t)
        det_grade = _extract_grade(nm_t, cp_t) or (_extract_other_grade(nm_t, cp_t) if "_extract_other_grade" in globals() else "") or ""

    if not det_subj and _match_story_keywords(norm_all, comp_all):
        return "REJECT", f"Truyện / Ngoài danh mục 3 lớp ({cls_labels}) → Đi lùi"

    if not det_subj:
        if cr.get("strict_grade", True) and det_grade:
            ok_any_gr = False
            for _, cname in bin_order:
                cc = (cr["classes"] or {}).get(cname, {})
                tgr = str(cc.get("grade") or parse_class_grade(cname) or "").strip()
                if not tgr or tgr == det_grade:
                    ok_any_gr = True
                    break
            if not ok_any_gr:
                return "REJECT", f"Sai khối lớp (Lớp {det_grade} ∉ {cls_labels}) → Đi lùi"
        return None

    matched_grade_count = 0
    matched_subj_full = False
    for bcode, cname in bin_order:
        if not cname or cname not in cr["classes"]:
            continue
        cc = cr["classes"][cname]
        tgr = str(cc.get("grade") or parse_class_grade(cname) or "").strip()
        if cr.get("strict_grade", True) and tgr:
            # Chế độ nghiêm ngặt: thiếu khối của sách cũng không được tự điền chỉ tiêu cho lớp đầu tiên
            if not det_grade or det_grade != tgr:
                continue
        matched_grade_count += 1
        dm = cr["done"].get(cname, {})
        for sk, tk in (("bin1_subject", "bin1_target"), ("bin2_subject", "bin2_target"), ("bin3_subject", "bin3_target")):
            if cc[sk] == det_subj:
                b_target = int(cc[tk] or 0)
                cur_done = int(dm.get(det_subj, 0) or 0)
                if b_target > 0 and cur_done < b_target:
                    return bcode, f"Lớp {cname} • {det_subj} ({cur_done + 1}/{b_target})"
                matched_subj_full = True

    if matched_grade_count == 0 and det_grade:
        return "REJECT", f"Sai khối lớp (Lớp {det_grade} ∉ {cls_labels}) → Đi lùi"
    if matched_subj_full:
        return "REJECT", f"Cả 3 lớp ({cls_labels}) đã đủ định mức {det_subj} → Đi lùi"
    return "REJECT", f"Ngoài định mức 3 lớp ({det_subj}) → Đi lùi"


# (apply_class_rules_to_modes invoked after mode_rules re-export below)


def fast_rule_2servo(raw_text: str, mode_key: str = "mode1", custom_rules: dict = None, subject_rules: dict = None, class_rules: dict = None):
    return fast_rule(raw_text, mode_key, custom_rules=custom_rules, subject_rules=subject_rules, class_rules=class_rules)



# ============================ XỬ LÝ ẢNH & ĐỘ NÉT ============================
_KERNEL_ROI_OPEN = cv2.getStructuringElement(cv2.MORPH_RECT, (7, 7))
_KERNEL_ROI_FAST = cv2.getStructuringElement(cv2.MORPH_RECT, (15, 15))

from booksort.ocr.roi_deskew import (  # noqa: E402,F401
    _CLAHE_ENHANCE,
    _KERNEL_ROI_FAST,
    _KERNEL_ROI_FULL,
    _KERNEL_ROI_OPEN,
    _find_book_edge_rect,
    _find_book_roi_core,
    center_roi,
    check_entry_completeness,
    enhance_for_ocr,
    estimate_skew_angle,
    estimate_text_orientation,
    extract_non_green_book_crop,
    find_book_roi,
    find_book_roi_bg_sub,
    find_book_roi_fast,
    get_scan_zone_rect,
    locate_book,
    rotate_bound_bgr,
)

def canonicalize_ocr_title(raw_text: str, subject: str = "", grade: str = "") -> str:
    """
    Chuẩn hóa & sửa lỗi dính chữ / chính tả từ Local OCR (vd: 'tiếng anh suces sachhocsinh 10'
    -> 'Tiếng Anh 10 - Global Success (Sách học sinh)').
    """
    raw = " ".join(str(raw_text or "").split()).strip()
    if not raw:
        return ""
    norm = raw.lower()
    # Tách chữ dính nhau & sửa lỗi chính tả phổ biến từ EasyOCR/RapidOCR
    rep_pairs = (
        (r"\bsachhocsinh\b", "sách học sinh"),
        (r"\bsachgiaokhoa\b", "sách giáo khoa"),
        (r"\bsachbaitap\b", "sách bài tập"),
        (r"\bketnoitrithuc\b", "kết nối tri thức"),
        (r"\bchantroisangtao\b", "chân trời sáng tạo"),
        (r"\bcanhdieu\b", "cánh diều"),
        (r"\bglobalsuccess\b", "global success"),
        (r"\btienganh\b", "tiếng anh"),
        (r"\bnguvan\b", "ngữ văn"),
        (r"\bvatl[iy]\b", "vật lí"),
        (r"\bhoahoc\b", "hóa học"),
        (r"\bsinhhoc\b", "sinh học"),
        (r"\blichsu\b", "lịch sử"),
        (r"\bdial[iy]\b", "địa lí"),
        (r"\btinhoc\b", "tin học"),
        (r"\bcongnghe\b", "công nghệ"),
        (r"\bsuc{1,2}es{1,2}\b", "Success"),
        (r"\bgloba[il1]?\b", "Global"),
        (r"\btap\s*mot\b", "Tập 1"),
        (r"\btap\s*hai\b", "Tập 2"),
    )
    cleaned = norm
    for pat, rep in rep_pairs:
        cleaned = re.sub(pat, rep, cleaned, flags=re.I)
    cleaned = " ".join(cleaned.split()).strip()
    n_ascii = strip_accents(cleaned).lower()

    m_gr = re.search(r"\b(10|11|12)\b", n_ascii)
    eff_grade = str(grade or (m_gr.group(1) if m_gr else "")).strip()
    subj_map = (
        (("tieng anh", "global success"), "Tiếng Anh"),
        (("ngu van",), "Ngữ văn"),
        (("toan",), "Toán"),
        (("dai so", "giai tich"), "Đại số & Giải tích"),
        (("hinh hoc",), "Hình học"),
        (("vat li", "vat ly"), "Vật lí"),
        (("hoa hoc",), "Hóa học"),
        (("sinh hoc",), "Sinh học"),
        (("lich su",), "Lịch sử"),
        (("dia li", "dia ly"), "Địa lí"),
        (("tin hoc",), "Tin học"),
        (("cong nghe",), "Công nghệ"),
        (("kinh te", "phap luat", "gdkt"), "Giáo dục Kinh tế và Pháp luật"),
        (("quoc phong", "an ninh", "gdqp"), "Giáo dục Quốc phòng và An ninh"),
        (("trai nghiem", "huong nghiep", "hdtn"), "Hoạt động trải nghiệm, hướng nghiệp"),
        (("the chat", "gdtc"), "Giáo dục thể chất"),
    )
    eff_subj = ""
    for kws, canon_s in subj_map:
        if any(k in n_ascii for k in kws):
            eff_subj = canon_s
            break
    if not eff_subj and subject:
        eff_subj = str(subject).strip()

    if eff_subj and eff_grade in ("10", "11", "12"):
        parts = [f"{eff_subj} {eff_grade}"]
        if "chuyen de" in n_ascii:
            parts = [f"Chuyên đề học tập {eff_subj} {eff_grade}"]
        if re.search(r"\btap\s*1\b", n_ascii):
            parts.append("Tập 1")
        elif re.search(r"\btap\s*2\b", n_ascii):
            parts.append("Tập 2")
        if eff_subj == "Tiếng Anh" and ("global" in n_ascii or "success" in n_ascii or "hoc sinh" in n_ascii or "bai tap" in n_ascii):
            parts.append("- Global Success")
            if "bai tap" in n_ascii or "sbt" in n_ascii:
                parts.append("(Sách bài tập)")
            elif "hoc sinh" in n_ascii:
                parts.append("(Sách học sinh)")
        elif "ket noi" in n_ascii:
            parts.append("(Kết nối tri thức)")
        elif "chan troi" in n_ascii:
            parts.append("(Chân trời sáng tạo)")
        elif "canh dieu" in n_ascii:
            parts.append("(Cánh diều)")
        return " ".join(parts)

    # Giữ viết hoa chữ cái đầu từng từ hợp lý nếu không phải SGK chuẩn
    words = cleaned.split()
    if not words:
        return raw
    return " ".join(w if (w.isupper() and len(w) <= 5) else (w[0].upper() + w[1:]) for w in words)


def assess_non_book_offline(zone_bgr, roi_box=None) -> dict:
    """
    Phân biệt bảo thủ khi EasyOCR không đọc được chữ và Gemini không khả dụng:
    - REJECT: bàn tay hoặc vật thể trơn/không phải sách rõ rệt
    - EMPTY: băng tải xanh lá trống (không có vật thể)
    - BOOK_LIKE / UNKNOWN: nghi là sách thật bị mờ hoặc ảnh tổng hợp -> giữ an toàn PASS
    """
    empty_res = {"status": "UNKNOWN", "reason": "", "high_conf": False, "skin_ratio": 0.0, "edge_density": 0.0, "fg_ratio": 0.0}
    if zone_bgr is None or getattr(zone_bgr, "size", 0) == 0:
        return empty_res
    try:
        h, w = zone_bgr.shape[:2]
        if w > 640:
            sc = 640.0 / float(w)
            proc = cv2.resize(zone_bgr, (640, max(1, int(round(h * sc)))), interpolation=cv2.INTER_AREA)
        else:
            proc = zone_bgr
        ph, pw = proc.shape[:2]
        iy0, iy1 = int(ph * 0.18), max(int(ph * 0.18) + 1, int(ph * 0.88))
        ix0, ix1 = int(pw * 0.12), max(int(pw * 0.12) + 1, int(pw * 0.74))
        inner = proc[iy0:iy1, ix0:ix1]
        if inner.size == 0 or float(np.std(inner)) < 2.0:
            return empty_res

        area = float(inner.shape[0] * inner.shape[1])
        ycrcb = cv2.cvtColor(inner, cv2.COLOR_BGR2YCrCb)
        skin_ratio = float(np.count_nonzero(cv2.inRange(ycrcb, (60, 133, 77), (255, 173, 127)))) / area

        gray = cv2.cvtColor(inner, cv2.COLOR_BGR2GRAY)
        ed_ratio = float(np.count_nonzero(cv2.Canny(cv2.GaussianBlur(gray, (5, 5), 0), 50, 150))) / area

        hsv = cv2.cvtColor(inner, cv2.COLOR_BGR2HSV)
        belt_or_glare = cv2.bitwise_or(
            cv2.inRange(hsv, (42, 45, 25), (95, 255, 210)),
            cv2.inRange(hsv, (0, 0, 215), (180, 45, 255)),
        )
        fg = cv2.morphologyEx(cv2.bitwise_not(belt_or_glare), cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (9, 9)))
        fg_ratio = float(np.count_nonzero(fg)) / area

        base = {
            "skin_ratio": round(skin_ratio, 4),
            "edge_density": round(ed_ratio, 4),
            "fg_ratio": round(fg_ratio, 4),
        }
        if skin_ratio >= 0.35 and ed_ratio < 0.016:
            return {**base, "status": "REJECT", "high_conf": True, "reason": "Bàn tay / Vật lạ (Offline CV)"}
        if skin_ratio >= 0.30 and ed_ratio < 0.020:
            return {**base, "status": "REJECT", "high_conf": False, "reason": "Bàn tay / Vật lạ (Offline CV)"}
        if roi_box is None and fg_ratio >= 0.06 and ed_ratio < 0.010:
            return {**base, "status": "REJECT", "high_conf": True, "reason": "Vật trơn không phải sách (Offline CV)"}
        if roi_box is None and fg_ratio >= 0.05 and ed_ratio < 0.022:
            return {**base, "status": "REJECT", "high_conf": False, "reason": "Vật không phải sách (Offline CV)"}
        if roi_box is not None and fg_ratio >= 0.12 and ed_ratio < 0.012:
            return {**base, "status": "REJECT", "high_conf": False, "reason": "Vật trơn không phải sách (Offline CV)"}
        if roi_box is None and fg_ratio < 0.04 and skin_ratio < 0.10:
            return {**base, "status": "EMPTY", "high_conf": True, "reason": "Băng tải trống (Offline CV)"}
        return {**base, "status": "BOOK_LIKE", "high_conf": False, "reason": ""}
    except (cv2.error, ValueError, TypeError, AttributeError):
        return empty_res


def count_alpha_chars(text: str) -> int:
    return len(re.findall(r"[a-zA-ZÀ-ỹ]", text or ""))


def is_meaningful_ocr_text(text: str, mode_key: str = "mode1", min_alpha: int = 3, custom_rules: dict = None) -> bool:
    """Chặn nhiễu ký tự đơn ('4', '5', '@', '8 !') tự tin ảo; vẫn giữ ngoại lệ khớp luật (vd 'Lí 10')."""
    if not text or not text.strip():
        return False
    if count_alpha_chars(text) >= min_alpha:
        return True
    return fast_rule_2servo(text, mode_key, custom_rules=custom_rules) is not None

def _sort_ocr_reading_order(res_list, min_conf: float = OCR_MIN_WORD_CONF):
    """Sắp xếp kết quả EasyOCR theo thứ tự đọc tự nhiên (từ trên xuống dưới theo dòng, trái sang phải trong mỗi dòng)."""
    items = []
    for idx, entry in enumerate(res_list or []):
        try:
            box, txt, conf = entry
        except (ValueError, TypeError, IndexError):
            continue
        c = float(conf)
        t = str(txt or "").strip()
        if not t:
            continue
        # Lọc nhiễu confidence quá thấp: giữ từ >=2 chữ cái hoặc số lớp ở ngưỡng >= 0.14
        # (trừ trường hợp từ khớp tên môn/từ khóa SGK Việt Nam cho phép tới 0.08);
        # box rất nhỏ/mờ yêu cầu conf cao hơn (>= 0.25)
        try:
            xs = [float(pt[0]) for pt in box]
            ys = [float(pt[1]) for pt in box]
            x_min, x_max = min(xs), max(xs)
            y_min, y_max = min(ys), max(ys)
            h_box = max(1.0, y_max - y_min)
            y_mid = (y_min + y_max) * 0.5
        except (ValueError, TypeError):
            x_min, x_max, y_mid, h_box = float(idx), float(idx) + 10.0, float(idx) * 100.0, 10.0

        is_grade_tok = bool(re.fullmatch(r"(?:10|11|12|[1-9])", t))
        if min_conf == OCR_MIN_WORD_CONF:
            if is_grade_tok:
                eff_min = 0.08
            elif count_alpha_chars(t) >= 2:
                eff_min = 0.25 if h_box < 16.0 else 0.12
            else:
                eff_min = min_conf
        else:
            eff_min = min_conf
        if c < eff_min:
            continue
        items.append({"box": box, "text": t, "conf": c, "x_min": x_min, "x_max": x_max, "y_mid": y_mid, "h": h_box, "idx": idx})

    if len(items) <= 1:
        return items

    # Lọc chữ nền/poster ở rìa xa cụm tiêu đề chính (khi có ít nhất 3 cụm chữ)
    if len(items) >= 3:
        max_h = max(it["h"] for it in items)
        anchors = [it for it in items if it["h"] >= max_h * 0.55 and (it["conf"] >= 0.40 or count_alpha_chars(it["text"]) >= 4)]
        if anchors and max_h >= 24.0:
            ax0 = min(it["x_min"] for it in anchors)
            ax1 = max(it["x_max"] for it in anchors)
            margin = max(35.0, (ax1 - ax0) * 0.14)
            filtered = []
            for it in items:
                is_far_outside = (it["x_max"] < (ax0 - margin)) or (it["x_min"] > (ax1 + margin))
                if is_far_outside and (it["h"] < max_h * 0.45 or it["conf"] < 0.65):
                    continue
                filtered.append(it)
            if filtered:
                items = filtered

    items.sort(key=lambda it: (it["y_mid"], it["x_min"]))
    lines = []
    for it in items:
        placed = False
        for line in lines:
            tol = max(line["avg_h"], it["h"]) * 0.65
            if abs(it["y_mid"] - line["avg_y"]) <= tol:
                line["items"].append(it)
                n = len(line["items"])
                line["avg_y"] = sum(x["y_mid"] for x in line["items"]) / n
                line["avg_h"] = sum(x["h"] for x in line["items"]) / n
                placed = True
                break
        if not placed:
            lines.append({"avg_y": it["y_mid"], "avg_h": it["h"], "items": [it]})

    lines.sort(key=lambda ln: ln["avg_y"])
    ordered = []
    for ln in lines:
        ln["items"].sort(key=lambda it: (it["x_min"], it["idx"]))
        ordered.extend(ln["items"])
    return ordered


def _extract_ocr_layout(res_list, img_h: int, ordered=None) -> dict:
    """Phân tách cấu trúc không gian bìa sách từ tọa độ bounding box EasyOCR (header / title / footer)."""
    empty = {"header": "", "title": "", "footer": ""}
    if not res_list or img_h <= 0:
        return empty
    if ordered is None:
        ordered = _sort_ocr_reading_order(res_list, min_conf=OCR_MIN_WORD_CONF)
    if not ordered:
        return empty
    items = [(it["y_mid"] / float(img_h), it["h"], it["text"]) for it in ordered]
    max_h = max(it[1] for it in items)
    headers = [it[2] for it in items if it[0] <= 0.25 and it[1] < max_h * 0.85]
    titles = [it[2] for it in items if it[1] >= max_h * 0.65]
    footers = [it[2] for it in items if it[0] >= 0.75 and it[1] < max_h * 0.85]
    return {
        "header": fix_ocr_typos(" ".join(headers)),
        "title": fix_ocr_typos(" ".join(titles)),
        "footer": fix_ocr_typos(" ".join(footers)),
    }


_VN_VOWEL_RE = re.compile(r"[aeiouyàáảãạăằắẳẵặâầấẩẫậèéẻẽẹêềếểễệìíỉĩịòóỏõọôồốổỗộơờớởỡợùúủũụưừứửữựỳýỷỹỵ]", re.I)
_BAD_CONS_RE = re.compile(r"[bcdfghjklmnpqrstvwxzđ]{4,}", re.I)
_CANON_SUBJ_MAP = (
    (("toan", "dai so", "hinh hoc"), "Toán"),
    (("ngu van",), "Ngữ Văn"),
    (("tieng anh", "global success", "friends global", "bright"), "Tiếng Anh"),
    (("vat li", "vat ly"), "Vật Lí"),
    (("hoa hoc",), "Hóa Học"),
    (("sinh hoc",), "Sinh Học"),
    (("lich su",), "Lịch Sử"),
    (("dia li", "dia ly"), "Địa Lí"),
    (("kinh te", "phap luat", "gdkt"), "GDKT & PL"),
    (("tin hoc",), "Tin Học"),
    (("cong nghe",), "Công Nghệ"),
    (("quoc phong", "an ninh", "gdqp"), "GDQP & AN"),
    (("trai nghiem", "huong nghiep", "hdtn"), "HĐTN & HN"),
    (("the chat", "gdtc"), "GD Thể Chất"),
)


def clean_local_display_title(raw_text: str, layout_title: str = "", conf: float = 1.0, via: str = "") -> str:
    """Làm sạch tiêu đề hiển thị từ OCR cục bộ, loại bỏ từ rác/nhiễu nền và chuẩn hóa tên SGK Việt Nam."""
    raw = str(raw_text or "").strip()
    if not raw:
        return ""
    fixed = fix_ocr_typos(raw)
    norm = normalize(fixed)
    comp = text_compact(fixed)

    # Lọc các token vô nghĩa (không có nguyên âm trừ số/viết tắt chuẩn, hoặc cụm >=4 phụ âm liền nhau)
    clean_toks = []
    for tok in fixed.split():
        tl = tok.lower()
        if re.fullmatch(r"\d+(?:[.,/]\d+)?", tl):
            clean_toks.append(tok)
            continue
        if tl in ("sgk", "sbt", "gdqp", "hdtn", "gdkt", "pl", "an", "nxbgd", "nxb"):
            clean_toks.append(tok)
            continue
        if len(tl) == 1 and tl not in ("&", "-"):
            continue
        if not _VN_VOWEL_RE.search(tl) or _BAD_CONS_RE.search(tl):
            continue
        clean_toks.append(tok)
    cleaned_s = " ".join(clean_toks).strip()

    # Nếu nhận diện được môn học + lớp SGK rõ ràng nhưng text gốc bị dính chữ nền/lỗi dấu -> chuẩn hóa gọn đẹp
    gr = _extract_grade(norm, comp)
    subj_canon = ""
    for kws, label in _CANON_SUBJ_MAP:
        if any((kw in norm or kw.replace(" ", "") in comp) for kw in kws):
            subj_canon = label
            break

    is_noisy = (
        float(conf or 0.0) < 0.55
        or len(clean_toks) < max(1, len(fixed.split()) - 1)
        or any(bad in norm for bad in ("sac hu", "ihang", "thang mu", "iguamih", "quog", "onemq", "chads"))
    )
    if subj_canon and gr in ("10", "11", "12") and (is_noisy or str(via or "") == "Fast-Rule"):
        prefix = "Chuyên đề " if ("chuyen de" in norm or "chuyende" in comp) else ("SBT " if ("sach bai tap" in norm or "sbt" in norm) else "")
        cand = f"{prefix}{subj_canon} {gr}".strip()
        if is_noisy or len(cleaned_s) > 46:
            return cand

    if layout_title and count_alpha_chars(layout_title) >= 4 and len(cleaned_s) < 4:
        return str(layout_title).strip()
    return cleaned_s or fixed


DEFAULT_LOCAL_LLM_MODEL = "qwen2.5:0.5b"
DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
_LOCAL_LLM_COOLDOWN_UNTIL = 0.0
_LOCAL_LLM_LOCK = threading.Lock()


def prewarm_local_llm(model: str = DEFAULT_LOCAL_LLM_MODEL, ollama_url: str = DEFAULT_OLLAMA_URL, post_fn=None) -> bool:
    """Giữ ấm mô hình ngữ nghĩa cục bộ nhẹ (qwen2.5:0.5b) trong Ollama để sẵn sàng phân loại dưới 0.45s."""
    global _LOCAL_LLM_COOLDOWN_UNTIL
    if post_fn is None and os.environ.get("BOOKSORT_DISABLE_LOCAL_LLM") == "1":
        return False
    url = f"{str(ollama_url or DEFAULT_OLLAMA_URL).rstrip('/')}/api/generate"
    req_post = post_fn or requests.post
    try:
        resp = req_post(
            url,
            json={
                "model": str(model or DEFAULT_LOCAL_LLM_MODEL),
                "prompt": "ok",
                "stream": False,
                "keep_alive": -1,
                "options": {"num_predict": 1, "temperature": 0.0},
            },
            timeout=(0.25, 3.5),
        )
        ok = int(getattr(resp, "status_code", 0) or 0) == 200
        if not ok and post_fn is None:
            with _LOCAL_LLM_LOCK:
                _LOCAL_LLM_COOLDOWN_UNTIL = time.monotonic() + 45.0
        elif ok:
            with _LOCAL_LLM_LOCK:
                _LOCAL_LLM_COOLDOWN_UNTIL = 0.0
        return ok
    except (requests.RequestException, OSError, ValueError, TypeError, RuntimeError, AttributeError):
        if post_fn is None:
            with _LOCAL_LLM_LOCK:
                _LOCAL_LLM_COOLDOWN_UNTIL = time.monotonic() + 45.0
        return False


def classify_with_local_llm(
    ocr_text: str,
    mode_key: str = "mode3",
    custom_rules: dict = None,
    model: str = DEFAULT_LOCAL_LLM_MODEL,
    timeout: float = 0.45,
    ollama_url: str = DEFAULT_OLLAMA_URL,
    post_fn=None,
):
    """Phân loại zero-shot ngoại tuyến cho tiêu đề sách lạ ở Mode 2/Mode 3 bằng mô hình cục bộ siêu nhẹ qwen2.5:0.5b."""
    global _LOCAL_LLM_COOLDOWN_UNTIL
    txt = str(ocr_text or "").strip()
    if not txt or count_alpha_chars(txt) < 4 or mode_key not in ("mode2", "mode3", "mode5", "mode6"):
        return None
    if post_fn is None:
        if os.environ.get("BOOKSORT_DISABLE_LOCAL_LLM") == "1":
            return None
        with _LOCAL_LLM_LOCK:
            if time.monotonic() < _LOCAL_LLM_COOLDOWN_UNTIL:
                return None

    valid_bins = {"1R", "2R", "PASS"}
    if mode_key == "mode2":
        rules_txt = (
            "- 1R: Tự nhiên (Toán, Vật lí, Hóa học, Sinh học, Tin học, Công nghệ)\n"
            "- 2R: Xã hội (Ngữ văn, Lịch sử, Địa lí, KTPL, Tiếng Anh, GDQP)\n"
            "- PASS: Truyện, tiểu thuyết, kỹ năng sống và sách khác"
        )
        extra_note = ""
    elif mode_key == "mode6":
        cr_src = (
            custom_rules
            if (isinstance(custom_rules, dict) and ("classes" in custom_rules or "active_class" in custom_rules))
            else MODES.get("mode6", {}).get("class_rules")
        )
        cr = normalize_class_quota_rules(cr_src)
        bin_classes = cr.get("bin_classes") or {}
        valid_bins.add("REJECT")
        lines_m6 = []
        for bc in ("1R", "2R", "PASS"):
            cname = str(bin_classes.get(bc) or cr["active_class"]).strip()
            cc = cr["classes"].get(cname) or cr["classes"][cr["active_class"]]
            gr_s = cc.get("grade") or parse_class_grade(cname) or ""
            gr_hint = f" (BẮT BUỘC đúng Lớp {gr_s})" if (cr.get("strict_grade", True) and gr_s) else ""
            dm = cr["done"].get(cname, {})
            subj_parts = []
            for sk, tk in (("bin1_subject", "bin1_target"), ("bin2_subject", "bin2_target"), ("bin3_subject", "bin3_target")):
                sn = cc.get(sk) or ""
                tn = int(cc.get(tk) or 0)
                dn = int(dm.get(sn, 0) or 0)
                if sn and tn > 0 and dn < tn:
                    subj_parts.append(f"{sn} (cần {tn - dn})")
            if subj_parts:
                lines_m6.append(f"- {bc}: Lớp {cname}{gr_hint} — {', '.join(subj_parts)}")
            else:
                lines_m6.append(f"- REJECT: Lớp {cname} đã đủ/tắt định mức -> băng tải đi lùi")
        lines_m6.append("- REJECT: Sách sai khối lớp, môn khác ngoài định mức, hoặc truyện/tài liệu khác (băng tải đi lùi)")
        rules_txt = "\n".join(lines_m6)
        extra_note = ""
    elif mode_key == "mode5":
        sr_src = (
            custom_rules
            if (isinstance(custom_rules, dict) and ("bin1_subject" in custom_rules or "bin2_subject" in custom_rules or "bin3_subject" in custom_rules))
            else MODES.get("mode5", {}).get("subject_rules")
        )
        sr = normalize_subject_rules(sr_src)
        s1, s2, s3 = sr["bin1_subject"], sr["bin2_subject"], sr["bin3_subject"]
        if s3 == SUBJECT_MODE_PASS_OTHER:
            rules_txt = (
                f"- 1R: Môn {s1} (gộp tất cả Lớp 10, 11, 12, sách bài tập, chuyên đề {s1})\n"
                f"- 2R: Môn {s2} (gộp tất cả Lớp 10, 11, 12, sách bài tập, chuyên đề {s2})\n"
                f"- PASS: Các môn học khác, truyện và tài liệu không phải {s1} hay {s2}"
            )
        else:
            valid_bins.add("REJECT")
            rules_txt = (
                f"- 1R: Môn {s1} (gộp tất cả Lớp 10, 11, 12, sách bài tập, chuyên đề {s1})\n"
                f"- 2R: Môn {s2} (gộp tất cả Lớp 10, 11, 12, sách bài tập, chuyên đề {s2})\n"
                f"- PASS: Môn {s3} (gộp tất cả Lớp 10, 11, 12, sách bài tập, chuyên đề {s3})\n"
                f"- REJECT: Mọi môn khác ngoài {s1}, {s2}, {s3} và truyện/tài liệu khác (băng tải đi lùi)"
            )
        extra_note = ""
    else:
        cr = custom_rules if isinstance(custom_rules, dict) else {}
        bins_m3 = MODES.get("mode3", {}).get("bins", {})
        b1n = str(cr.get("bin1_name") or bins_m3.get("1R", ("Ngăn 1", ""))[0]).strip()
        b1d = str(cr.get("bin1_desc") or bins_m3.get("1R", ("", ""))[1]).strip()
        b2n = str(cr.get("bin2_name") or bins_m3.get("2R", ("Ngăn 2", ""))[0]).strip()
        b2d = str(cr.get("bin2_desc") or bins_m3.get("2R", ("", ""))[1]).strip()
        b3n = str(cr.get("bin3_name") or bins_m3.get("PASS", ("Ngăn 3", ""))[0]).strip()
        b3d = str(cr.get("bin3_desc") or bins_m3.get("PASS", ("", ""))[1]).strip()
        extra_p = str(cr.get("extra_prompt") or MODES.get("mode3", {}).get("extra_prompt", "") or "").strip()
        ep_norm = normalize(extra_p)
        allow_reject = any(k in ep_norm for k in (
            "di lui", "chay lui", "lui lai", "lui ve", "cho lui",
            "chay nguoc", "dao nguoc", "nguoc ve", "day nguoc", "quay nguoc", "tra ve", "loai bo", "day ra", "reject",
        ))
        allow_stop = any(k in ep_norm for k in ("dung bang tai", "cho dung", "dung lai", "stop", "conv_off"))
        rules_lines = [
            f"- 1R ({b1n}): {b1d or b1n}",
            f"- 2R ({b2n}): {b2d or b2n}",
            f"- PASS ({b3n}): {b3d or b3n}",
        ]
        if allow_reject:
            valid_bins.add("REJECT")
            rules_lines.append("- REJECT: Loại bỏ / chạy lùi / chạy ngược theo yêu cầu ghi chú")
        if allow_stop:
            valid_bins.add("STOP")
            rules_lines.append("- STOP: Dừng băng tải theo yêu cầu ghi chú")
        rules_txt = "\n".join(rules_lines)
        extra_note = f"\nGhi chú thêm: {extra_p}" if extra_p else ""

    bins_choice = "|".join(sorted(valid_bins))
    prompt = (
        "Phân loại 1 cuốn sách vào đúng 1 mã ngăn.\n"
        f"Quy tắc:\n{rules_txt}{extra_note}\n"
        f"Tên sách: {txt[:120]}\n"
        f'Chỉ trả về JSON hợp lệ: {{"bin":"{bins_choice}","reason":"ngan gon"}}'
    )
    url = f"{str(ollama_url or DEFAULT_OLLAMA_URL).rstrip('/')}/api/generate"
    req_post = post_fn or requests.post
    try:
        resp = req_post(
            url,
            json={
                "model": str(model or DEFAULT_LOCAL_LLM_MODEL),
                "prompt": prompt,
                "stream": False,
                "keep_alive": -1,
                "format": "json",
                "options": {"temperature": 0.0, "num_predict": 48, "num_ctx": 1024},
            },
            timeout=(0.12, max(0.20, float(timeout or 0.45))),
        )
        if int(getattr(resp, "status_code", 0) or 0) != 200:
            if post_fn is None:
                with _LOCAL_LLM_LOCK:
                    _LOCAL_LLM_COOLDOWN_UNTIL = time.monotonic() + 45.0
            return None
        payload = resp.json() if hasattr(resp, "json") else {}
        raw_out = str((payload or {}).get("response") or "").strip()
        if not raw_out:
            return None
        try:
            obj = json.loads(raw_out)
        except (json.JSONDecodeError, ValueError, TypeError, AttributeError):
            m_js = re.search(r"\{.*?\}", raw_out, flags=re.S)
            if not m_js:
                return None
            obj = json.loads(m_js.group(0))
        if not isinstance(obj, dict):
            return None
        bcode = str(obj.get("bin") or "").strip().upper()
        if bcode not in valid_bins:
            return None
        reason = str(obj.get("reason") or "Phân loại ngữ nghĩa cục bộ").strip()[:80]
        return bcode, reason
    except (requests.RequestException, OSError, ValueError, TypeError, RuntimeError, AttributeError, json.JSONDecodeError):
        if post_fn is None:
            with _LOCAL_LLM_LOCK:
                _LOCAL_LLM_COOLDOWN_UNTIL = time.monotonic() + 45.0
        return None


def _probe_grade_badge(reader, img_bgr, res_list, deadline: float, fast_only: bool = False):
    """Quét bổ trợ vùng huy hiệu số lớp (10/11/12) bằng CRNN trực tiếp (recognize) trên HSV/Green-inv và hộp chữ lân cận."""
    if reader is None or img_bgr is None or time.perf_counter() >= deadline:
        return None
    ih, iw = img_bgr.shape[:2]
    has_rec = callable(getattr(reader, "recognize", None))

    # Nhánh A: Tìm trực tiếp vòng tròn huy hiệu cam/đỏ hoặc xanh lam/lục qua HSV và chạy thẳng CRNN recognize (< 15ms)
    _torch_mod = sys.modules.get("torch")
    _inf_ctx = _torch_mod.inference_mode if (_torch_mod is not None and hasattr(_torch_mod, "inference_mode")) else None
    if has_rec and ih >= 60 and iw >= 60:
        try:
            hsv = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2HSV)
            m_warm = cv2.bitwise_or(cv2.inRange(hsv, (0, 80, 95), (26, 255, 255)), cv2.inRange(hsv, (165, 80, 95), (180, 255, 255)))
            m_cool = cv2.inRange(hsv, (85, 75, 85), (130, 255, 255))
            kern_el = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
            cands_c = []
            for prio, mask_raw in ((2.0, m_warm), (1.0, m_cool)):
                mask_c = cv2.morphologyEx(mask_raw, cv2.MORPH_CLOSE, kern_el)
                cnts, _ = cv2.findContours(mask_c, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
                for c in cnts:
                    x, y, w, h = cv2.boundingRect(c)
                    if w < 18 or h < 18 or w > iw * 0.45 or h > ih * 0.45:
                        continue
                    area = float(cv2.contourArea(c))
                    perim = max(1.0, float(cv2.arcLength(c, True)))
                    circ = 4.0 * np.pi * area / (perim * perim)
                    if circ < 0.45 or (max(w, h) / max(1.0, float(min(w, h)))) > 1.5:
                        continue
                    cands_c.append((prio * circ * min(area, 6400.0), x, y, w, h))
            cands_c.sort(key=lambda it: it[0], reverse=True)
            for _, x, y, w, h in cands_c[:2]:
                if time.perf_counter() >= deadline:
                    break
                ix0, ix1 = x + int(w * 0.10), x + int(w * 0.90)
                iy0, iy1 = y + int(h * 0.08), y + int(h * 0.76)
                sub = img_bgr[iy0:iy1, ix0:ix1]
                if sub.size == 0:
                    continue
                up = cv2.resize(sub, (96, 64), interpolation=cv2.INTER_CUBIC)
                _, gc, rc = cv2.split(up)
                inv_g = 255 - cv2.normalize(gc, None, 0, 255, cv2.NORM_MINMAX)
                rg_norm = cv2.normalize(cv2.subtract(rc, gc), None, 0, 255, cv2.NORM_MINMAX)
                gray_n = cv2.normalize(cv2.cvtColor(up, cv2.COLOR_BGR2GRAY), None, 0, 255, cv2.NORM_MINMAX)
                for cand_im in (inv_g, rg_norm, gray_n, up):
                    if time.perf_counter() >= deadline:
                        break
                    try:
                        if _inf_ctx is not None:
                            with _inf_ctx():
                                recs = reader.recognize(cand_im, allowlist="012", detail=1)
                        else:
                            recs = reader.recognize(cand_im, allowlist="012", detail=1)
                    except TypeError:
                        recs = reader.recognize(cand_im, detail=1)
                    non_thpt = False
                    cand_hit = None
                    for entry in recs or []:
                        if len(entry) >= 3:
                            t_dig = re.sub(r"\s+", "", str(entry[1]))
                            m = re.search(r"(?<!\d)(10|11|12)(?!\d)", t_dig)
                            if m and float(entry[2]) >= 0.28:
                                cand_hit = m.group(1)
                                break
                    if cand_hit:
                        try:
                            if _inf_ctx is not None:
                                with _inf_ctx():
                                    recs_all = reader.recognize(cand_im, allowlist="0123456789", detail=1)
                            else:
                                recs_all = reader.recognize(cand_im, allowlist="0123456789", detail=1)
                        except TypeError:
                            recs_all = recs
                        for e2 in recs_all or []:
                            if len(e2) >= 3:
                                td2 = re.sub(r"\s+", "", str(e2[1]))
                                cf2 = float(e2[2])
                                if re.fullmatch(r"[3-9]", td2) and cf2 >= 0.35:
                                    non_thpt = True
                                    break
                                m2 = re.search(r"(?<!\d)(10|11|12)(?!\d)", td2)
                                if m2 and cf2 >= 0.24:
                                    return m2.group(1)
                    if non_thpt:
                        break
        except (cv2.error, ValueError, TypeError, RuntimeError, IndexError, AttributeError, OSError):
            _LOG.debug("Bỏ qua lỗi (%s:3481)", __name__, exc_info=True)

    if fast_only:
        return None

    if not res_list or time.perf_counter() >= deadline:
        return None
    alpha_boxes = []
    for entry in res_list:
        try:
            box, txt, conf = entry
            if count_alpha_chars(str(txt)) < 2 or float(conf) < 0.12:
                continue
            xs = [float(pt[0]) for pt in box]
            ys = [float(pt[1]) for pt in box]
            x0, y0, x1, y1 = min(xs), min(ys), max(xs), max(ys)
            if (x1 - x0) * (y1 - y0) < 400.0:
                continue
            alpha_boxes.append((x0, y0, x1, y1, y1 - y0))
        except (ValueError, TypeError, IndexError):
            continue
    if not alpha_boxes:
        return None
    alpha_boxes.sort(key=lambda b: b[4], reverse=True)
    patches = []
    for _x0, y0, x1, y1, bh in alpha_boxes[:2]:
        bh = max(16.0, bh)
        cand_rects = (
            (int(max(0, x1 - bh * 0.15)), int(max(0, y0 - bh * 0.45)), int(min(iw, x1 + bh * 2.35)), int(min(ih, y1 + bh * 0.65))),
            (int(max(0, x1 - bh * 1.45)), int(max(0, y1 - bh * 0.15)), int(min(iw, x1 + bh * 0.65)), int(min(ih, y1 + bh * 1.55))),
        )
        for rx0, ry0, rx1, ry1 in cand_rects:
            if (rx1 - rx0) >= 18 and (ry1 - ry0) >= 18:
                patches.append(img_bgr[ry0:ry1, rx0:rx1])

    for patch in patches[:3]:
        if time.perf_counter() >= deadline:
            break
        p_up = cv2.resize(patch, (0, 0), fx=2.2, fy=2.2, interpolation=cv2.INTER_CUBIC)
        _, g_c, r_c = cv2.split(p_up)
        inv_g = 255 - cv2.normalize(g_c, None, 0, 255, cv2.NORM_MINMAX)
        rg_norm = cv2.normalize(cv2.subtract(r_c, g_c), None, 0, 255, cv2.NORM_MINMAX)
        gray_enh = cv2.normalize(cv2.cvtColor(p_up, cv2.COLOR_BGR2GRAY), None, 0, 255, cv2.NORM_MINMAX)
        if has_rec:
            try:
                recs_b = reader.recognize(inv_g, allowlist="0123456789", detail=1)
                for entry in recs_b or []:
                    if len(entry) >= 3:
                        t_dig = re.sub(r"\s+", "", str(entry[1]))
                        m = re.search(r"(?<!\d)(10|11|12)(?!\d)", t_dig)
                        if m and float(entry[2]) >= 0.30:
                            return m.group(1)
            except (cv2.error, ValueError, TypeError, RuntimeError, IndexError, AttributeError, OSError):
                _LOG.debug("Bỏ qua lỗi (%s:3534)", __name__, exc_info=True)
        for cand_im in (rg_norm, p_up, gray_enh):
            if time.perf_counter() >= deadline:
                break
            try:
                dets = reader.readtext(cand_im, allowlist="0123456789", detail=1, paragraph=False, low_text=0.20, text_threshold=0.40, mag_ratio=1.5)
            except TypeError:
                dets = reader.readtext(cand_im, detail=1, paragraph=False)
            if not dets:
                continue
            for d in dets:
                if len(d) < 3:
                    continue
                txt_c = re.sub(r"\s+", "", str(d[1]))
                conf_c = float(d[2])
                m = re.search(r"(?<!\d)(10|11|12)(?!\d)", txt_c)
                if m and conf_c >= 0.48:
                    return m.group(1)
    return None


OCR_FULL_PASS_BUDGET_RATIO = 0.75
OCR_CROP_PASS_BUDGET_RATIO = 0.65
OCR_FULL_PASS_MIN_SEC = 0.25
OCR_CROP_PASS_MIN_SEC = 0.18
OCR_FULL_FALLBACK_MIN_BUDGET_SEC = 0.55
OCR_CROP_STAGE_BUDGET_RATIO = 0.62
OCR_BADGE_PROBE_BUDGET_RATIO = 0.45
OCR_BADGE_PROBE_MIN_SEC = 0.12


def ocr_book_crop(reader, crop, mode_key: str = "mode1", full_frame=None, max_sec: float = 2.4, preferred_angle: int = 0, custom_rules: dict = None, single_pass_only: bool = False, skip_angles=None) -> dict:
    """
    Nhận diện chữ đa góc tối ưu cho ảnh chụp thật ngoài đời:
    - Dùng batch_size=8 trên CUDA/CPU để giải mã song song các hộp chữ.
    - Ghi nhớ hướng ưu tiên (preferred_angle) theo phiên để đọc trúng ngay lượt 1 trên băng tải xoay 90°/270°.
    - Hỗ trợ skip_angles để c_multi không quét lặp lại góc 0°/180° đã chạy thô ở lượt đầu.
    - Tầng 1 Hybrid hỗ trợ single_pass_only=True (<0.48s), Cục bộ hỗ trợ bổ trợ huy hiệu số lớp & fallback full_frame.
    """
    t_start = time.perf_counter()
    budget_s = max(0.15, float(max_sec or 2.4))
    deadline = t_start + budget_s
    timed_out_budget = False
    has_rec = callable(getattr(reader, "recognize", None))
    skip_set = {int(a) for a in (skip_angles or ()) if a in (0, 90, 180, 270)}

    # Chon canvas_size thich ung theo thuc nghiem GPU/CPU de dat < 250ms ma giu nguyen do chinh xac:
    # - mode3 (can gia bia, NXB, chu nho): luon giu 768
    # - budget_s <= 0.35 (che do sieu nhanh 250ms): 448 (~114ms med, 100% kip 250ms)
    # - single_pass_only (Hybrid/Fast Tang 1): 512 (~134ms med, giu nguyen do chinh xac 640)
    # - da goc voi budget <= 0.95: 640 de kip nhieu goc xoay hon; budget lon giu 768
    if mode_key == "mode3":
        pass_canvas = 768
    elif budget_s <= 0.35:
        pass_canvas = 448
    elif single_pass_only:
        pass_canvas = 512
    elif budget_s <= 0.95:
        pass_canvas = 640
    else:
        pass_canvas = 768

    if crop is None or getattr(crop, "size", 0) == 0:
        if full_frame is not None and getattr(full_frame, "size", 0) > 0:
            crop = full_frame
        else:
            rep = dbglog.report_ai_error("ERR_AI_OCR_ROI_EMPTY", "Vùng ảnh sách (ROI) bị rỗng khi gửi vào OCR", persist_db=False)
            return {
                "text": "", "raw_text": "", "conf": 0.0, "angle_used": 0,
                "angles_tried": [], "used_full_fallback": False,
                "layout": {"header": "", "title": "", "footer": ""},
                "debug_code": "ERR_ROI_EMPTY", "debug_msg": rep["formatted"],
            }

    _torch_mod = sys.modules.get("torch")
    _inf_ctx = _torch_mod.inference_mode if (_torch_mod is not None and hasattr(_torch_mod, "inference_mode")) else None
    pass1_dt = 0.0
    last_dt = 0.0
    has_pass1 = False

    def _has_budget_for_pass(dl: float, is_full: bool = False) -> bool:
        rem = dl - time.perf_counter()
        if rem <= 0.0:
            return False
        if not has_pass1:
            return True
        est_pass_dt = max(pass1_dt, last_dt)
        min_needed = (
            max(OCR_FULL_PASS_MIN_SEC, est_pass_dt * OCR_FULL_PASS_BUDGET_RATIO)
            if is_full
            else max(OCR_CROP_PASS_MIN_SEC, est_pass_dt * OCR_CROP_PASS_BUDGET_RATIO)
        )
        return rem >= min_needed

    def _run_read(img_bgr, canvas_sz=None):
        nonlocal pass1_dt, last_dt, has_pass1
        eff_canvas = int(canvas_sz if canvas_sz is not None else pass_canvas)
        t_r0 = time.perf_counter()
        try:
            if _inf_ctx is not None:
                with _inf_ctx():
                    res_list = reader.readtext(
                        img_bgr, detail=1, paragraph=False, batch_size=16, mag_ratio=1.0,
                        canvas_size=eff_canvas, low_text=0.30, text_threshold=0.55,
                    )
            else:
                res_list = reader.readtext(
                    img_bgr, detail=1, paragraph=False, batch_size=16, mag_ratio=1.0,
                    canvas_size=eff_canvas, low_text=0.30, text_threshold=0.55,
                )
        except TypeError:
            res_list = reader.readtext(img_bgr, detail=1, paragraph=False)
        dt_r = time.perf_counter() - t_r0
        last_dt = dt_r
        if not has_pass1:
            pass1_dt = dt_r
            has_pass1 = True
        ordered = _sort_ocr_reading_order(res_list, min_conf=OCR_MIN_WORD_CONF)
        kept = [(it["text"], it["conf"]) for it in ordered]
        raw_t = " ".join(t for t, _ in kept).strip()
        fixed_t = fix_ocr_typos(raw_t)
        avg_c = (sum(c for _, c in kept) / len(kept)) if kept else 0.0
        alpha_chars = count_alpha_chars(fixed_t)
        alpha_words = len(re.findall(r"[a-zA-ZÀ-ỹ]{2,}", fixed_t))
        rule = fast_rule_2servo(fixed_t, mode_key, custom_rules=custom_rules) if fixed_t else None
        has_subj = _has_subject_cue(normalize(fixed_t), text_compact(fixed_t)) if fixed_t else False
        meaningful = (alpha_chars >= 3) or (rule is not None)
        if meaningful:
            score = (2.5 if rule is not None else 0.0) + (1.15 if has_subj else 0.0) + min(1.2, alpha_words * 0.25) + avg_c
        else:
            score = avg_c * 0.15
        ih = img_bgr.shape[0] if getattr(img_bgr, "ndim", 0) >= 2 else 0
        layout = _extract_ocr_layout(res_list, ih, ordered=ordered)
        return {
            "text": fixed_t, "raw_text": raw_t, "conf": avg_c,
            "n_words": len(kept), "alpha_chars": alpha_chars, "alpha_words": alpha_words,
            "meaningful": meaningful, "rule": rule, "has_subj": has_subj, "score": score,
            "layout": layout, "raw_boxes": res_list, "img_ref": img_bgr,
        }

    def _empty_cand(img_bgr, deg_label: int) -> dict:
        return {
            "text": "", "raw_text": "", "conf": 0.0,
            "n_words": 0, "alpha_chars": 0, "alpha_words": 0,
            "meaningful": False, "rule": None, "has_subj": False, "score": 0.0,
            "layout": {"header": "", "title": "", "footer": ""},
            "raw_boxes": [], "img_ref": img_bgr, "angle_used": deg_label,
        }

    def _scan_image(src_img, step_deadline=None, allow_skip: bool = True, is_full_src: bool = False):
        nonlocal timed_out_budget
        eff_dl = step_deadline if step_deadline is not None else deadline
        eff_skip = skip_set if allow_skip else set()
        sh, sw = src_img.shape[:2]
        ocr_img = src_img
        if single_pass_only or budget_s <= 0.40:
            max_edge = float(pass_canvas)
            if max(sh, sw) > max_edge:
                sc = max_edge / max(sh, sw)
                ocr_img = cv2.resize(src_img, (int(sw * sc), int(sh * sc)), interpolation=cv2.INTER_AREA)
        else:
            max_multi = float(pass_canvas)
            if max(sh, sw) > max_multi:
                sc = max_multi / max(sh, sw)
                ocr_img = cv2.resize(src_img, (int(sw * sc), int(sh * sc)), interpolation=cv2.INTER_AREA)
            elif max(sh, sw) < 480 and min(sh, sw) >= 120:
                sc = min(max_multi, 560.0) / float(max(sh, sw))
                ocr_img = cv2.resize(src_img, (int(round(sw * sc)), int(round(sh * sc))), interpolation=cv2.INTER_CUBIC)

        rot_flags = {
            90: cv2.ROTATE_90_CLOCKWISE,
            180: cv2.ROTATE_180,
            270: cv2.ROTATE_90_COUNTERCLOCKWISE,
        }
        pref = int(preferred_angle or 0)

        def _try_attach_badge(cand_d, pre_badge_gr=None):
            if (
                cand_d is None
                or cand_d.get("rule") is not None
                or not cand_d.get("has_subj")
                or mode_key not in ("mode1", "mode3", "mode4", "mode6")
                or not has_rec
                or cand_d.get("img_ref") is None
            ):
                return
            norm_c = normalize(cand_d["text"])
            comp_c = text_compact(cand_d["text"])
            if _extract_grade(norm_c, comp_c) is not None or _extract_other_grade(norm_c, comp_c) is not None:
                return
            gr = pre_badge_gr
            if not gr and (deadline - time.perf_counter()) >= 0.04:
                gr = _probe_grade_badge(reader, cand_d["img_ref"], cand_d.get("raw_boxes"), deadline, fast_only=True)
            if gr:
                t_new = f"{cand_d['text']} {gr}".strip()
                cand_d["text"] = t_new
                cand_d["raw_text"] = f"{cand_d['raw_text']} {gr}".strip()
                cand_d["rule"] = fast_rule_2servo(t_new, mode_key, custom_rules=custom_rules)
                if cand_d["rule"] is not None:
                    cand_d["meaningful"] = True
                    cand_d["score"] += 2.5

        if single_pass_only:
            if pref in rot_flags:
                img_1 = cv2.rotate(ocr_img, rot_flags[pref])
                ang_1 = pref
            else:
                img_1 = ocr_img
                ang_1 = 0
            cand_1 = _run_read(img_1)
            cand_1["angle_used"] = ang_1
            # Chỉ quét huy hiệu số lớp khi lượt 1 đọc được môn học nhưng thiếu số lớp (tránh tốn ~80ms vô ích)
            _try_attach_badge(cand_1)
            tried_s = [ang_1]
            if not cand_1["meaningful"] and cand_1["rule"] is None and _has_budget_for_pass(deadline, is_full=is_full_src):
                ang_fb = (ang_1 + 180) % 360
                tried_s.append(ang_fb)
                cand_180 = _run_read(cv2.rotate(img_1, cv2.ROTATE_180))
                cand_180["angle_used"] = ang_fb
                _try_attach_badge(cand_180)
                if cand_180["score"] > cand_1["score"]:
                    cand_1 = cand_180
            return cand_1, tried_s

        def _read_upright_pass(base_img, deg_label: int, skip_enhance_empty: bool = False):
            nonlocal timed_out_budget
            sk = estimate_skew_angle(base_img)
            if abs(sk) >= 5.0:
                dk_deg = int(round(-sk))
                dk_raw = rotate_bound_bgr(base_img, -sk)
                best_p = _run_read(dk_raw)
                best_p["angle_used"] = dk_deg if deg_label == 0 else deg_label
                tried_l = [f"deskew:{dk_deg}"] if deg_label == 0 else [deg_label]
                _try_attach_badge(best_p)
                if (best_p["rule"] is None or best_p["conf"] < 0.72) and not (skip_enhance_empty and not best_p["meaningful"]):
                    if _has_budget_for_pass(eff_dl, is_full=is_full_src):
                        enh_p = enhance_for_ocr(dk_raw)
                        cand_e = _run_read(enh_p)
                        cand_e["angle_used"] = best_p["angle_used"]
                        _try_attach_badge(cand_e)
                        if cand_e["score"] > best_p["score"]:
                            best_p = cand_e
                    else:
                        timed_out_budget = True
                return best_p, tried_l, dk_raw

            if deg_label in eff_skip:
                best_p = _empty_cand(base_img, deg_label)
                tried_l = []
                if not skip_enhance_empty:
                    if _has_budget_for_pass(eff_dl, is_full=is_full_src):
                        enh_p = enhance_for_ocr(base_img)
                        cand_e = _run_read(enh_p)
                        cand_e["angle_used"] = deg_label
                        tried_l.append(deg_label)
                        _try_attach_badge(cand_e)
                        if cand_e["score"] > best_p["score"]:
                            best_p = cand_e
                    else:
                        timed_out_budget = True
                return best_p, tried_l, base_img

            best_p = _run_read(base_img)
            best_p["angle_used"] = deg_label
            tried_l = [deg_label]
            _try_attach_badge(best_p)
            if best_p["rule"] is None and not (skip_enhance_empty and not best_p["meaningful"]):
                if _has_budget_for_pass(eff_dl, is_full=is_full_src):
                    enh_p = enhance_for_ocr(base_img)
                    cand_e = _run_read(enh_p)
                    cand_e["angle_used"] = deg_label
                    _try_attach_badge(cand_e)
                    if cand_e["score"] > best_p["score"]:
                        best_p = cand_e
                else:
                    timed_out_budget = True
            return best_p, tried_l, base_img

        if pref in rot_flags:
            pref_img = cv2.rotate(ocr_img, rot_flags[pref])
            cand_best, tried, _ = _read_upright_pass(pref_img, pref)
            is_clean_upright = cand_best["meaningful"] and (
                (cand_best["alpha_words"] >= 2 and cand_best["conf"] >= 0.48 and len(cand_best["text"]) >= 8)
                or (cand_best["alpha_words"] >= 3 and cand_best["conf"] >= 0.42 and len(cand_best["text"]) >= 12)
            )
            if cand_best["rule"] is None and not is_clean_upright:
                for deg in (0, 270, 90, 180):
                    if deg == pref or deg in eff_skip:
                        continue
                    if not _has_budget_for_pass(eff_dl, is_full=is_full_src):
                        timed_out_budget = True
                        break
                    tried.append(deg)
                    rot_img = cv2.rotate(ocr_img, rot_flags[deg]) if deg in rot_flags else ocr_img
                    cand = _run_read(rot_img)
                    cand["angle_used"] = deg
                    _try_attach_badge(cand)
                    if cand["score"] > cand_best["score"]:
                        cand_best = cand
                    if cand["rule"] is not None or (cand["meaningful"] and cand["conf"] >= 0.55 and cand["alpha_words"] >= 2):
                        break
            return cand_best, tried

        orient = estimate_text_orientation(ocr_img)
        cand_best, tried, base_0 = _read_upright_pass(ocr_img, 0, skip_enhance_empty=(orient == "vertical"))

        is_clean_upright = cand_best["meaningful"] and (
            (cand_best["alpha_words"] >= 2 and cand_best["conf"] >= 0.48 and len(cand_best["text"]) >= 8)
            or (cand_best["alpha_words"] >= 3 and cand_best["conf"] >= 0.42 and len(cand_best["text"]) >= 12)
        )
        if cand_best["rule"] is None and not is_clean_upright:
            if cand_best.get("has_subj"):
                # Đã đọc được tên môn học theo chiều ngang -> không tốn thời gian xoay dọc 270/90
                rot_plan = ((180, cv2.ROTATE_180),)
            elif orient == "vertical" or sw > sh * 1.15 or (180 in eff_skip):
                rot_plan = (
                    (270, cv2.ROTATE_90_COUNTERCLOCKWISE),
                    (90, cv2.ROTATE_90_CLOCKWISE),
                    (180, cv2.ROTATE_180),
                )
            else:
                rot_plan = (
                    (180, cv2.ROTATE_180),
                    (270, cv2.ROTATE_90_COUNTERCLOCKWISE),
                    (90, cv2.ROTATE_90_CLOCKWISE),
                )
            for deg, rot_flag in rot_plan:
                if not _has_budget_for_pass(eff_dl, is_full=is_full_src):
                    timed_out_budget = True
                    break
                rot_img = cv2.rotate(base_0, rot_flag)
                if deg in eff_skip:
                    cand = _empty_cand(rot_img, deg)
                else:
                    tried.append(deg)
                    cand = _run_read(rot_img)
                    cand["angle_used"] = deg
                    _try_attach_badge(cand)
                    if cand["score"] > cand_best["score"]:
                        cand_best = cand
                    if cand["rule"] is not None or (cand["meaningful"] and cand["conf"] >= 0.55 and cand["alpha_words"] >= 2):
                        break
                if deg == 180 and cand["rule"] is None and not cand.get("has_subj") and has_rec and _has_budget_for_pass(eff_dl, is_full=is_full_src):
                    if deg in eff_skip:
                        tried.append(180)
                    cand_enh180 = _run_read(enhance_for_ocr(rot_img))
                    cand_enh180["angle_used"] = 180
                    _try_attach_badge(cand_enh180)
                    if cand_enh180["score"] > cand_best["score"]:
                        cand_best = cand_enh180
                    if cand_enh180["rule"] is not None or (cand_enh180["meaningful"] and cand_enh180["conf"] >= 0.55 and cand_enh180["alpha_words"] >= 2):
                        break
        return cand_best, tried

    can_full_fb = (
        (not single_pass_only)
        and full_frame is not None
        and getattr(full_frame, "size", 0) > 0
        and crop.size < int(full_frame.size * 0.85)
        and budget_s >= OCR_FULL_FALLBACK_MIN_BUDGET_SEC
    )
    crop_dl = (t_start + budget_s * OCR_CROP_STAGE_BUDGET_RATIO) if can_full_fb else deadline
    best, angles_tried = _scan_image(crop, step_deadline=crop_dl, allow_skip=True)
    used_full_fallback = False

    # Tự động fallback quét toàn khung nếu ROI bị cắt mất tiêu đề VÀ vẫn còn ngân sách thời gian
    need_full_fallback = (
        (not single_pass_only)
        and full_frame is not None
        and getattr(full_frame, "size", 0) > 0
        and crop.size < int(full_frame.size * 0.90)
        and (
            not best["meaningful"]
            or (best["rule"] is None and not best["has_subj"] and (best["conf"] < 0.45 or best["alpha_chars"] < 8))
        )
        and _has_budget_for_pass(deadline, is_full=True)
    )
    if need_full_fallback:
        full_best, full_tried = _scan_image(full_frame, step_deadline=deadline, allow_skip=False, is_full_src=True)
        if full_best["score"] > best["score"] and (full_best["meaningful"] or not best["meaningful"]):
            best = full_best
            angles_tried = angles_tried + [f"full:{d}" for d in full_tried]
            used_full_fallback = True

    if (
        (not single_pass_only)
        and mode_key in ("mode1", "mode3", "mode4", "mode6")
        and best.get("rule") is None
        and best.get("has_subj")
        and best.get("img_ref") is not None
        and (deadline - time.perf_counter()) >= max(OCR_BADGE_PROBE_MIN_SEC, max(pass1_dt, last_dt) * OCR_BADGE_PROBE_BUDGET_RATIO)
    ):
        norm_b = normalize(best["text"])
        comp_b = text_compact(best["text"])
        if _extract_grade(norm_b, comp_b) is None:
            badge_gr = _probe_grade_badge(reader, best["img_ref"], best.get("raw_boxes"), deadline)
            if badge_gr:
                cand_txt = f"{best['text']} {badge_gr}".strip()
                best["text"] = cand_txt
                best["raw_text"] = f"{best['raw_text']} {badge_gr}".strip()
                best["rule"] = fast_rule_2servo(cand_txt, mode_key, custom_rules=custom_rules)

    debug_code = "OK"
    debug_msg = ""
    if timed_out_budget and not best["meaningful"]:
        rep = dbglog.report_ai_error("ERR_AI_OCR_TIMEOUT_BUDGET", f"Ngắt sớm sau {max_sec:.1f}s", persist_db=False)
        debug_msg = rep["formatted"]
    out_text = best["text"]
    out_conf = best["conf"]

    if not out_text and not best["raw_text"]:
        qm = dbglog.image_quality_metrics(crop)
        debug_code = "ERR_OCR_EMPTY"
        out_conf = 0.0
        debug_msg = dbglog.log_debug_error(
            "ERR_OCR_EMPTY",
            "Không đọc được chữ sau khi thử xoay đa hướng" + (" + toàn khung" if used_full_fallback else ""),
            level="WARNING",
            angles=angles_tried,
            size=f"{qm['w']}x{qm['h']}",
            blur=qm["blur_var"],
            bright=qm["brightness"],
            hint=qm["hint"],
        )
    elif not best["meaningful"]:
        # Lọc bỏ ký tự rác đơn ('4', '5', '@', '8 !') để không báo tự tin ảo và kích hoạt cứu bằng Hybrid/Gemini
        qm = dbglog.image_quality_metrics(crop)
        debug_code = "ERR_OCR_NOISE"
        debug_msg = dbglog.log_debug_error(
            "ERR_OCR_NOISE",
            "Chỉ đọc được ký tự nhiễu rời rạc (< 3 chữ cái), đã loại bỏ tránh tự tin ảo",
            level="WARNING",
            raw=out_text[:24],
            conf=f"{out_conf:.0%}",
            angle=best["angle_used"],
            hint=qm["hint"],
        )
        out_text = ""
        out_conf = 0.0
    elif out_conf < 0.40:
        qm = dbglog.image_quality_metrics(crop)
        debug_code = "ERR_OCR_LOW_CONF"
        debug_msg = dbglog.log_debug_error(
            "ERR_OCR_LOW_CONF",
            "Độ rõ chữ OCR thấp (nghi mờ chuyển động / chói lóa / lệch góc)",
            level="WARNING",
            conf=f"{out_conf:.0%}",
            angle=best["angle_used"],
            text=out_text[:40],
            blur=qm["blur_var"],
            bright=qm["brightness"],
            hint=qm["hint"],
        )

    return {
        "text": out_text,
        "raw_text": best["raw_text"],
        "conf": out_conf,
        "angle_used": best["angle_used"],
        "angles_tried": angles_tried,
        "used_full_fallback": used_full_fallback,
        "layout": best.get("layout") or {"header": "", "title": "", "footer": ""},
        "debug_code": debug_code,
        "debug_msg": debug_msg,
    }


def text_similarity(a: str, b: str) -> float:
    ka, kb = text_compact(a), text_compact(b)
    if not ka or not kb:
        # Hai chuỗi rỗng KHÔNG được coi là đồng thuận 1.0 (tránh dừng sớm khi sách chưa vào khung hình)
        return 0.0
    return difflib.SequenceMatcher(None, ka, kb).ratio()


def pick_consensus(cands):
    n = len(cands)
    if n == 1:
        return 0, (1.0 if text_compact(cands[0]["text"]) else 0.0)
    non_empty = [i for i in range(n) if text_compact(cands[i]["text"])]
    if not non_empty:
        return 0, 0.0
    if len(non_empty) == 1:
        return non_empty[0], 0.5
    sims = [[1.0 if i == j else text_similarity(cands[i]["text"], cands[j]["text"]) for j in range(n)] for i in range(n)]
    agree = {i: sum(sims[i][j] for j in non_empty if j != i) / (len(non_empty) - 1) for i in non_empty}

    def _cand_score(i):
        txt = str(cands[i].get("text") or "")
        conf = float(cands[i].get("conf", 0.0) or 0.0)
        n_total = len(txt.replace(" ", ""))
        n_clean = sum(1 for ch in txt if ch.isalnum())
        n_alpha = count_alpha_chars(txt)
        clean_ratio = (n_clean / float(n_total)) if n_total > 0 else 0.0
        len_bonus = min(0.12, n_alpha / 60.0) * clean_ratio
        noise_penalty = 0.20 * max(0.0, 1.0 - clean_ratio)
        return agree[i] + 0.55 * conf + len_bonus - noise_penalty

    best = max(non_empty, key=_cand_score)
    pairs = len(non_empty) * (len(non_empty) - 1) / 2
    avg_sim = sum(sims[i][j] for idx_i, i in enumerate(non_empty) for j in non_empty[idx_i + 1:]) / pairs
    return best, avg_sim

def probe_badge_multirot(reader, crop_bgr, max_sec: float = 0.08):
    """Quét nhanh huy hiệu số lớp (10/11/12) qua 4 góc xoay 0/90/270/180 trên vùng bìa đã tách (< 25ms)."""
    if reader is None or crop_bgr is None or getattr(crop_bgr, "size", 0) == 0:
        return None
    dl = time.perf_counter() + max(0.02, float(max_sec))
    for rot_flag in (None, cv2.ROTATE_90_CLOCKWISE, cv2.ROTATE_90_COUNTERCLOCKWISE, cv2.ROTATE_180):
        if time.perf_counter() >= dl:
            break
        im = cv2.rotate(crop_bgr, rot_flag) if rot_flag is not None else crop_bgr
        gr = _probe_grade_badge(reader, im, None, dl, fast_only=True)
        if gr in ("10", "11", "12"):
            return gr
    return None


_RAPID_OCR_LOCK = threading.Lock()
_RAPID_OCR_ENGINE = None
_RAPID_OCR_UNAVAILABLE = False


def rapidocr_fallback_read(
    img_bgr,
    mode_key: str = "mode1",
    custom_rules: dict = None,
    subject_rules: dict = None,
    class_rules: dict = None,
    full_frame=None,
    max_sec: float | None = None,
):
    """Dự phòng offline nhanh bằng RapidOCR (PP-OCR ONNX, max 640px) khi EasyOCR và VisualCoverBank đều không đọc được."""
    global _RAPID_OCR_ENGINE, _RAPID_OCR_UNAVAILABLE
    if img_bgr is None or getattr(img_bgr, "size", 0) == 0 or _RAPID_OCR_UNAVAILABLE:
        return None
    deadline = (time.perf_counter() + max(0.0, float(max_sec))) if max_sec is not None else None
    if deadline is not None and (deadline - time.perf_counter()) < 0.05:
        return None
    with _RAPID_OCR_LOCK:
        if _RAPID_OCR_ENGINE is None and not _RAPID_OCR_UNAVAILABLE:
            try:
                from rapidocr_onnxruntime import RapidOCR
                _RAPID_OCR_ENGINE = RapidOCR(use_cls=False, intra_op_num_threads=2, inter_op_num_threads=1)
            except (ImportError, OSError, RuntimeError, ValueError, TypeError, AttributeError):
                _RAPID_OCR_UNAVAILABLE = True
                return None
        eng = _RAPID_OCR_ENGINE
    if eng is None:
        return None
    if deadline is not None and (deadline - time.perf_counter()) < 0.05:
        return None

    def _run_rapid_on(src_bgr):
        sh, sw = src_bgr.shape[:2]
        work = src_bgr
        if max(sh, sw) > 640:
            sc = 640.0 / max(sh, sw)
            work = cv2.resize(src_bgr, (int(sw * sc), int(sh * sc)), interpolation=cv2.INTER_AREA)
        elif max(sh, sw) < 360:
            sc = 420.0 / max(1, max(sh, sw))
            work = cv2.resize(src_bgr, (int(sw * sc), int(sh * sc)), interpolation=cv2.INTER_CUBIC)
        res, _ = eng(work)
        if not res:
            return None
        items = [(str(it[1]).strip(), float(it[2])) for it in res if len(it) >= 3 and str(it[1]).strip() and float(it[2]) >= 0.35]
        if not items:
            return None
        txt = fix_ocr_typos(" ".join(t for t, _ in items))
        if count_alpha_chars(txt) < 3:
            return None
        avg_c = sum(c for _, c in items) / len(items)
        rule = fast_rule_2servo(
            txt, mode_key,
            custom_rules=custom_rules,
            subject_rules=subject_rules,
            class_rules=class_rules,
        )
        return {"text": txt, "conf": avg_c, "rule": rule}

    try:
        ng = extract_non_green_book_crop(img_bgr)
        work_src = ng if (ng is not None and getattr(ng, "size", 0) > 0) else img_bgr
        if deadline is not None and (deadline - time.perf_counter()) < 0.05:
            return None
        t_p1 = time.perf_counter()
        hit = _run_rapid_on(work_src)
        p1_dt = time.perf_counter() - t_p1
        if (
            (hit is None or (hit.get("rule") is None and count_alpha_chars(hit.get("text", "")) < 8))
            and full_frame is not None
            and getattr(full_frame, "size", 0) > 0
            and work_src.size < int(full_frame.size * 0.75)
            and (deadline is None or (deadline - time.perf_counter()) >= max(0.08, p1_dt * OCR_CROP_PASS_BUDGET_RATIO))
        ):
            full_hit = _run_rapid_on(full_frame)
            if full_hit and (
                hit is None
                or (full_hit.get("rule") is not None and hit.get("rule") is None)
                or count_alpha_chars(full_hit.get("text", "")) > count_alpha_chars(hit.get("text", ""))
            ):
                hit = full_hit
        if hit and hit.get("rule") is None:
            alpha_w = len(re.findall(r"[a-zA-ZÀ-ỹ]{2,}", hit.get("text", "")))
            if alpha_w < 2 and float(hit.get("conf", 0.0)) < 0.70:
                return None
        return hit
    except (cv2.error, OSError, RuntimeError, ValueError, TypeError, AttributeError, IndexError):
        return None


# ============================ GIAO DIỆN DESKTOP DARK THEME ============================
if __name__ == "__main__":
    from booksort.ui import desktop_app as ui_modern
    ui_modern.run_modern_app()


# Re-export extracted OCR submodules (imported after core globals to avoid circular imports).
from booksort.ocr.mode_rules import (  # noqa: E402, F401
    BINS,
    DEFAULT_CLASS_QUOTA_RULES,
    DEFAULT_CLASS_QUOTA_SAMPLES,
    DEFAULT_CUSTOM_RULES,
    DEFAULT_SUBJECT_RULES,
    MODES,
    SUBJECT_MODE_CHOICES,
    SUBJECT_MODE_PASS_OTHER,
    _clamp_quota_int,
    _class_quota_totals,
    _resolve_subject_choice,
    apply_class_rules_to_modes,
    apply_subject_rules_to_modes,
    build_mode5_bins,
    build_mode6_bins,
    export_class_rules_csv,
    import_class_rules_csv,
    increment_mode6_done,
    normalize_class_quota_rules,
    normalize_subject_rules,
    parse_class_grade,
    sort_class_names,
)
apply_class_rules_to_modes(DEFAULT_CLASS_QUOTA_RULES)
from booksort.ocr.learn_store import (  # noqa: E402, F401
    LearnStore,
    MLClassifier,
    SEMANTIC_SYNONYMS,
)
from booksort.ocr.cover_bank import (  # noqa: E402, F401
    CoverCNNClassifier,
    VisualCoverBank,
    fuse_ocr_and_visual_cover,
)
