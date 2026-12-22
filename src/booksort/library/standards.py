#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
library_standards.py - Chuẩn nghiệp vụ thư viện Việt Nam & Quốc tế cho BookSort AI:
  1. Bảng phân loại BBK rút gọn 19 dãy (chuẩn thư viện trường học Việt Nam: 0..9 + 37, 51, 53, 54, 57, 8(V), 9(V), 91, TN).
  2. Chuẩn biên mục Anh-Mỹ AACR2 / ISBD (đảo tên tác giả ngoại, phiếu mô tả chuẩn dấu ISBD, Cutter tác giả).
  3. Chuẩn trao đổi dữ liệu MARC21 (.mrk) & mã phân loại LCC (Thư viện Quốc hội Mỹ).
  4. Thống kê sách nhập về theo Năm / Năm học (Sổ ĐKTQ) & phân bổ theo 19 dãy.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any
import logging

_LOG = logging.getLogger(__name__)

STANDARD_19_ROWS = (
    {"row_no": 1,  "row_id": "D01", "bbk_code": "0",  "ddc_map": "000",     "name": "Tổng loại", "description": "Tài liệu tổng hợp, Tin học, Lập trình, AI, Bách khoa thư"},
    {"row_no": 2,  "row_id": "D02", "bbk_code": "1",  "ddc_map": "100",     "name": "Triết học, tâm lý học, logich học", "description": "Triết học, Tâm lý học, Lôgích học, Đạo đức, Kỹ năng sống"},
    {"row_no": 3,  "row_id": "D03", "bbk_code": "2",  "ddc_map": "200",     "name": "Chủ nghĩa vô thần, tôn giáo", "description": "Chủ nghĩa vô thần, Tôn giáo, Phật giáo, Tín ngưỡng"},
    {"row_no": 4,  "row_id": "D04", "bbk_code": "3K", "ddc_map": "335",     "name": "Chủ nghĩa Mác - Lênin", "description": "Chủ nghĩa Mác - Lênin, Tư tưởng Hồ Chí Minh, Triết học Mác-Lênin"},
    {"row_no": 5,  "row_id": "D05", "bbk_code": "3",  "ddc_map": "300",     "name": "Xã hội chính trị", "description": "GDKT&PL, GDQP&AN, Kinh tế, Pháp luật, Chính trị, Xã hội, Giáo dục, HĐTN - Hướng nghiệp"},
    {"row_no": 6,  "row_id": "D06", "bbk_code": "4",  "ddc_map": "400",     "name": "Ngôn ngữ học", "description": "Ngôn ngữ học, Tiếng Việt, Tiếng Anh, Ngoại ngữ, Từ điển"},
    {"row_no": 7,  "row_id": "D07", "bbk_code": "5",  "ddc_map": "500",     "name": "Khoa học tự nhiên & toán học", "description": "Toán học, Đại số, Hình học, Vật lí, Hóa học, Sinh học, KHTN, Thiên văn học"},
    {"row_no": 8,  "row_id": "D08", "bbk_code": "5A", "ddc_map": "599",     "name": "Nhân chủng học", "description": "Nhân chủng học, Giải phẫu người, Tiến hóa loài người"},
    {"row_no": 9,  "row_id": "D09", "bbk_code": "61", "ddc_map": "610",     "name": "Y học - Y tế", "description": "Y học, Y tế, Sức khỏe, Dược học, Dinh dưỡng"},
    {"row_no": 10, "row_id": "D10", "bbk_code": "6",  "ddc_map": "600",     "name": "Kỹ thuật", "description": "Kỹ thuật, Công nghệ, Cơ khí, Điện tử, Xây dựng"},
    {"row_no": 11, "row_id": "D11", "bbk_code": "63", "ddc_map": "630",     "name": "Nông nghiệp", "description": "Nông nghiệp, Trồng trọt, Chăn nuôi, Lâm nghiệp, Thủy sản"},
    {"row_no": 12, "row_id": "D12", "bbk_code": "7",  "ddc_map": "700",     "name": "Nghệ thuật", "description": "Nghệ thuật, Mỹ thuật, Âm nhạc, Kiến trúc, Nhiếp ảnh"},
    {"row_no": 13, "row_id": "D13", "bbk_code": "7A", "ddc_map": "796",     "name": "Thể dục - thể thao", "description": "Thể dục, Thể thao, GDTC, Bóng đá, Bóng rổ, Cầu lông"},
    {"row_no": 14, "row_id": "D14", "bbk_code": "8",  "ddc_map": "800",     "name": "Nghiên cứu văn học", "description": "Nghiên cứu văn học, Lý luận văn học, Phê bình văn học, Ngữ văn"},
    {"row_no": 15, "row_id": "D15", "bbk_code": "9",  "ddc_map": "900",     "name": "Lịch sử", "description": "Lịch sử Việt Nam, Lịch sử thế giới, Tiểu sử danh nhân"},
    {"row_no": 16, "row_id": "D16", "bbk_code": "91", "ddc_map": "910",     "name": "Địa lý", "description": "Địa lý, Địa lí, Atlat địa lí, Du lịch"},
    {"row_no": 17, "row_id": "D17", "bbk_code": "K",  "ddc_map": "398",     "name": "Văn học dân gian", "description": "Văn học dân gian, Ca dao, Tục ngữ, Truyện cổ tích, Thần thoại"},
    {"row_no": 18, "row_id": "D18", "bbk_code": "K",  "ddc_map": "895.922", "name": "Tác phẩm văn học", "description": "Tác phẩm văn học, Tiểu thuyết, Truyện ngắn, Truyện dài, Thơ"},
    {"row_no": 19, "row_id": "D19", "bbk_code": "Đ",  "ddc_map": "080",     "name": "Sách thiếu nhi", "description": "Sách thiếu nhi, Truyện tranh, Manga, Doraemon, Conan"},
)
_ROW_BY_ID = {r["row_id"]: r for r in STANDARD_19_ROWS}

_VN_SURNAMES = {
    "nguyen", "tran", "le", "pham", "hoang", "huynh", "phan", "vu", "vo",
    "dang", "bui", "do", "ho", "ngo", "duong", "ly", "doan", "trinh",
    "dinh", "mai", "truong", "to", "nam", "cao", "dao", "ha", "luu", "ta",
    "chu", "la", "thai", "trieu", "ton", "phung", "vuong",
    "luong", "khuat", "quach", "mac", "lam", "diep", "nghiem", "khong",
    "nong", "bach", "au", "kieu", "luc", "tong", "mach", "thach", "giang",
    "vi", "ma", "lo", "cam", "sam", "ong", "co", "tu", "ngan", "chiem",
    "lieu", "phu", "hoa",
}

_STRICT_VN_FAMILY_SURNAMES = {
    "nguyen", "tran", "le", "pham", "hoang", "huynh", "phan", "vu", "vo",
    "dang", "bui", "do", "ho", "ngo", "duong", "luong", "dinh", "truong",
    "doan", "trinh", "luu", "ta", "dao", "phung", "khuat", "quach", "nghiem",
    "khong", "nong", "kieu", "luc", "ton", "chu", "trieu", "mac", "diep",
}

_VN_MIDDLE_TOKENS = {
    "van", "thi", "huu", "duc", "minh", "quoc", "ngoc", "thanh", "xuan",
    "gia", "duy", "kim", "phuong", "hong", "thu", "thuy", "hai", "hoai",
    "tuan", "ba", "dinh", "sy", "si", "the", "khac", "cong", "quang",
    "tien", "manh", "anh", "bao", "nhat", "hoang",
}


def _strip_accents(s: str) -> str:
    s = unicodedata.normalize("NFKD", str(s or "").replace("Đ", "D").replace("đ", "d"))
    return "".join(ch for ch in s if not unicodedata.combining(ch))


def _norm(s: str) -> str:
    s = _strip_accents(s).lower()
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    return " ".join(s.split())


def infer_lcc_code(ddc: str = "", title: str = "", subject: str = "") -> str:
    """Ánh xạ DDC / nhan đề sang ký hiệu phân loại Thư viện Quốc hội Mỹ (LCC)."""
    d = str(ddc or "").strip()
    t = _norm(f"{title} {subject}")
    if d.startswith("004") or d.startswith("005") or d.startswith("006"):
        return "QA76"
    if d.startswith("51"):
        return "QA"
    if d.startswith("53"):
        return "QC"
    if d.startswith("54"):
        return "QD"
    if d.startswith("57"):
        return "QH"
    if d.startswith("5"):
        return "Q"
    if d.startswith("895.922") or "ngu van" in t:
        return "PL"
    if d.startswith("8"):
        return "PN"
    if d.startswith("959.7") or "lich su" in t:
        return "DS"
    if d.startswith("91") or "dia li" in t or "dia ly" in t:
        return "G"
    if d.startswith("9"):
        return "D"
    if d.startswith("33"):
        return "HB"
    if d.startswith("355") or "quoc phong" in t:
        return "U"
    if d.startswith("37") or "trai nghiem" in t or "giao duc" in t:
        return "L"
    if d.startswith("3"):
        return "H"
    if d.startswith("42") or "tieng anh" in t or "english" in t:
        return "PE"
    if d.startswith("4"):
        return "P"
    if d.startswith("6"):
        return "T"
    if d.startswith("796") or "the chat" in t:
        return "GV"
    if d.startswith("7"):
        return "N"
    if d.startswith("15"):
        return "BF"
    if d.startswith("1"):
        return "B"
    if d.startswith("2"):
        return "BL"
    return "Z"


_ROW19_RULES: tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...] = (
    # (row_id, ddc_prefixes, keywords)
    ("D19", (), ("thieu nhi", "truyen tranh", "manga", "doraemon", "conan", "nhi dong")),
    ("D17", ("398",), ("dan gian", "ca dao", "tuc ngu", "co tich", "than thoai", "truyen thuyet")),
    ("D04", ("335",), ("mac lenin", "mac - lenin", "tu tuong ho chi minh", "chu nghia mac")),
    ("D08", ("599",), ("nhan chung", "giai phau nguoi")),
    ("D09", ("61",), ("y hoc", "y te", "suc khoe", "duoc hoc", "benh ", "dinh duong")),
    ("D11", ("63",), ("nong nghiep", "trong trot", "chan nuoi", "lam nghiep", "thuy san")),
    ("D10", ("6",), ("ky thuat", "cong nghe", "co khi", "dien tu", "xay dung")),
    ("D13", ("796",), ("the duc", "the thao", "the chat", "bong ro", "bong da", "cau long", "gdtc")),
    ("D12", ("7",), ("nghe thuat", "my thuat", "am nhac", "kien truc", "hoi hoa")),
    ("D07", ("5",), ("toan", "dai so", "hinh hoc", "giai tich", "vat li", "vat ly", "hoa hoc", "sinh hoc", "khoa hoc tu nhien", "khtn", "thien van")),
    ("D06", ("4",), ("tieng anh", "global success", "ngoai ngu", "tu dien", "ngu phap", "ngon ngu")),
    ("D05", ("3",), ("trai nghiem", "huong nghiep", "hdtn", "su pham", "giao duc", "kinh te", "phap luat", "gdkt", "quoc phong", "an ninh", "gdqp", "chinh tri", "xa hoi")),
    ("D18", (), ("tieu thuyet", "truyen dai", "truyen ngan", "tap tho", "nha gia kim", "alchemist", "nguyen nhat anh", "to hoai", "nam cao", "paulo coelho", "haruki murakami", "tac pham van hoc")),
    ("D14", ("8",), ("ngu van", "nghien cuu van hoc", "ly luan van hoc", "phe binh van hoc", "van hoc")),
    ("D16", ("91",), ("dia li", "dia ly", "atlat", "du lich")),
    ("D15", ("9",), ("lich su", "tieu su", "danh nhan")),
    ("D02", ("1",), ("triet hoc", "tam ly", "logich", "logic", "dao duc", "ky nang song")),
    ("D03", ("2",), ("ton giao", "vo than", "phat giao", "tin nguong")),
)


def classify_19_rows(
    title: str,
    subject: str = "",
    category: str = "",
    ddc: str = "",
    author: str = "",
) -> dict:
    """Phân loại sách vào đúng 1 trong 19 môn loại khoa học chính của thư viện."""
    t = _norm(f"{title} {subject} {category} {author}")
    d = str(ddc or "").strip()

    row = _ROW_BY_ID["D01"]
    matched = False
    # Ưu tiên khớp D18 (tác phẩm văn học cụ thể) trước khi rơi về D14 chung (DDC 8xx).
    _d18_kws = next((kws for rid, _p, kws in _ROW19_RULES if rid == "D18"), ())
    if (not d or d.startswith("8")) and any(k in t for k in _d18_kws):
        row = _ROW_BY_ID["D18"]
        matched = True
    # Sau đó ưu tiên khớp mã DDC tường minh trên toàn bảng trước khi fallback sang từ khóa.
    if not matched and d:
        for row_id, ddc_prefixes, _kws in _ROW19_RULES:
            if ddc_prefixes and any(d.startswith(p) for p in ddc_prefixes):
                row = _ROW_BY_ID[row_id]
                matched = True
                break
    if not matched:
        for row_id, _ddc_prefixes, kws in _ROW19_RULES:
            if any(
                (re.search(rf"\b{re.escape(k.strip())}\b", t) if len(k.strip()) <= 5 else (k in t))
                for k in kws
            ):
                row = _ROW_BY_ID[row_id]
                break

    eff_ddc = d or row["ddc_map"]
    lcc = infer_lcc_code(eff_ddc, title, subject)
    return {
        "row_no": row["row_no"],
        "row_id": row["row_id"],
        "bbk_code": row["bbk_code"],
        "name": row["name"],
        "ddc": eff_ddc,
        "lcc_code": lcc,
        "label": f"Dãy {row['row_no']:02d} ({row['bbk_code']}) - {row['name']}",
    }


# Bảng phụ âm đầu chuẩn (Bảng Kí Hiệu Tác Giả, trang 98) — xếp từ dài đến ngắn
_VN_ONSETS = (
    "ngh", "ch", "gi", "kh", "ng", "nh", "ph", "qu", "th", "tr",
    "bl", "br", "fl", "fr", "gl", "gr", "pl", "pr",
    "sb", "sk", "sl", "sm", "sn", "sp", "sq", "sr", "st", "sv",
    "ts", "vl", "vr",
    "b", "c", "d", "đ", "f", "g", "h", "j", "k", "l", "m", "n",
    "p", "q", "r", "s", "t", "v", "w", "x", "z",
)

# Bảng vần chuẩn đầy đủ (trang 99-100): bảo toàn ă, â, ê, ô, ơ, ư
_VN_RIME_CODES = {
    # A (100-112)
    "a": "100", "ac": "101", "ach": "102", "ai": "103", "am": "104", "an": "105",
    "ang": "106", "anh": "107", "ao": "108", "ap": "109", "at": "110", "au": "111", "ay": "112",
    # Ă (113-118)
    "ăc": "113", "ăm": "114", "ăn": "115", "ăng": "116", "ăp": "117", "ăt": "118",
    # Â (119-126)
    "âc": "119", "âm": "120", "ân": "121", "âng": "122", "âp": "123", "ât": "124", "âu": "125", "ây": "126",
    # E (200-207)
    "e": "200", "ec": "201", "em": "202", "en": "203", "eng": "204", "eo": "205", "ep": "206", "et": "207",
    # Ê (250-259)
    "ê": "250", "êc": "251", "êch": "252", "êm": "253", "ên": "254", "êng": "255",
    "ênh": "256", "êp": "257", "êt": "258", "êu": "259",
    # I (300-315)
    "i": "300", "ia": "301", "ich": "302", "iec": "303", "iêc": "303",
    "iêm": "304", "iên": "305", "iêng": "306", "iêp": "307", "iêt": "308", "iêu": "309",
    "im": "310", "in": "311", "inh": "312", "ip": "313", "it": "314", "iu": "315",
    # O (400-435)
    "o": "400", "oa": "401", "oac": "402", "oach": "403", "oai": "404", "oam": "405",
    "oan": "406", "oang": "407", "oanh": "408", "oao": "409", "oap": "410", "oat": "411", "oay": "412",
    "oăc": "413", "oăm": "414", "oăn": "415", "oăng": "416", "oăt": "418",
    "oe": "419", "oec": "421", "oem": "422", "oen": "423", "oeng": "424",
    "oeo": "425", "oep": "426", "oet": "427",
    "oi": "428", "om": "429", "on": "430", "ong": "431", "ooc": "432", "oong": "433", "op": "434", "ot": "435",
    # Ô (450-458)
    "ô": "450", "ôc": "451", "ôi": "452", "ôm": "453", "ôn": "454", "ông": "455",
    "ôông": "456", "ôp": "457", "ôt": "458",
    # Ơ (460-467)
    "ơ": "460", "ơc": "461", "ơi": "462", "ơm": "463", "ơn": "464", "ơng": "465", "ơp": "466", "ơt": "467",
    # U (500-533)
    "u": "500", "ua": "501", "uân": "502", "uâng": "503", "uât": "504", "uây": "505",
    "uc": "506", "uê": "507", "uêch": "508", "uênh": "509", "ui": "510", "um": "511",
    "un": "512", "ung": "513", "uôc": "514", "uôi": "515", "uôm": "516", "uôn": "517",
    "uông": "518", "uôt": "519", "uơ": "520", "up": "521", "ut": "522", "uy": "523",
    "uya": "525", "uyêch": "526", "uyên": "527", "uyêt": "528", "uym": "529",
    "uyn": "530", "uynh": "531", "uyp": "532", "uyt": "533",
    # Ư (550-566)
    "ư": "550", "ưa": "551", "ưc": "552", "ưi": "553", "ưm": "554", "ưn": "555",
    "ưng": "556", "ươc": "557", "ươi": "558", "ươm": "559", "ươn": "560", "ương": "561",
    "ươp": "562", "ươt": "563", "ươu": "564", "ưt": "565", "ưu": "566",
    # Y (600-610)
    "y": "600", "ych": "601", "yêm": "602", "yên": "603", "yêng": "604",
    "yêt": "605", "yêu": "606", "ym": "607", "yn": "608", "ynh": "609", "yp": "610",
}
_SORTED_RIMES = sorted(_VN_RIME_CODES.keys())


def _strip_tone_only(s: str) -> str:
    """Chỉ bỏ 5 dấu thanh (sắc, huyền, hỏi, ngã, nặng), giữ nguyên mũ/móc (ă, â, ê, ô, ơ, ư) và đ."""
    nfd = unicodedata.normalize("NFD", str(s or "").lower())
    out = [ch for ch in nfd if ch not in ("\u0300", "\u0301", "\u0303", "\u0309", "\u0323")]
    return unicodedata.normalize("NFC", "".join(out))


def _lookup_rime_code(rime: str) -> str:
    r = _strip_tone_only(rime)
    if r in _VN_RIME_CODES:
        return _VN_RIME_CODES[r]
    # Quy tắc trang 102: nếu vần không có trong bảng thì lấy vần ngay liền trên
    prev_code = "100"
    for k in _SORTED_RIMES:
        if k <= r:
            prev_code = _VN_RIME_CODES[k]
        else:
            break
    return prev_code


def _encode_first_syllable(word: str) -> str:
    """Mã hóa tiếng đầu tiên thành <Phụ âm đầu / Nguyên âm đầu><3 chữ số vần> (trang 101-102)."""
    w = _strip_tone_only(re.sub(r"[^a-zA-ZÀ-ỹĐđ]", "", str(word or "")))
    if not w:
        return ""

    # Quy tắc 3 (trang 102): vần thuần (không có phụ âm đầu), vd: An -> A105, Ân -> Â121, Uyên -> U527, Yên -> Y603
    if w in _VN_RIME_CODES:
        return w[0].upper() + _VN_RIME_CODES[w]

    # Tách phụ âm đầu (Ưu tiên GI / QU theo Quy tắc 4)
    onset = ""
    rime = w
    if w.startswith("gi"):
        onset = "g"
        rest = w[2:]
        # Quy tắc 4 (bảng phụ âm chỉ có G, không có GI): Gi + i -> G300; gin/gìn/gình/gìp/gìt -> G310..314
        if not rest:
            return "G300"
        if rest in ("m", "n", "nh", "p", "t"):
            return "G" + _lookup_rime_code("i" + rest)
        rime = rest
    elif w.startswith("qu"):
        onset = "qu"
        rest = w[2:]
        if not rest:
            return "QU500"
        # Quy tắc 4: Quít -> QU314 (i+t), Quyên -> QU603 (yên)
        rime = rest
    else:
        for cand in _VN_ONSETS:
            if w.startswith(cand) and len(w) > len(cand):
                onset = cand
                rime = w[len(cand):]
                break
        if not onset:
            # Bắt đầu bằng nguyên âm không nằm chính xác trong bảng -> lấy chữ cái đầu + vần liền trên
            return w[0].upper() + _lookup_rime_code(w)

    return onset.upper() + _lookup_rime_code(rime)


def vn_cutter_code(text: str, mode: str = "title") -> str:
    """
    Tạo Ký hiệu Tác giả / Tên sách chuẩn Thư viện Việt Nam (Bảng Kí Hiệu Tác Giả, trang 98-103):
      - mode="author": Quy tắc 6/7/10 — <Ký hiệu tiếng 1><Chữ cái đầu TÊN/từ cuối IN HOA> (vd: Phạm Hùng -> PH104H, Nguyễn Đình Thi -> NG527T).
      - mode="title" / "org": Quy tắc 11/13 — <Ký hiệu tiếng 1><Chữ cái đầu tiếng 2 viết thường> (vd: Đại số 10 -> Đ103s, Viện chăn nuôi -> V305c).
      - Quy tắc 12: Tên viết tắt (C, CB, Đ.X, N.K.H) -> <Chữ 1>000<Chữ 2 nếu có>.
    """
    raw = " ".join(str(text or "").split()).strip()
    if not raw:
        return ""
    # Quy tắc 10: nhiều tác giả cách nhau bằng ',' hoặc ';' -> lấy tác giả đầu tiên
    if mode == "author":
        raw = re.split(r"[;,]", raw)[0].strip()

    # Quy tắc 12: kiểm tra tên viết tắt dạng "C", "CB", "Đ.X", "N.K.H"
    compact_dots = raw.replace(" ", "")
    if re.fullmatch(r"[A-Za-zĐđ](?:\.[A-Za-zĐđ])+\.?", compact_dots):
        letters = [ch.upper() for ch in compact_dots if ch.isalpha()]
        return f"{letters[0]}000{letters[1]}" if len(letters) >= 2 else f"{letters[0]}000"
    if len(raw) <= 3 and raw.isalpha() and raw.isupper():
        return f"{raw[0]}000{raw[1]}" if len(raw) >= 2 else f"{raw[0]}000"

    # Tách các từ chữ cái (bỏ dấu câu & số như "10", ":", "-")
    words = [w for w in re.findall(r"[A-Za-zÀ-ỹĐđ]+", raw) if w]
    if not words:
        return ""

    head_code = _encode_first_syllable(words[0])
    if not head_code:
        return ""
    if len(words) == 1:
        return head_code

    target_word = words[-1] if mode == "author" else words[1]
    tail_lead = _strip_tone_only(target_word[0])
    if tail_lead == "đ":
        tail = "Đ" if mode == "author" else "đ"
    else:
        tail_ascii = _strip_accents(tail_lead)
        tail = tail_ascii.upper() if mode == "author" else tail_ascii.lower()
    return f"{head_code}{tail}"


BOOK_SIZE_CLASSES: tuple[dict, ...] = (
    {"code": "A", "label": "Cỡ A (Nhỏ, ≤16 cm)", "max_height_cm": 16.0},
    {"code": "B", "label": "Cỡ B (Trung bình, 16–21 cm)", "max_height_cm": 21.0},
    {"code": "C", "label": "Cỡ C (Tiêu chuẩn, 21–27 cm)", "max_height_cm": 27.0},
    {"code": "D", "label": "Cỡ D (Lớn, 27–35 cm)", "max_height_cm": 35.0},
    {"code": "E", "label": "Cỡ E (Khổ đại, >35 cm)", "max_height_cm": 999.0},
)


def classify_book_size(size_cm: str) -> dict:
    """Phân loại kích thước sách theo chiều cao (A/B/C/D/E) từ chuỗi như '19 x 27 cm' hoặc '24 cm'."""
    raw = str(size_cm or "").strip()
    if not raw:
        return {"code": "", "label": "", "height_cm": None, "width_cm": None}
    nums = []
    for tok in re.findall(r"\d+(?:[.,]\d+)?", raw):
        try:
            nums.append(float(tok.replace(",", ".")))
        except ValueError:
            _LOG.debug("Bỏ qua lỗi (%s:357)", __name__, exc_info=True)
    if not nums:
        return {"code": "", "label": "", "height_cm": None, "width_cm": None}
    if len(nums) >= 2:
        width_cm = min(nums[0], nums[1])
        height_cm = max(nums[0], nums[1])
    else:
        width_cm = None
        height_cm = nums[0]
    for item in BOOK_SIZE_CLASSES:
        if height_cm <= item["max_height_cm"]:
            return {
                "code": item["code"],
                "label": item["label"],
                "height_cm": height_cm,
                "width_cm": width_cm,
            }
    return {"code": "E", "label": BOOK_SIZE_CLASSES[-1]["label"], "height_cm": height_cm, "width_cm": width_cm}


_AUTHOR_TITLE_PREFIX_RE = re.compile(
    r"^(?:(?:GS|PGS|TSKH|TS|ThS|CN|KS|Nhà giáo|NGND|NGƯT)\.?\s*)+",
    re.IGNORECASE,
)
_AUTHOR_ROLE_PREFIX_RE = re.compile(
    r"^(?:Tổng\s*Chủ\s*biên|Đồng\s*Chủ\s*biên|Chủ\s*biên|Biên\s*soạn|Tác\s*giả(?:\s*chính)?)\s*[:：\-]?\s*",
    re.IGNORECASE,
)


def _clean_single_author_name(entry: str) -> str:
    s = " ".join(str(entry or "").split()).strip()
    if not s:
        return ""
    s = re.sub(r"\([^)]*\)", "", s).strip(" ,;.-:")
    s = _AUTHOR_ROLE_PREFIX_RE.sub("", s).strip(" ,;.-:")
    s = _AUTHOR_TITLE_PREFIX_RE.sub("", s).strip(" ,;.-:")
    return " ".join(s.split())


_VN_SPECIFIC_CHARS = frozenset("ăâđêôơưàáảãạằắẳẵặầấẩẫậèéẻẽẹềếểễệìíỉĩịòóỏõọồốổỗộờớởỡợùúủũụừứửữựỳýỷỹỵ")


def normalize_vn_author_name(name: str, hint_author: str = "") -> str:
    """
    Khôi phục trật tự tên tác giả Việt Nam bị đảo từ API/biên mục (vd: 'Hoàng, Văn Vân',
    'Vân, Hoàng Văn', 'Văn Vân Hoàng' -> 'Hoàng Văn Vân') và dạng 'Last, First' ('Coelho, Paulo'),
    nhưng giữ nguyên danh sách nhiều tác giả và không đảo nhầm tên nước ngoài hay tên VN hợp lệ.
    """
    raw = str(name or "").strip()
    if not raw:
        return ""

    # 1) Dạng 1 dấu phẩy: 'left, right' với left chỉ có 1 từ
    if (
        ";" not in raw
        and "\n" not in raw
        and "(" not in raw
        and raw.count(",") == 1
        and not _AUTHOR_ROLE_PREFIX_RE.search(raw)
    ):
        left, right = [" ".join(x.split()) for x in raw.split(",", 1)]
        if left and right and len(left.split()) == 1:
            left_n = _norm(left)
            right_parts_n = _norm(right).split()
            if (
                len(right.split()) >= 2
                and right_parts_n
                and right_parts_n[0] in _STRICT_VN_FAMILY_SURNAMES
                and left_n not in _STRICT_VN_FAMILY_SURNAMES
            ):
                return f"{right} {left}"
            if left_n in _VN_SURNAMES:
                return f"{left} {right}"
            if right_parts_n and right_parts_n[0] in _VN_SURNAMES:
                return f"{right} {left}"
            if 1 <= len(right.split()) <= 2 and not any(ch in _VN_SPECIFIC_CHARS for ch in raw.lower()):
                return f"{right} {left}"
        return " ".join(raw.split()).strip()

    if "," in raw or ";" in raw or "\n" in raw or "(" in raw:
        return raw if "\n" in raw else " ".join(raw.split()).strip()

    s = " ".join(raw.split()).strip()
    parts = s.split()
    norm_parts = _norm(s).split()
    if len(parts) < 3 or len(norm_parts) != len(parts):
        return s

    # 2a) Anagram so với hint_author (khôi phục cả thứ tự và dấu tiếng Việt)
    hint_clean = " ".join(str(hint_author or "").split()).strip()
    if hint_clean:
        hint_norm_parts = _norm(hint_clean).split()
        if (
            len(hint_norm_parts) == len(norm_parts)
            and sorted(norm_parts) == sorted(hint_norm_parts)
            and norm_parts != hint_norm_parts
        ):
            return hint_clean

    # 2b) Heuristic chặt chẽ: token đầu là tên đệm VN (không phải họ chặt), token cuối là họ VN chặt
    _nfd = unicodedata.normalize("NFD", s.lower())
    has_vn_diacritic = any(c in "ăâđêôơư" for c in s.lower()) or any(
        c in "\u0306\u0309\u0323\u031b" for c in _nfd
    )
    all_short_vn_alpha = all(p.isalpha() and len(p) <= 7 for p in parts)
    if (
        (has_vn_diacritic or all_short_vn_alpha)
        and norm_parts[-1] in _STRICT_VN_FAMILY_SURNAMES
        and norm_parts[0] in _VN_MIDDLE_TOKENS
        and norm_parts[0] not in _STRICT_VN_FAMILY_SURNAMES
    ):
        return " ".join([parts[-1]] + parts[:-1])

    return s


def extract_primary_author(raw_author: str, raw_co_authors: str = "") -> tuple[str, str]:
    """
    Tách đúng 1 tên Tác giả chính (ưu tiên Tổng Chủ biên -> Chủ biên -> tác giả đầu tiên),
    loại bỏ chức danh/ngoặc đơn và đẩy toàn bộ đồng tác giả còn lại sang Đồng tác giả.
    Hỗ trợ dạng AACR2 'Họ, Tên' (vd: 'Coelho, Paulo', 'Hoàng, Văn Vân', 'Vân, Hoàng Văn').
    """
    raw_a = str(raw_author or "").strip()
    # Chuẩn hóa dạng đảo 1 dấu phẩy trước khi tách danh sách nhiều tác giả
    if (
        raw_a
        and ";" not in raw_a
        and "\n" not in raw_a
        and raw_a.count(",") == 1
        and "(" not in raw_a
        and not _AUTHOR_ROLE_PREFIX_RE.search(raw_a)
    ):
        norm_single = normalize_vn_author_name(raw_a)
        if "," not in norm_single:
            a_parts = [norm_single]
        else:
            a_parts = [p.strip() for p in re.split(r"[,;\n]+", raw_a) if p.strip()]
    else:
        a_parts = [p.strip() for p in re.split(r"[,;\n]+", raw_a) if p.strip()]
    c_parts = [p.strip() for p in re.split(r"[,;\n]+", str(raw_co_authors or "")) if p.strip()]
    all_parts = a_parts + c_parts
    if not all_parts:
        return "", ""

    chosen_idx = 0
    found_tcb = next((i for i, p in enumerate(all_parts) if "tổng chủ biên" in p.lower()), None)
    if found_tcb is not None:
        chosen_idx = found_tcb
    else:
        found_cb = next((i for i, p in enumerate(all_parts) if "chủ biên" in p.lower()), None)
        if found_cb is not None:
            chosen_idx = found_cb

    primary = normalize_vn_author_name(_clean_single_author_name(all_parts[chosen_idx]))
    if not primary:
        for i, p in enumerate(all_parts):
            cand = normalize_vn_author_name(_clean_single_author_name(p))
            if cand:
                primary = cand
                chosen_idx = i
                break
    if not primary:
        return "", ""

    seen = {primary.lower()}
    co_list: list[str] = []
    for i, p in enumerate(all_parts):
        if i == chosen_idx:
            continue
        cleaned = normalize_vn_author_name(_clean_single_author_name(p))
        if cleaned and cleaned.lower() not in seen:
            seen.add(cleaned.lower())
            co_list.append(cleaned)
    return primary, "; ".join(co_list)


def format_aacr2_author(author: str) -> dict:
    """
    Chuẩn hóa tên tác giả theo AACR2 & Bảng Kí Hiệu Tác Giả Việt Nam (trang 98-103):
      - Tác giả Việt Nam: giữ nguyên trật tự tự nhiên, `is_foreign=False`, mã hóa chuẩn VN (`PH104H`, `NG527Đ`).
      - Tác giả nước ngoài: đảo Họ ra trước (`Paulo Coelho` -> `Coelho, Paulo`), `is_foreign=True`.
    """
    raw = " ".join(str(author or "").split()).strip()
    if not raw:
        return {"raw": "", "formatted": "", "is_foreign": False, "cutter": ""}

    # Chỉ nhận ký tự đặc thù tiếng Việt (ăâđêôơư và dấu thanh/móc VN), tránh nhầm 'Saint-Exupéry'/'José' là tác giả VN
    _nfd = unicodedata.normalize("NFD", raw.lower())
    has_vn_diacritic = any(c in "ăâđêôơư" for c in raw.lower()) or any(c in "\u0306\u0309\u0323\u031b" for c in _nfd)
    first_tok = _norm(raw).split()[0] if _norm(raw).split() else ""
    is_vn = has_vn_diacritic or (first_tok in _VN_SURNAMES)

    if is_vn:
        return {"raw": raw, "formatted": raw, "is_foreign": False, "cutter": vn_cutter_code(raw, mode="author")}

    # Tác giả nước ngoài: đảo phần Họ (từ cuối cùng) lên trước dấu phẩy nếu chưa có dấu phẩy
    if "," in raw:
        formatted = raw
        surname = raw.split(",", 1)[0].strip()
    else:
        parts = raw.split()
        if len(parts) >= 2:
            surname = parts[-1]
            given = " ".join(parts[:-1])
            formatted = f"{surname}, {given}"
        else:
            surname = raw
            formatted = raw
    cutter = vn_cutter_code(surname, mode="author")
    return {"raw": raw, "formatted": formatted, "is_foreign": True, "cutter": cutter}


def format_isbd_card(slims_record: dict, isbn: str = "") -> str:
    """Tạo phiếu mô tả thư mục chuẩn dấu phân cách ISBD / AACR2 từ dữ liệu thực đã quét."""
    r = slims_record if isinstance(slims_record, dict) else {}
    title = str(r.get("Nhan đề (Tên sách)") or "").strip()
    if not title:
        return ""
    subtitle = str(r.get("Mô tả bổ sung (Phụ đề)") or "").strip()
    vol = str(r.get("Tập") or "").strip()
    vol_name = str(r.get("Tên Tập") or "").strip()
    author = str(r.get("Tác giả chính") or "").strip()
    co_auth = str(r.get("Đồng tác giả") or "").strip()
    translator = str(r.get("Dịch giả") or "").strip()
    edition = str(r.get("Lần X. bản") or "").strip()
    place = str(r.get("Nơi XB") or "").strip()
    pub = str(r.get("Nhà XB") or "").strip()
    year = str(r.get("Năm XB") or "").strip()
    pages = str(r.get("Số trang") or "").strip()
    size = str(r.get("Khổ cỡ (cm)") or "").strip()
    series = str(r.get("Tùng Thư") or "").strip()
    note1 = str(r.get("Phụ chú 1") or "").strip()
    ddc = str(r.get("Mã P.Loại") or "").strip()

    head = title
    if vol:
        head += f". {vol}"
    if vol_name:
        head += f", {vol_name}"
    if subtitle:
        head += f" : {subtitle}"

    resp_parts = []
    if author:
        resp_parts.append(author)
    if co_auth:
        resp_parts.append(co_auth)
    if translator:
        resp_parts.append(f"{translator} dịch")
    if resp_parts:
        head += f" / {'; '.join(resp_parts)}"

    segments = [head]
    if edition:
        segments.append(f"Lần XB {edition}")

    pub_seg = ""
    if place and pub:
        pub_seg = f"{place} : {pub}"
    elif pub:
        pub_seg = pub
    elif place:
        pub_seg = place
    if year:
        pub_seg = f"{pub_seg}, {year}" if pub_seg else year
    if pub_seg:
        segments.append(pub_seg)

    phys = []
    if pages:
        phys.append(f"{pages} tr." if not str(pages).endswith("tr.") else str(pages))
    if size:
        phys.append(f"{size} cm" if not str(size).endswith("cm") else str(size))
    if phys:
        segments.append(" ; ".join(phys))

    if series:
        segments.append(f"({series})")
    if note1:
        segments.append(note1)
    if isbn:
        segments.append(f"ISBN {isbn}")
    if ddc:
        segments.append(f"DDC {ddc}")

    return ". - ".join(segments) + "."


def build_marc21_text(
    slims_record: dict,
    isbn: str = "",
    bbk_code: str = "",
    row_19_id: str = "",
) -> str:
    """Xuất 1 biểu ghi chuẩn MARC21 dạng văn bản (.mrk) tương thích SLiMS / Koha."""
    r = slims_record if isinstance(slims_record, dict) else {}
    title = str(r.get("Nhan đề (Tên sách)") or "").strip()
    subtitle = str(r.get("Mô tả bổ sung (Phụ đề)") or "").strip()
    author = str(r.get("Tác giả chính") or "").strip()
    co_auth = str(r.get("Đồng tác giả") or "").strip()
    edition = str(r.get("Lần X. bản") or "").strip()
    place = str(r.get("Nơi XB") or "").strip()
    pub = str(r.get("Nhà XB") or "").strip()
    year = str(r.get("Năm XB") or "").strip()
    pages = str(r.get("Số trang") or "").strip()
    size = str(r.get("Khổ cỡ (cm)") or "").strip()
    series = str(r.get("Tùng Thư") or "").strip()
    note1 = str(r.get("Phụ chú 1") or "").strip()
    ddc = str(r.get("Mã P.Loại") or "").strip()
    cutter = str(r.get("Mã hóa tên sách") or "").strip()
    dkcb = str(r.get("Mã ĐKCB") or "").strip()
    price = str(r.get("Giá Bìa") or "").strip()

    def _msafe(val: str) -> str:
        return str(val or "").replace("$", " ").replace("\r", " ").replace("\n", " ").strip()

    lines = ["=LDR  00000nam a2200000Ia 4500"]
    if isbn or price:
        f020 = "=020  \\\\"
        if isbn:
            f020 += f"$a{_msafe(isbn)}"
        if price:
            f020 += f"$c{_msafe(price)} VND"
        lines.append(f020)
    if ddc:
        lines.append(f"=082  04$a{_msafe(ddc)}$223")
    if bbk_code:
        lines.append(f"=084  \\\\$a{_msafe(bbk_code)}$2bbk")

    if author:
        a_info = format_aacr2_author(author)
        ind1 = "1" if a_info["is_foreign"] else "0"
        lines.append(f"=100  {ind1}\\$a{_msafe(a_info['formatted'])}")

    ind1_245 = "1" if author else "0"
    f245 = f"=245  {ind1_245}0$a{_msafe(title)}"
    if subtitle:
        f245 += f"$b{_msafe(subtitle)}"
    if author or co_auth:
        resp = "; ".join(_msafe(x) for x in (author, co_auth) if x)
        f245 += f"$c{resp}"
    lines.append(f245)

    if edition:
        lines.append(f"=250  \\\\$a{_msafe(edition)}")
    if place or pub or year:
        f264 = "=264  \\1"
        if place:
            f264 += f"$a{_msafe(place)}"
        if pub:
            f264 += f"$b{_msafe(pub)}"
        if year:
            f264 += f"$c{_msafe(year)}"
        lines.append(f264)
    if pages or size:
        f300 = "=300  \\\\"
        if pages:
            f300 += f"$a{_msafe(pages)} tr."
        if size:
            f300 += f"$c{_msafe(size)} cm"
        lines.append(f300)
    if series:
        lines.append(f"=490  0\\$a{_msafe(series)}")
    if note1:
        lines.append(f"=500  \\\\$a{_msafe(note1)}")
    if co_auth and author:
        for _ca in re.split(r"[;\n]+", str(co_auth)):
            _ca_s = _msafe(_ca)
            if _ca_s:
                _ca_info = format_aacr2_author(_ca_s)
                _ind1_700 = "1" if _ca_info["is_foreign"] else "0"
                lines.append(f"=700  {_ind1_700}\\$a{_msafe(_ca_info['formatted'])}")
    if ddc or cutter or dkcb or row_19_id:
        f852 = "=852  \\\\"
        if row_19_id:
            f852 += f"$b{_msafe(row_19_id)}"
        if ddc:
            f852 += f"$h{_msafe(ddc)}"
        if cutter:
            f852 += f"$i{_msafe(cutter)}"
        if dkcb:
            f852 += f"$p{_msafe(dkcb)}"
        lines.append(f852)

    return "\n".join(lines)


def export_marc21_bytes(biblio_rows: list[dict]) -> bytes:
    """Xuất toàn bộ danh sách biểu ghi SLiMS sang định dạng MARC21 text (.mrk) UTF-8."""
    records = []
    for row in (biblio_rows or []):
        title = str(row.get("Nhan đề (Tên sách)") or "").strip()
        if not title:
            continue
        ddc = str(row.get("Mã P.Loại") or "").strip()
        r19 = classify_19_rows(
            title,
            ddc=ddc,
            author=str(row.get("Tác giả chính") or ""),
        )
        records.append(
            build_marc21_text(
                row,
                isbn=str(row.get("ISBN") or row.get("Mã Thư Mục") or ""),
                bbk_code=r19["bbk_code"],
                row_19_id=r19["row_id"],
            )
        )
    return ("\n\n".join(records) + ("\n" if records else "")).encode("utf-8")


def infer_school_year(date_str: str = "", so_so_dktq: str = "", publish_year: str = "") -> tuple[str, str]:
    """
    Suy ra (Năm nhập, Năm học) từ Ngày chứng từ (DD/MM/YYYY hoặc YYYY-MM-DD),
    Số sổ ĐKTQ (vd: 01/NH26-27) hoặc Năm XB.
    """
    d_str = str(date_str or "").strip()
    m_dmy = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", d_str)
    if m_dmy:
        month = int(m_dmy.group(2))
        year = int(m_dmy.group(3))
        yy = year % 100
        sch = f"NH{yy:02d}-{(yy + 1) % 100:02d}" if month >= 8 else f"NH{(yy - 1) % 100:02d}-{yy:02d}"
        return str(year), sch

    m_ymd = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", d_str)
    if m_ymd:
        year = int(m_ymd.group(1))
        month = int(m_ymd.group(2))
        yy = year % 100
        sch = f"NH{yy:02d}-{(yy + 1) % 100:02d}" if month >= 8 else f"NH{(yy - 1) % 100:02d}-{yy:02d}"
        return str(year), sch

    m_nh = re.search(r"NH\s*(\d{2})\s*[-/]\s*(\d{2})", str(so_so_dktq or ""), flags=re.I)
    if m_nh:
        y1 = int(m_nh.group(1))
        y2 = int(m_nh.group(2))
        return f"20{y1:02d}", f"NH{y1:02d}-{y2:02d}"

    m_py = re.search(r"\b(19\d{2}|20\d{2})\b", str(publish_year or ""))
    if m_py:
        yr = m_py.group(1)
        return yr, ""
    return "", ""


def build_yearly_19_row_report(biblio_rows: list[dict]) -> dict:
    """
    Tổng hợp sách nhập về theo Năm / Năm học (Sổ ĐKTQ) và phân bổ theo 19 dãy chuẩn thư viện.
    """
    by_year_map: dict[tuple[str, str], dict[str, Any]] = {}
    row_totals = {
        r["row_id"]: {
            "row_no": r["row_no"],
            "row_id": r["row_id"],
            "bbk_code": r["bbk_code"],
            "name": r["name"],
            "titles_count": 0,
            "copies_count": 0,
            "total_amount_vnd": 0,
        }
        for r in STANDARD_19_ROWS
    }
    tot_titles = 0
    tot_copies = 0
    tot_amount = 0

    for row in (biblio_rows or []):
        title = str(row.get("Nhan đề (Tên sách)") or "").strip()
        if not title:
            continue
        ddc = str(row.get("Mã P.Loại") or "").strip()
        r19 = classify_19_rows(title, ddc=ddc)
        rid = r19["row_id"]

        try:
            copies = int(row.get("Số bản") or 1)
        except (TypeError, ValueError):
            copies = 1
        try:
            price = int(float(row.get("Giá Bìa") or 0))
        except (TypeError, ValueError):
            price = 0
        amount = copies * price

        imp_yr, sch_yr = infer_school_year(
            date_str=str(row.get("Ngày Chứng từ") or ""),
            so_so_dktq=str(row.get("Số sổ ĐKTQ") or ""),
            publish_year=str(row.get("Năm XB") or ""),
        )
        yr_key = (imp_yr or "Chưa rõ năm", sch_yr or "Chưa rõ năm học")
        if yr_key not in by_year_map:
            by_year_map[yr_key] = {
                "import_year": yr_key[0],
                "school_year": yr_key[1],
                "titles_count": 0,
                "copies_count": 0,
                "total_amount_vnd": 0,
                "rows_breakdown": {r["row_id"]: 0 for r in STANDARD_19_ROWS},
            }

        yb = by_year_map[yr_key]
        yb["titles_count"] += 1
        yb["copies_count"] += copies
        yb["total_amount_vnd"] += amount
        yb["rows_breakdown"][rid] = yb["rows_breakdown"].get(rid, 0) + copies

        rt = row_totals[rid]
        rt["titles_count"] += 1
        rt["copies_count"] += copies
        rt["total_amount_vnd"] += amount

        tot_titles += 1
        tot_copies += copies
        tot_amount += amount

    by_year = sorted(by_year_map.values(), key=lambda x: (x["import_year"], x["school_year"]), reverse=True)
    return {
        "by_year": by_year,
        "by_19_rows": list(row_totals.values()),
        "totals": {
            "titles_count": tot_titles,
            "copies_count": tot_copies,
            "total_amount_vnd": tot_amount,
        },
    }
