#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
slims_exporter.py - Xuất dữ liệu biên mục & Đăng ký cá biệt (ĐKCB) chuẩn phần mềm SLiMS
cho Hệ thống Phân loại Sách AI (BookSort AI).

Hỗ trợ:
  1. Dữ liệu Hóa đơn GTGT số DEMO0001 (Ký hiệu 1C26TDN, ngày 24/10/2026 - DEIDCO -> Trường THPT Demo):
     52 đầu sách, 1.153 bản (GK00001 .. GK01153), tổng giá trị 17.403.000 đ.
  2. Đối chiếu tự động sách quét từ BookSortAI (LibraryDB: books + scans) với hóa đơn để làm giàu
     Giá Bìa, Số Chứng từ, Ngày Chứng từ, Nhà C. cấp, Mã hàng và Mã phân loại DDC.
  3. Xuất Excel (.xlsx - 2 sheet: Bien_Muc_SLiMS & Danh_Sach_DKCB) và CSV chuẩn UTF-8-BOM
     có chống chèn công thức Excel (formula injection).
  4. Phân tích động các hóa đơn PDF DEIDCO/VNPT tải lên qua pypdf.
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
from functools import lru_cache
import unicodedata
from typing import Any, Iterable
import logging

from booksort.library.dkcb_utils import (
    collect_dkcb_codes,
    format_dkcb_code as _format_dkcb,
    format_dkcb_segments,
    parse_dkcb_code,
)

_LOG = logging.getLogger(__name__)

SLIMS_BIBLIO_HEADERS = [
    "Mã ĐKCB",
    "Mã Đoạn",
    "Nhan đề (Tên sách)",
    "Nhan đề song song",
    "Mã hóa tên sách",
    "Mô tả bổ sung (Phụ đề)",
    "Tập",
    "Tên Tập",
    "Tác giả chính",
    "Đồng tác giả",
    "Ký hiệu TG (nước ngoài)",
    "Mã hóa T.Giả",
    "Dịch giả",
    "Lần X. bản",
    "Chi tiết lần XB",
    "Năm XB",
    "Nơi XB",
    "Nhà XB",
    "Số trang",
    "Minh họa",
    "Khổ cỡ (cm)",
    "Tài liệu kèm theo",
    "Tùng Thư",
    "Phụ chú 1",
    "Phụ chú 2",
    "Mã P.Loại",
    "Mã Thư Mục",
    "Giá Bìa",
    "Số sổ ĐKTQ",
    "Số Chứng từ",
    "Ngày Chứng từ",
    "Nhà C. cấp",
    "Nguồn C. cấp",
    "Số bản",
    "Sách Đọc Tại Chỗ",
    "Sách Trưng Bày",
    "Tác Giả Ngoại",
]

SLIMS_DKCB_HEADERS = [
    "Số ĐKCB",
    "Tên Sách",
    "Tập",
    "Tên Tập",
    "Tác Giả",
    "Nhà XB",
    "Mã hàng",
    "Mã P.Loại",
    "Giá Bìa",
    "Số Chứng từ",
    "Ngày Chứng từ",
]

# Bộ dữ liệu DEMO đã ẩn danh trường/hóa đơn; giữ tên biến cũ để tương thích test.
INVOICE_00013695_HEADER = {
    "invoice_no": "DEMO0001",
    "invoice_serial": "1C26TDN",
    "invoice_date": "24/10/2026",
    "supplier": "Công ty Cổ phần Đầu tư và Phát triển Giáo dục Đà Nẵng (DEIDCO)",
    "buyer": "Trường THPT Demo",
    "supply_source": "Kinh phí",
    "dkcb_prefix": "GK",
    "total_qty": 1153,
    "total_amount": 17403000,
}

# 52 đầu sách trích chính xác từ Hóa đơn GTGT số DEMO0001 (trang 1–4)
INVOICE_00013695_ITEMS = [
    # Trang 1 (STT 1-15)
    {"stt": 1,  "raw_title": "Toán 10 tập 1 (Kết nối tri thức với cuộc sống)", "code": "G1HHXT001h26", "unit": "Bản", "qty": 2,   "price": 12800, "amount": 25600},
    {"stt": 2,  "raw_title": "Toán 10 tập 2 (Kết nối tri thức với cuộc sống)", "code": "G1HHXT002h26", "unit": "Bản", "qty": 9,   "price": 12400, "amount": 111600},
    {"stt": 3,  "raw_title": "Ngữ văn 10 tập 1 (Kết nối tri thức với cuộc sống)", "code": "G1HHXV001h26", "unit": "Bản", "qty": 21,  "price": 20200, "amount": 424200},
    {"stt": 4,  "raw_title": "Ngữ văn 10 tập 2 (Kết nối tri thức với cuộc sống)", "code": "G1HHXV002h26", "unit": "Bản", "qty": 11,  "price": 16500, "amount": 181500},
    {"stt": 5,  "raw_title": "Giáo dục thể chất 10 - Bóng rổ (Kết nối tri thức với cuộc sống)", "code": "G2HHXE001m25", "unit": "Bản", "qty": 5,   "price": 10000, "amount": 50000},
    {"stt": 6,  "raw_title": "Giáo dục thể chất 10 - Cầu lông (Kết nối tri thức với cuộc sống)", "code": "G1HHXE001H24*", "unit": "Bản", "qty": 11,  "price": 12100, "amount": 133100},
    {"stt": 7,  "raw_title": "Giáo dục quốc phòng và an ninh 10", "code": "G3HHXP001a26", "unit": "Bản", "qty": 114, "price": 11400, "amount": 1299600},
    {"stt": 8,  "raw_title": "Vật lí 10 (Kết nối tri thức với cuộc sống)", "code": "G1HHXL001h26", "unit": "Bản", "qty": 26,  "price": 17100, "amount": 444600},
    {"stt": 9,  "raw_title": "Hóa học 10 (Kết nối tri thức với cuộc sống)", "code": "G1HHXH001h26", "unit": "Bản", "qty": 9,   "price": 14900, "amount": 134100},
    {"stt": 10, "raw_title": "Sinh học 10 (Kết nối tri thức với cuộc sống)", "code": "G1HHXB001h26", "unit": "bản", "qty": 23,  "price": 19600, "amount": 450800},
    {"stt": 11, "raw_title": "Lịch sử 10 (Kết nối tri thức với cuộc sống)", "code": "G1HHXS003h26", "unit": "Bản", "qty": 63,  "price": 13900, "amount": 875700},
    {"stt": 12, "raw_title": "Địa lí 10 (Kết nối tri thức với cuộc sống)", "code": "G1HHXD001h26", "unit": "Bản", "qty": 20,  "price": 14500, "amount": 290000},
    {"stt": 13, "raw_title": "Giáo dục Kinh tế và pháp luật 10 (Kết nối tri thức với cuộc sống)", "code": "G1HHXY001h26", "unit": "Bản", "qty": 156, "price": 19200, "amount": 2995200},
    {"stt": 14, "raw_title": "Công nghệ 10 - Thiết kế và Công nghệ (Kết nối tri thức với cuộc sống)", "code": "G1HHXC001h26", "unit": "Bản", "qty": 58,  "price": 18100, "amount": 1049800},
    {"stt": 15, "raw_title": "Công nghệ 10 - Công nghệ trồng trọt (Kết nối tri thức với cuộc sống)", "code": "G1HHXC003h26", "unit": "bản", "qty": 18,  "price": 19700, "amount": 354600},
    # Trang 2 (STT 16-30)
    {"stt": 16, "raw_title": "Tiếng Anh 10 - Global Success - Sách học sinh", "code": "G3HHXA001a26", "unit": "bản", "qty": 5,   "price": 31300, "amount": 156500},
    {"stt": 17, "raw_title": "Chuyên đề học tập Toán 10 (Kết nối tri thức với cuộc sống)", "code": "G1HHXT003h26", "unit": "Bản", "qty": 70,  "price": 7600,  "amount": 532000},
    {"stt": 18, "raw_title": "Chuyên đề học tập Ngữ văn 10 (Kết nối tri thức với cuộc sống)", "code": "G1HHXV003h26", "unit": "Bản", "qty": 22,  "price": 12900, "amount": 283800},
    {"stt": 19, "raw_title": "Chuyên đề học tập Vật lí 10 (Kết nối tri thức với cuộc sống)", "code": "G1HHXL002h26", "unit": "Bản", "qty": 43,  "price": 9500,  "amount": 408500},
    {"stt": 20, "raw_title": "Chuyên đề học tập Hóa học 10 (Kết nối tri thức với cuộc sống)", "code": "G1HHXH002h26", "unit": "Bản", "qty": 18,  "price": 9100,  "amount": 163800},
    {"stt": 21, "raw_title": "Chuyên đề học tập Sinh học 10 (Kết nối tri thức với cuộc sống)", "code": "G1HHXB002h24*", "unit": "Bản", "qty": 34,  "price": 10800, "amount": 367200},
    {"stt": 22, "raw_title": "Toán 11, tập một (Kết nối tri thức với cuộc sống)", "code": "G1HHYT001h26", "unit": "Bản", "qty": 1,   "price": 16200, "amount": 16200},
    {"stt": 23, "raw_title": "Toán 11, tập hai (Kết nối tri thức với cuộc sống)", "code": "G1HHYT002h26", "unit": "Bản", "qty": 2,   "price": 13900, "amount": 27800},
    {"stt": 24, "raw_title": "Ngữ văn 11, tập một (Kết nối tri thức với cuộc sống)", "code": "G1HHYV001h26", "unit": "Bản", "qty": 6,   "price": 19800, "amount": 118800},
    {"stt": 25, "raw_title": "Ngữ văn 11, tập hai (Kết nối tri thức với cuộc sống)", "code": "G1HHYV002h26", "unit": "Bản", "qty": 2,   "price": 16100, "amount": 32200},
    {"stt": 26, "raw_title": "Hoạt động trải nghiệm, hướng nghiệp 11 (Kết nối tri thức với cuộc sống)", "code": "G1HHYQ001h26", "unit": "Bản", "qty": 27,  "price": 9000,  "amount": 243000},
    {"stt": 27, "raw_title": "Giáo dục quốc phòng và an ninh 11", "code": "G3HHYP001a26", "unit": "bản", "qty": 25,  "price": 9500,  "amount": 237500},
    {"stt": 28, "raw_title": "Vật lí 11 (Kết nối tri thức với cuộc sống)", "code": "G1HHYL001h26", "unit": "Bản", "qty": 6,   "price": 14600, "amount": 87600},
    {"stt": 29, "raw_title": "Hóa học 11 (Kết nối tri thức với cuộc sống)", "code": "G1HHYH001h26", "unit": "Bản", "qty": 2,   "price": 19300, "amount": 38600},
    {"stt": 30, "raw_title": "Sinh học 11 (Kết nối tri thức với cuộc sống)", "code": "G1HHYB001h26", "unit": "Bản", "qty": 1,   "price": 23100, "amount": 23100},
    # Trang 3 (STT 31-45)
    {"stt": 31, "raw_title": "Lịch sử 11 (Kết nối tri thức với cuộc sống)", "code": "G1HHYS001h26", "unit": "Bản", "qty": 18,  "price": 12100, "amount": 217800},
    {"stt": 32, "raw_title": "Địa lí 11 (Kết nối tri thức với cuộc sống)", "code": "G1HHYD001h26", "unit": "Bản", "qty": 2,   "price": 20900, "amount": 41800},
    {"stt": 33, "raw_title": "Giáo dục Kinh tế và Pháp luật 11 (Kết nối tri thức với cuộc sống)", "code": "G1HHYY001h25*", "unit": "Bản", "qty": 5,   "price": 18600, "amount": 93000},
    {"stt": 34, "raw_title": "Tin học 11 - Định hướng Tin học ứng dụng (Kết nối tri thức với cuộc sống)", "code": "G1HHYI002h26", "unit": "Bản", "qty": 42,  "price": 19000, "amount": 798000},
    {"stt": 35, "raw_title": "Công nghệ 11 – Công nghệ chăn nuôi (Kết nối tri thức với cuộc sống)", "code": "G1HHYC003h26", "unit": "Bản", "qty": 53,  "price": 18000, "amount": 954000},
    {"stt": 36, "raw_title": "Tiếng Anh 11 - Global Success - Sách học sinh", "code": "G3HHYA001a26", "unit": "bản", "qty": 2,   "price": 32500, "amount": 65000},
    {"stt": 37, "raw_title": "Chuyên đề học tập Ngữ văn 11 (Kết nối tri thức với cuộc sống)", "code": "G1HHYV003h26", "unit": "Bản", "qty": 37,  "price": 11900, "amount": 440300},
    {"stt": 38, "raw_title": "Chuyên đề học tập Vật lí 11 (Kết nối tri thức với cuộc sống)", "code": "G1HHYL002h26", "unit": "Bản", "qty": 2,   "price": 7800,  "amount": 15600},
    {"stt": 39, "raw_title": "Chuyên đề học tập Hóa học 11 (Kết nối tri thức với cuộc sống)", "code": "G1HHYH002h25*", "unit": "Bản", "qty": 5,   "price": 7300,  "amount": 36500},
    {"stt": 40, "raw_title": "Toán 12, tập một (Kết nối tri thức với cuộc sống)", "code": "G1HHZT004h26", "unit": "bản", "qty": 5,   "price": 12500, "amount": 62500},
    {"stt": 41, "raw_title": "Toán 12, tập hai (Kết nối tri thức với cuộc sống)", "code": "G1HHZT005h26", "unit": "bản", "qty": 1,   "price": 11700, "amount": 11700},
    {"stt": 42, "raw_title": "Ngữ văn 12, tập một (Kết nối tri thức với cuộc sống)", "code": "G1HHZV004h26", "unit": "bản", "qty": 12,  "price": 20300, "amount": 243600},
    {"stt": 43, "raw_title": "Ngữ văn 12, tập hai (Kết nối tri thức với cuộc sống)", "code": "G1HHZV005h26", "unit": "bản", "qty": 14,  "price": 17100, "amount": 239400},
    {"stt": 44, "raw_title": "Giáo dục quốc phòng và an ninh 12", "code": "G3HHZP002a26", "unit": "bản", "qty": 26,  "price": 11000, "amount": 286000},
    {"stt": 45, "raw_title": "Vật lí 12 (Kết nối tri thức với cuộc sống)", "code": "G1HHZL003h25*", "unit": "bản", "qty": 3,   "price": 15200, "amount": 45600},
    # Trang 4 (STT 46-52)
    {"stt": 46, "raw_title": "Hóa học 12 (Kết nối tri thức với cuộc sống)", "code": "G1HHZH003h26", "unit": "bản", "qty": 1,   "price": 17900, "amount": 17900},
    {"stt": 47, "raw_title": "Sinh học 12 (Kết nối tri thức với cuộc sống)", "code": "G1HHZB003h26", "unit": "bản", "qty": 6,   "price": 24100, "amount": 144600},
    {"stt": 48, "raw_title": "Lịch sử 12 (Kết nối tri thức với cuộc sống)", "code": "G1HHZS003h26", "unit": "bản", "qty": 28,  "price": 13900, "amount": 389200},
    {"stt": 49, "raw_title": "Địa lí 12 (Kết nối tri thức với cuộc sống)", "code": "G1HHZD003h26", "unit": "bản", "qty": 58,  "price": 21700, "amount": 1258600},
    {"stt": 50, "raw_title": "Tiếng Anh 12 - Global Success - Sách học sinh", "code": "G3HHZA002a26", "unit": "bản", "qty": 3,   "price": 37900, "amount": 113700},
    {"stt": 51, "raw_title": "Chuyên đề học tập Tin học 12 – Định hướng Tin học ứng dụng (Kết nối tri thức với cuộc sống)", "code": "G1HHZI008h25*", "unit": "bản", "qty": 9,   "price": 16800, "amount": 151200},
    {"stt": 52, "raw_title": "Công nghệ 12 – Lâm nghiệp – Thủy sản (Kết nối tri thức với cuộc sống)", "code": "G1HHZC006h26", "unit": "bản", "qty": 11,  "price": 20000, "amount": 220000},
]


def _strip_accents(s: str) -> str:
    s = unicodedata.normalize("NFKD", str(s or "").replace("Đ", "D").replace("đ", "d"))
    return "".join(ch for ch in s if not unicodedata.combining(ch))


def _norm_text(s: str) -> str:
    s = _strip_accents(s).lower()
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    return " ".join(s.split())


def _csv_safe_cell(val: Any) -> Any:
    if isinstance(val, str):
        stripped = val.lstrip(" ")
        if stripped.startswith(("=", "+", "-", "@", "\t", "\r")):
            return "'" + val
    return val


STANDARD_13_BINS = [
    {"index": 1,  "code": "N01", "short": "000", "name": "Tin học, Thông tin & Tổng quát",          "ddc_prefix": "0"},
    {"index": 2,  "code": "N02", "short": "100", "name": "Triết học & Tâm lý học",                  "ddc_prefix": "1"},
    {"index": 3,  "code": "N03", "short": "200", "name": "Tôn giáo & Tín ngưỡng",                   "ddc_prefix": "2"},
    {"index": 4,  "code": "N04", "short": "300", "name": "Khoa học Xã hội, Kinh tế, Pháp luật, GD", "ddc_prefix": "3"},
    {"index": 5,  "code": "N05", "short": "400", "name": "Ngôn ngữ & Ngoại ngữ",                    "ddc_prefix": "4"},
    {"index": 6,  "code": "N06", "short": "500", "name": "Khoa học Tự nhiên & Toán học",            "ddc_prefix": "5"},
    {"index": 7,  "code": "N07", "short": "600", "name": "Công nghệ, Kỹ thuật & Ứng dụng",          "ddc_prefix": "6"},
    {"index": 8,  "code": "N08", "short": "700", "name": "Nghệ thuật, Giải trí & Thể thao",         "ddc_prefix": "7"},
    {"index": 9,  "code": "N09", "short": "800", "name": "Văn học",                                 "ddc_prefix": "8"},
    {"index": 10, "code": "N10", "short": "900", "name": "Lịch sử & Địa lí",                        "ddc_prefix": "9"},
    {"index": 11, "code": "N11", "short": "SGK", "name": "Sách Giáo Khoa (Lớp 1–12)",               "ddc_prefix": "SGK"},
    {"index": 12, "code": "N12", "short": "STK", "name": "Sách Tham Khảo, Chuyên đề & Ôn thi",      "ddc_prefix": "STK"},
    {"index": 13, "code": "N13", "short": "TN",  "name": "Sách Thiếu nhi, Truyện tranh & Kỹ năng",  "ddc_prefix": "TN"},
]


_DDC_RULES: tuple[tuple[str, tuple[str, ...], str], ...] = (
    # (ddc_code, substring_keywords, optional_regex_pattern)
    ("510", ("toan", "dai so", "hinh hoc"), ""),
    ("530", ("vat li", "vat ly"), ""),
    ("540", ("hoa hoc",), ""),
    ("570", ("sinh hoc",), ""),
    ("895.922", ("ngu van", "van hoc"), ""),
    ("959.7", ("lich su",), ""),
    ("910", ("dia li", "dia ly"), ""),
    ("330", ("kinh te", "phap luat", "gdkt"), ""),
    ("004", ("tin hoc", "bach khoa", "thong tin", "thu vien", "ai cho nguoi"), ""),
    ("600", ("cong nghe", "y hoc", "suc khoe", "nong nghiep", "co khi", "dien tu", "ky thuat", "nau an"), ""),
    ("428", ("tieng anh", "global success"), ""),
    ("796", ("the chat", "bong ro", "cau long"), ""),
    ("355", ("quoc phong", "an ninh", "gdqp"), ""),
    ("370", ("trai nghiem", "huong nghiep", "hdtn"), ""),
    ("005", ("lap trinh", "tri tue nhan tao", "may tinh", "du lieu", "thuat toan", "python", "java", "software"), ""),
    ("158", ("tam ly", "triet hoc", "tu duy", "dac nhan tam", "ky nang song", "hat giong tam hon"), ""),
    ("200", ("ton giao", "phat giao", "thien chua", "dao duc ton giao"), ""),
    ("300", ("xa hoi hoc", "chinh tri", "quan tri", "kinh doanh", "tai chinh", "khoi nghiep", "giao duc", "luat"), ""),
    ("400", ("tu dien", "ngu phap", "grammar", "english", "tieng phap", "tieng nhat", "tieng trung", "tieng han"), ""),
    ("500", ("thien van", "khoa hoc tu nhien", "khtn"), r"\b(vat ly|vat li|hoa hoc|sinh hoc)\b"),
    ("700", ("nghe thuat", "am nhac", "my thuat", "hoi hoa", "kien truc", "the thao", "bong da", "nhiep anh"), ""),
    ("895.922", (
        "nguyen nhat anh", "to hoai", "nam cao", "ngo tat to", "vu trong phung",
        "nguyen du", "ho xuan huong", "thach lam", "xuan dieu", "to huu", "nguyen tuan",
        "leu chong", "vo nhat", "chi pheo", "so do", "tat den", "truyen kieu",
        "truyen viet", "tuyen tap van hoc", "van hoc viet nam", "tieu thuyet viet nam",
    ), ""),
    ("800", ("truyen", "tieu thuyet", "tho ", "ky su", "tac pham", "alchemist", "nha gia kim", "novel", "fiction", "literature"), ""),
    ("900", ("du ky", "tieu su", "danh nhan", "atlat"), ""),
)


def infer_ddc_code(title: str, subject: str = "", category: str = "") -> str:
    """Suy ra Mã phân loại DDC (Mã P.Loại trong SLiMS) theo bảng quy tắc chuẩn."""
    t = _norm_text(f"{title} {subject} {category}")
    for code, kws, rx in _DDC_RULES:
        if any(k in t for k in kws) or (rx and re.search(rx, t)):
            return code
    return ""


def classify_standard_13_bins(
    title: str,
    subject: str = "",
    category: str = "",
    ddc: str = "",
    is_textbook: bool | None = None,
) -> dict:
    """
    Phân loại sách vào 13 ngăn chuẩn thư viện trường học (10 lớp DDC 000–900 + 3 kho SGK, STK, TN).
    """
    ddc_code = str(ddc or "").strip() or infer_ddc_code(title, subject, category)
    t = _norm_text(f"{title} {subject} {category}")

    school_subjects = (
        "toan", "dai so", "hinh hoc", "ngu van", "vat li", "vat ly", "hoa hoc", "sinh hoc",
        "lich su", "dia li", "dia ly", "tin hoc", "cong nghe", "tieng anh",
        "kinh te", "phap luat", "quoc phong", "an ninh", "the chat", "trai nghiem", "huong nghiep",
        "khoa hoc tu nhien", "khtn",
    )
    t_no_vol = re.sub(r"\bt[aậ]p\s*[123]\b", " ", t, flags=re.I)
    has_grade = bool(re.search(r"\b(1[0-2]|[1-9])\b", t_no_vol))
    has_story_kw = any(k in t for k in ("truyen", "tieu thuyet", "co tich", "truyen tranh"))
    ref_kws = (
        "chuyen de", "sach bai tap", "sbt", "tham khao", "on thi", "boi duong", "de thi",
        "bai tap", "giao trinh", "nang cao", "hoc tot", "giai bai tap", "huong dan",
        "luyen thi", "tai lieu", "cam nang", "phuong phap giai", "tong on", "trac nghiem",
        "chinh phuc", "bo de", "kiem tra",
    )

    selected_code = ""
    if any(k in t for k in ref_kws):
        selected_code = "N12"
    elif is_textbook is not False and (
        is_textbook is True
        or any(k in t for k in ("sach giao khoa", "sgk", "ket noi tri thuc", "chan troi sang tao", "canh dieu", "global success"))
        or (any(s in t for s in school_subjects) and has_grade and not has_story_kw)
    ):
        selected_code = "N11"
    elif is_textbook is False and any(s in t for s in school_subjects) and has_grade and not has_story_kw:
        selected_code = "N12"
    elif any(k in t for k in ("thieu nhi", "truyen tranh", "co tich", "doraemon", "conan", "ky nang song", "hat giong tam hon")) or (
        any(k in t for k in ("truyen dai", "truyen ngan")) and "thieu nhi" in t
    ):
        selected_code = "N13"
    else:
        lead = ddc_code[0] if ddc_code and ddc_code[0].isdigit() else "0"
        idx = int(lead) + 1
        selected_code = f"N{idx:02d}"

    bin_obj = next((b for b in STANDARD_13_BINS if b["code"] == selected_code), STANDARD_13_BINS[0])
    return {
        "index": bin_obj["index"],
        "code": bin_obj["code"],
        "short": bin_obj["short"],
        "name": bin_obj["name"],
        "ddc": ddc_code,
        "label": f"{bin_obj['code']} ({bin_obj['short']}) - {bin_obj['name']}",
    }


def format_dkcb_range(dkcb_first: str, copy_count: int = 1) -> str:
    """Tạo Mã Đoạn chuẩn SLiMS từ mã ĐKCB đầu & số bản (vd: GK00001 + 9 -> '(00001-00009)')."""
    dk = str(dkcb_first or "").strip().upper()
    if not dk:
        return ""
    parsed = parse_dkcb_code(dk)
    if not parsed:
        return f"({dk}-{dk})"
    _, start, width = parsed
    cnt = max(1, int(copy_count or 1))
    end = start + cnt - 1
    return f"({start:0{width}d}-{end:0{width}d})"


def build_single_slims_record(
    info: dict,
    dkcb_code: str = "",
    so_so_dktq: str = "",
    copy_count: int = 1,
) -> dict:
    """Chuyển đổi hồ sơ sách đã quét thành đúng 37 cột biên mục chuẩn của form SLiMS."""
    from booksort.library import standards as lstd
    src = info if isinstance(info, dict) else {}
    title = str(src.get("title") or "").strip()
    dkcb = str(dkcb_code or src.get("dkcb_scanned") or "").strip().upper()
    cnt = max(1, int(copy_count or 1))
    ma_doan = str(src.get("ma_doan") or "").strip() or format_dkcb_range(dkcb, cnt)
    cutter = str(src.get("title_cutter") or make_title_cutter(title)).strip()
    ddc = str(src.get("ddc") or infer_ddc_code(title, str(src.get("subject") or ""))).strip()
    author, co_authors = lstd.extract_primary_author(str(src.get("author") or ""), str(src.get("co_authors") or ""))
    author_cutter = str(src.get("author_cutter") or (lstd.vn_cutter_code(author, mode="author") if author else "")).strip()
    foreign_flag = "Có" if src.get("foreign_author") else ""
    price = src.get("price_vnd")
    price_val = int(price) if str(price or "").isdigit() and int(price) > 0 else (price if isinstance(price, (int, float)) and price > 0 else "")
    dktq_val = str(so_so_dktq or src.get("so_so_dktq") or "").strip()
    supply_src = str(src.get("supply_source") or "").strip()

    return {
        "Mã ĐKCB": dkcb,
        "Mã Đoạn": ma_doan,
        "Nhan đề (Tên sách)": title,
        "Nhan đề song song": str(src.get("parallel_title") or "").strip(),
        "Mã hóa tên sách": cutter,
        "Mô tả bổ sung (Phụ đề)": str(src.get("subtitle") or "").strip(),
        "Tập": str(src.get("volume") or "").strip(),
        "Tên Tập": str(src.get("volume_name") or "").strip(),
        "Tác giả chính": author,
        "Đồng tác giả": co_authors,
        "Ký hiệu TG (nước ngoài)": str(src.get("foreign_author_code") or "").strip(),
        "Mã hóa T.Giả": author_cutter,
        "Dịch giả": str(src.get("translator") or "").strip(),
        "Lần X. bản": str(src.get("edition") or "").strip(),
        "Chi tiết lần XB": str(src.get("edition_detail") or "").strip(),
        "Năm XB": str(src.get("publish_year") or "").strip(),
        "Nơi XB": str(src.get("publish_place") or "").strip(),
        "Nhà XB": str(src.get("publisher") or "").strip(),
        "Số trang": str(src.get("page_count") or "").strip(),
        "Minh họa": str(src.get("illustration") or "").strip(),
        "Khổ cỡ (cm)": str(src.get("size_cm") or "").strip(),
        "Tài liệu kèm theo": str(src.get("accompanying_material") or "").strip(),
        "Tùng Thư": str(src.get("series") or "").strip(),
        "Phụ chú 1": str(src.get("note1") or "").strip(),
        "Phụ chú 2": str(src.get("note2") or "").strip(),
        "Mã P.Loại": ddc,
        "Mã Thư Mục": str(src.get("biblio_code") or src.get("invoice_code") or "").strip(),
        "Giá Bìa": price_val,
        "Số sổ ĐKTQ": dktq_val,
        "Số Chứng từ": str(src.get("invoice_no") or "").strip(),
        "Ngày Chứng từ": str(src.get("invoice_date") or "").strip(),
        "Nhà C. cấp": str(src.get("supplier") or "").strip(),
        "Nguồn C. cấp": supply_src,
        "Số bản": cnt,
        "Sách Đọc Tại Chỗ": "Có" if src.get("in_place_only") else "",
        "Sách Trưng Bày": "Có" if src.get("display_only") else "",
        "Tác Giả Ngoại": foreign_flag,
    }


def make_title_cutter(title: str) -> str:
    """Tạo Mã hóa tên sách chuẩn Bảng Kí Hiệu Tác Giả Việt Nam (vd: 'Đại số 10' -> 'Đ103s')."""
    from booksort.library import standards as lstd
    return lstd.vn_cutter_code(title, mode="title")


def infer_year_from_code(code: str, fallback: str = "") -> str:
    """Suy ra Năm XB từ hậu tố mã sách DEIDCO (vd: G1HHXT001h26 -> 2026, G1HHXE001H24* -> 2024)."""
    m = re.search(r"[A-Za-z](\d{2})\*?$", str(code or "").strip())
    if m:
        yr = int(m.group(1))
        if 15 <= yr <= 35:
            return str(2000 + yr)
    return str(fallback or "")


def parse_title_components(raw_title: str) -> dict:
    """Tách Nhan đề, Tập, Tên Tập, Mô tả bổ sung (Phụ đề), và Tùng Thư từ tên hàng hóa hóa đơn."""
    s = " ".join(str(raw_title or "").split()).strip()
    series = ""
    # Tách phần trong ngoặc đơn cuối chuỗi (vd: Kết nối tri thức với cuộc sống) - tuyến tính O(n)
    if s.endswith(")"):
        prev_close = s.rfind(")", 0, len(s) - 1)
        open_idx = s.find("(", prev_close + 1)
        if open_idx != -1 and open_idx + 1 < len(s) - 1:
            inner = s[open_idx + 1 : -1].strip()
            if "ket noi tri thuc" in _norm_text(inner):
                series = "Kết nối tri thức với cuộc sống"
            else:
                series = inner
            s = s[:open_idx].strip()

    if "global success" in _norm_text(s):
        series = series or "Global Success"

    volume = ""
    volume_name = ""
    subtitle = ""

    # Tách "tập một / tập hai / tập 1 / tập 2" (khoảng trắng đã chuẩn hóa đơn nên không lặp \s*)
    m_vol = re.search(r"\btập (một|hai|1|2)\b", s, flags=re.I)
    if m_vol:
        v_tok = m_vol.group(1).lower()
        volume = "Tập 1" if v_tok in ("một", "1") else "Tập 2"
        left_part = s[:m_vol.start()].rstrip(" ,")
        right_part = s[m_vol.end():]
        s = " ".join((left_part + right_part).split()).strip(" ,-")

    # Tách phần sau dấu "-" hoặc "–" làm Tên Tập hoặc Phụ đề
    parts = re.split(r" [-–] ", s, maxsplit=1)
    main_title = parts[0].strip()
    if len(parts) > 1:
        rest = parts[1].strip()
        rest_n = _norm_text(rest)
        if "sach hoc sinh" in rest_n:
            subtitle = rest
        elif "dinh huong" in rest_n:
            volume_name = rest
        elif "global success" in rest_n:
            # Tiếng Anh 10 - Global Success - Sách học sinh
            sub_parts = re.split(r" [-–] ", rest, maxsplit=1)
            series = sub_parts[0].strip()
            if len(sub_parts) > 1:
                subtitle = sub_parts[1].strip()
        else:
            volume_name = rest

    return {
        "title": main_title,
        "volume": volume,
        "volume_name": volume_name,
        "subtitle": subtitle,
        "series": series,
    }


_SIG_SUBJ_RULES: tuple[tuple[str, tuple[str, ...], str], ...] = (
    ("toan", ("toan", "dai so", "hinh hoc"), ""),
    ("tieng anh", ("tieng anh", "global success"), ""),
    ("ngu van", ("ngu van",), r"\bvan\b"),
    ("vat li", ("vat li", "vat ly"), ""),
    ("hoa hoc", ("hoa hoc",), r"\bhoa\b"),
    ("lich su", ("lich su",), r"\bsu\b"),
    ("dia li", ("dia li", "dia ly"), r"\bdia\b"),
    ("gdkt", ("kinh te", "phap luat", "gdkt"), ""),
    ("tin hoc", ("tin hoc",), ""),
    ("cong nghe", ("cong nghe",), ""),
    ("the chat", ("the chat", "bong ro", "cau long"), ""),
    ("gdqp", ("quoc phong", "an ninh", "gdqp"), ""),
    ("hdtn", ("trai nghiem", "huong nghiep", "hdtn"), ""),
)


@lru_cache(maxsize=4096)
def _match_signature_cached(text: str) -> dict:
    t = _norm_text(text)
    t = t.replace("tap mot", "tap 1").replace("tap hai", "tap 2")
    is_cd = "chuyen de" in t
    is_sbt = bool(re.search(
        r"\b(sbt|sach bai tap|bai tap|tham khao|on thi|luyen thi|de thi|nang cao|boi duong|"
        r"hoc tot|giai bai tap|huong dan|tai lieu|cam nang|phuong phap|tong on|trac nghiem|chinh phuc|bo de|kiem tra|giao trinh)\b",
        t,
    ))
    has_ct18_series = any(s in t for s in ("ket noi tri thuc", "chan troi sang tao", "canh dieu"))
    is_ct2006 = bool(re.search(r"\b(dai so|hinh hoc|giai tich|ct2006|chuong trinh cu|giao duc cong dan|gdcd)\b", t)) or (
        not has_ct18_series and bool(re.search(r"\bco ban\b", t))
    )
    series = ""
    if "ket noi tri thuc" in t:
        series = "kntt"
    elif "chan troi sang tao" in t:
        series = "ctst"
    elif "canh dieu" in t:
        series = "cd"
    grade_m = re.search(r"\b(10|11|12)\b", t)
    grade = grade_m.group(1) if grade_m else ""
    vol_m = re.search(r"\btap\s*([12])\b", t)
    vol = vol_m.group(1) if vol_m else ""
    subj = ""
    if "sinh hoc" in t or (re.search(r"\bsinh\b", t) and "hoc sinh" not in t):
        subj = "sinh hoc"
    else:
        for s_code, kws, rx in _SIG_SUBJ_RULES:
            if any(k in t for k in kws) or (rx and re.search(rx, t)):
                subj = s_code
                break

    sub_topic = ""
    for kw in ("bong ro", "cau long", "thiet ke", "trong trot", "chan nuoi", "lam nghiep", "thuy san"):
        if kw in t:
            sub_topic = kw
            break
    return {"is_cd": is_cd, "is_sbt": is_sbt, "is_ct2006": is_ct2006, "series": series, "grade": grade, "vol": vol, "subj": subj, "sub_topic": sub_topic, "norm": t}


def _match_signature(text: str) -> dict:
    """Cache kết quả phân tích chữ ký tên sách (hóa đơn thường 50-100 dòng, quét lặp nhiều lần)."""
    return dict(_match_signature_cached(str(text or "")))


def match_scanned_book_to_invoice(ocr_text: str, items: list[dict] | None = None) -> dict | None:
    """
    Khớp nhanh tên sách từ OCR/DB với danh mục hóa đơn (phân biệt rõ Chuyên đề vs SGK thường, Tập 1 vs Tập 2).
    """
    if not ocr_text or not str(ocr_text).strip():
        return None
    cand_items = items if items is not None else []
    q = _match_signature(ocr_text)
    if not q["subj"] or q["is_sbt"]:
        return None

    best_item = None
    best_score = 0.0
    for it in cand_items:
        sig = _match_signature(it.get("raw_title", ""))
        if sig["subj"] != q["subj"]:
            continue
        if sig["is_sbt"]:
            continue
        if sig["grade"] and q["grade"] != sig["grade"]:
            continue
        if q["is_cd"] != sig["is_cd"]:
            continue
        if q.get("is_ct2006") and sig["series"] in ("kntt", "ctst", "cd"):
            continue
        if sig.get("is_ct2006") and q["series"] in ("kntt", "ctst", "cd"):
            continue
        if q["series"] and sig["series"] and q["series"] != sig["series"]:
            continue
        if q["vol"] and sig["vol"] and q["vol"] != sig["vol"]:
            continue
        if q["sub_topic"] and sig["sub_topic"] and q["sub_topic"] != sig["sub_topic"]:
            continue

        score = 10.0
        if q["grade"] == sig["grade"] and q["grade"]:
            score += 5.0
        if q["vol"] == sig["vol"] and q["vol"]:
            score += 3.0
        if q["sub_topic"] and q["sub_topic"] == sig["sub_topic"]:
            score += 3.0
        # Ưu tiên mục không phải sub_topic đặc biệt nếu truy vấn không nhắc sub_topic
        if not q["vol"] and sig["vol"] == "1":
            score += 0.5
        if score > best_score:
            best_score = score
            best_item = it

    return dict(best_item) if best_item is not None else None


def build_slims_from_invoice(
    items: list[dict] | None = None,
    header: dict | None = None,
    start_dkcb: int = 1,
) -> tuple[list[dict], list[dict]]:
    """
    Chuyển toàn bộ hóa đơn sang 2 danh sách chuẩn SLiMS:
      - biblio_rows: mỗi đầu sách 1 dòng (kèm Mã ĐKCB đầu tiên và Mã Đoạn GK00001-GK00009)
      - dkcb_rows:   mỗi bản sách cá biệt 1 dòng (GK00001 .. GK01153)
    """
    hdr = header or {}
    inv_items = items if items is not None else []
    prefix = str(hdr.get("dkcb_prefix") or "GK")
    cur_num = int(start_dkcb)

    biblio_rows: list[dict] = []
    dkcb_rows: list[dict] = []

    for it in inv_items:
        qty = max(1, int(it.get("qty") or 1))
        first_code = _format_dkcb(prefix, cur_num)
        last_code = _format_dkcb(prefix, cur_num + qty - 1)
        range_str = f"({first_code}-{last_code})" if qty > 1 else f"({first_code})"

        parsed = parse_title_components(it.get("raw_title", ""))
        title = parsed["title"]
        volume = parsed["volume"]
        volume_name = parsed["volume_name"]
        subtitle = parsed["subtitle"]
        series = parsed["series"]
        code = str(it.get("code") or "").strip()
        year = infer_year_from_code(code, fallback="")
        ddc = infer_ddc_code(it.get("raw_title", ""))
        cutter = make_title_cutter(title)
        price = int(it.get("price") or 0)
        publisher = "Giáo Dục Việt Nam" if code.startswith("G") else ""
        note1 = f"Mã hàng: {code}" if code else ""
        note2 = f"ĐVT: {it.get('unit', 'Bản')}" if it.get("unit") else ""
        chief_author = ""
        co_authors_str = ""
        author_cutter = ""
        try:
            from booksort.library import digitization as _ld
            from booksort.library import standards as _lstd
            kntt_ent = _ld._lookup_kntt_catalog_entry(it.get("raw_title", ""), series=series)
            chief_author = kntt_ent.get("chief", "")
            co_authors_str = kntt_ent.get("co", "")
            if chief_author:
                author_cutter = _lstd.vn_cutter_code(chief_author, mode="author")
        except (ImportError, AttributeError, ValueError, TypeError, KeyError):
            chief_author = ""
            co_authors_str = ""
            author_cutter = ""

        biblio_rows.append({
            "Mã ĐKCB": first_code,
            "Mã Đoạn": range_str,
            "Nhan đề (Tên sách)": title,
            "Nhan đề song song": "",
            "Mã hóa tên sách": cutter,
            "Mô tả bổ sung (Phụ đề)": subtitle,
            "Tập": volume,
            "Tên Tập": volume_name,
            "Tác giả chính": chief_author,
            "Đồng tác giả": co_authors_str,
            "Ký hiệu TG (nước ngoài)": "",
            "Mã hóa T.Giả": author_cutter,
            "Dịch giả": "",
            "Lần X. bản": "",
            "Chi tiết lần XB": "",
            "Năm XB": year,
            "Nơi XB": "H." if publisher and "giao duc" in _norm_text(publisher) else "",
            "Nhà XB": publisher,
            "Số trang": "",
            "Minh họa": "",
            "Khổ cỡ (cm)": "",
            "Tài liệu kèm theo": "",
            "Tùng Thư": series,
            "Phụ chú 1": note1,
            "Phụ chú 2": note2,
            "Mã P.Loại": ddc,
            "Mã Thư Mục": code,
            "Giá Bìa": price if price > 0 else "",
            "Số sổ ĐKTQ": str(hdr.get("so_so_dktq") or ""),
            "Số Chứng từ": hdr.get("invoice_no", ""),
            "Ngày Chứng từ": hdr.get("invoice_date", ""),
            "Nhà C. cấp": hdr.get("supplier", ""),
            "Nguồn C. cấp": str(hdr.get("supply_source") or ""),
            "Số bản": qty,
            "Sách Đọc Tại Chỗ": "",
            "Sách Trưng Bày": "",
            "Tác Giả Ngoại": "",
        })

        for offset in range(qty):
            dkcb_rows.append({
                "Số ĐKCB": _format_dkcb(prefix, cur_num + offset),
                "Tên Sách": title,
                "Tập": volume,
                "Tên Tập": volume_name,
                "Tác Giả": chief_author,
                "Nhà XB": publisher,
                "Mã hàng": code,
                "Mã P.Loại": ddc,
                "Giá Bìa": price if price > 0 else "",
                "Số Chứng từ": hdr.get("invoice_no", ""),
                "Ngày Chứng từ": hdr.get("invoice_date", ""),
            })

        cur_num += qty

    return biblio_rows, dkcb_rows


def build_slims_from_db(
    db: Any,
    invoice_items: list[dict] | None = None,
    invoice_header: dict | None = None,
    start_dkcb: int = 1,
) -> tuple[list[dict], list[dict]]:
    """
    Xuất dữ liệu chuẩn SLiMS từ các cuốn sách đã quét/lưu trong LibraryDB (books + scans hợp lệ),
    tự động đối chiếu và bổ sung Giá Bìa, Số Chứng từ, Ngày Chứng từ, Nhà C. cấp từ hóa đơn nếu khớp.
    """
    hdr = invoice_header or {}
    inv_items = invoice_items if invoice_items is not None else []
    prefix = str(hdr.get("dkcb_prefix") or "GK")
    cur_num = int(start_dkcb)

    records: list[dict] = []
    seen_norm: set[str] = set()

    with db.transaction() as conn:
        book_rows = conn.execute(
            "SELECT * FROM books WHERE COALESCE(source, '') != 'seed_cover' ORDER BY id ASC"
        ).fetchall()
        reg_by_book: dict[int, list[str]] = {}
        for dr in conn.execute("SELECT book_id, dkcb FROM dkcb_registry WHERE book_id IS NOT NULL ORDER BY rowid ASC").fetchall():
            bid = int(dr["book_id"])
            code_u = str(dr["dkcb"] or "").strip().upper()
            if code_u:
                reg_by_book.setdefault(bid, []).append(code_u)
        for r in book_rows:
            title_raw = str(r["title"] or "").strip()
            if not title_raw:
                continue
            nt = _norm_text(title_raw)
            seen_norm.add(nt)
            inv_m = match_scanned_book_to_invoice(title_raw, inv_items)
            slims_saved = {}
            try:
                raw_sj = r["slims_json"] if "slims_json" in r.keys() else "{}"  # noqa: SIM118 (sqlite3.Row checks values on `in`)
                if raw_sj:
                    parsed_sj = json.loads(raw_sj)
                    if isinstance(parsed_sj, dict):
                        slims_saved = parsed_sj
            except (json.JSONDecodeError, ValueError, TypeError, KeyError):
                slims_saved = {}
            if inv_m:
                saved_yr = str(r["publish_year"] or slims_saved.get("Năm XB") or "").strip()
                saved_pr = int(r["price_vnd"] or 0)
                if not saved_pr and str(slims_saved.get("Giá Bìa") or "").isdigit():
                    saved_pr = int(slims_saved["Giá Bìa"])
                inv_pr = int(inv_m.get("price") or 0)
                if (saved_yr.isdigit() and int(saved_yr) <= 2021) or (saved_pr > 0 and inv_pr > 0 and saved_pr != inv_pr):
                    inv_m = None
            records.append({
                "raw_title": inv_m["raw_title"] if inv_m else title_raw,
                "author": str(r["author"] or "").strip(),
                "publisher": str(r["publisher"] or "").strip(),
                "publish_year": str(r["publish_year"] or "").strip(),
                "subject": str(r["subject"] or "").strip(),
                "price": int(r["price_vnd"] or 0) or (int(inv_m["price"]) if inv_m else 0),
                "qty": max(1, int(r["total_copies"] or 1)),
                "page_count": str(r["page_count"] or "").strip(),
                "isbn": str(r["isbn"] or "").strip(),
                "code": inv_m["code"] if inv_m else "",
                "matched_invoice": bool(inv_m),
                "slims_saved": slims_saved,
                "reg_codes": reg_by_book.get(int(r["id"]), []),
            })

        # Gom thêm các lượt quét thành công trong bảng scans mà chưa tạo đầu sách trong books
        scan_rows = conn.execute(
            "SELECT ocr_text, COUNT(*) AS cnt FROM scans "
            "WHERE bin IN ('1R', '2R', 'PASS') AND COALESCE(TRIM(ocr_text), '') != '' "
            "AND book_id IS NULL "
            "GROUP BY LOWER(TRIM(ocr_text)) ORDER BY MIN(id) ASC"
        ).fetchall()
        for sr in scan_rows:
            txt = str(sr["ocr_text"] or "").strip()
            nt = _norm_text(txt)
            if not nt or nt in seen_norm:
                continue
            seen_norm.add(nt)
            inv_m = match_scanned_book_to_invoice(txt, inv_items)
            records.append({
                "raw_title": inv_m["raw_title"] if inv_m else txt,
                "author": "",
                "publisher": "Giáo Dục Việt Nam" if inv_m else "",
                "publish_year": "",
                "subject": "",
                "price": int(inv_m["price"]) if inv_m else 0,
                "qty": max(1, int(sr["cnt"] or 1)),
                "page_count": "",
                "isbn": "",
                "code": inv_m["code"] if inv_m else "",
                "matched_invoice": bool(inv_m),
            })

    reserved_codes: set[str] = set()
    for rec in records:
        sj = rec.get("slims_saved") or {}
        codes = collect_dkcb_codes(sj, rec.get("reg_codes"))
        rec["allocated_codes"] = codes
        reserved_codes.update(codes)

    biblio_rows: list[dict] = []
    dkcb_rows: list[dict] = []
    for rec in records:
        qty = max(1, int(rec["qty"]))
        first_code = _format_dkcb(prefix, cur_num)
        last_code = _format_dkcb(prefix, cur_num + qty - 1)
        range_str = f"({first_code}-{last_code})" if qty > 1 else f"({first_code})"

        parsed = parse_title_components(rec["raw_title"])
        title = parsed["title"]
        code = rec["code"]
        year = rec["publish_year"] or infer_year_from_code(code, fallback="")
        ddc = infer_ddc_code(rec["raw_title"], rec["subject"])
        cutter = make_title_cutter(title)
        publisher = rec["publisher"] or ("Giáo Dục Việt Nam" if code.startswith("G") else "")
        price = rec["price"]
        matched = rec["matched_invoice"]

        row_dict = {
            "Mã ĐKCB": first_code,
            "Mã Đoạn": range_str,
            "Nhan đề (Tên sách)": title,
            "Nhan đề song song": "",
            "Mã hóa tên sách": cutter,
            "Mô tả bổ sung (Phụ đề)": parsed["subtitle"],
            "Tập": parsed["volume"],
            "Tên Tập": parsed["volume_name"],
            "Tác giả chính": rec["author"],
            "Đồng tác giả": "",
            "Ký hiệu TG (nước ngoài)": "",
            "Mã hóa T.Giả": (
                (lambda _a: __import__("booksort.library.standards", fromlist=["vn_cutter_code"]).vn_cutter_code(_a, mode="author") if _a else "")(rec["author"])
            ),
            "Dịch giả": "",
            "Lần X. bản": "",
            "Chi tiết lần XB": "",
            "Năm XB": year,
            "Nơi XB": "H." if publisher else "",
            "Nhà XB": publisher,
            "Số trang": rec["page_count"],
            "Minh họa": "",
            "Khổ cỡ (cm)": "",
            "Tài liệu kèm theo": "",
            "Tùng Thư": parsed["series"],
            "Phụ chú 1": f"Mã hàng: {code}" if code else (f"ISBN: {rec['isbn']}" if rec["isbn"] else ""),
            "Phụ chú 2": "Đã đối chiếu hóa đơn" if matched else "Quét từ BookSortAI",
            "Mã P.Loại": ddc,
            "Mã Thư Mục": code or rec["isbn"],
            "Giá Bìa": price if price > 0 else "",
            "Số sổ ĐKTQ": str(hdr.get("so_so_dktq") or "").strip(),
            "Số Chứng từ": hdr.get("invoice_no", "") if matched else "",
            "Ngày Chứng từ": hdr.get("invoice_date", "") if matched else "",
            "Nhà C. cấp": hdr.get("supplier", "") if matched else "",
            "Nguồn C. cấp": str(hdr.get("supply_source") or "") if matched else "",
            "Số bản": qty,
            "Sách Đọc Tại Chỗ": "",
            "Sách Trưng Bày": "",
            "Tác Giả Ngoại": "",
        }
        sj = rec.get("slims_saved") or {}
        if isinstance(sj, dict) and sj:
            for col in SLIMS_BIBLIO_HEADERS:
                if col in sj and sj[col] not in ("", None):
                    row_dict[col] = sj[col]

        # Tổng trong DB có thể mới hơn bản JSON đã lưu. Không sinh mã trùng với đầu sách khác.
        final_codes = list(rec["allocated_codes"])
        saved_dkcb = final_codes[0] if final_codes else ""
        parsed_saved = parse_dkcb_code(saved_dkcb)
        dk_pref = (parsed_saved[0] or prefix) if parsed_saved else prefix
        dk_width = parsed_saved[2] if parsed_saved else 5
        num = parsed_saved[1] if parsed_saved else cur_num
        while len(final_codes) < qty:
            candidate = _format_dkcb(dk_pref, num, dk_width)
            num += 1
            if candidate not in reserved_codes:
                final_codes.append(candidate)
                reserved_codes.add(candidate)
        qty = len(final_codes)
        row_dict["Số bản"] = qty
        row_dict["Mã ĐKCB"] = final_codes[0]
        if not saved_dkcb or qty > 1 or not str(row_dict.get("Mã Đoạn") or "").strip():
            row_dict["Mã Đoạn"] = format_dkcb_segments(final_codes)
        biblio_rows.append(row_dict)

        for dkcb_code in final_codes:
            dkcb_rows.append({
                "Số ĐKCB": dkcb_code,
                "Tên Sách": row_dict["Nhan đề (Tên sách)"],
                "Tập": row_dict["Tập"],
                "Tên Tập": row_dict["Tên Tập"],
                "Tác Giả": row_dict["Tác giả chính"] or row_dict["Đồng tác giả"],
                "Nhà XB": row_dict["Nhà XB"],
                "Mã hàng": row_dict["Mã Thư Mục"],
                "Mã P.Loại": row_dict["Mã P.Loại"],
                "Giá Bìa": row_dict["Giá Bìa"],
                "Số Chứng từ": row_dict["Số Chứng từ"],
                "Ngày Chứng từ": row_dict["Ngày Chứng từ"],
            })

        cur_num += qty

    return biblio_rows, dkcb_rows


def _rows_to_csv_bytes(headers: list[str], rows: Iterable[dict]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(headers)
    for row in rows:
        w.writerow([_csv_safe_cell(row.get(col, "")) for col in headers])
    return ("\ufeff" + buf.getvalue()).encode("utf-8")


def export_slims_csv_bytes(biblio_rows: list[dict]) -> bytes:
    return _rows_to_csv_bytes(SLIMS_BIBLIO_HEADERS, biblio_rows)


def export_slims_dkcb_csv_bytes(dkcb_rows: list[dict]) -> bytes:
    return _rows_to_csv_bytes(SLIMS_DKCB_HEADERS, dkcb_rows)


def _xlsx_safe_cell(val):
    """Chặn formula injection cho ô chuỗi khi xuất Excel (.xlsx), giữ nguyên số."""
    if val is None or isinstance(val, (int, float, bool)):
        return val
    s = str(val)
    if s.lstrip()[:1] in ("=", "+", "-", "@"):
        return "'" + s
    return s


def export_slims_xlsx_bytes(
    biblio_rows: list[dict],
    dkcb_rows: list[dict],
    include_19_row_sheet: bool = False,
) -> bytes:
    """Xuất file Excel (.xlsx) gồm 2 sheet: Bien_Muc_SLiMS, Danh_Sach_DKCB (và tùy chọn Thong_Ke_19_Day_Nam)."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()

    def _fill_sheet(ws, headers: list[str], rows: list[dict]):
        ws.append(headers)
        header_fill = PatternFill(start_color="1E3A8A", end_color="1E3A8A", fill_type="solid")
        header_font = Font(bold=True, color="FFFFFF", size=10)
        for col_idx in range(1, len(headers) + 1):
            c = ws.cell(row=1, column=col_idx)
            c.fill = header_fill
            c.font = header_font
            c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        for r in rows:
            ws.append([_xlsx_safe_cell(r.get(col, "")) for col in headers])
        ws.freeze_panes = "A2"
        for col_idx, h in enumerate(headers, start=1):
            max_len = len(str(h))
            for row_idx in range(2, min(len(rows) + 2, 120)):
                v = ws.cell(row=row_idx, column=col_idx).value
                if v is not None:
                    max_len = max(max_len, len(str(v)))
            ws.column_dimensions[get_column_letter(col_idx)].width = min(44, max(11, max_len + 3))

    ws1 = wb.active
    ws1.title = "Bien_Muc_SLiMS"
    _fill_sheet(ws1, SLIMS_BIBLIO_HEADERS, biblio_rows)

    ws2 = wb.create_sheet(title="Danh_Sach_DKCB")
    _fill_sheet(ws2, SLIMS_DKCB_HEADERS, dkcb_rows)

    if include_19_row_sheet:
        from booksort.library import standards as lstd
        rep = lstd.build_yearly_19_row_report(biblio_rows)
        ws3 = wb.create_sheet(title="Thong_Ke_19_Day_Nam")
        ws3.append(["BẢNG 1: TỔNG HỢP SÁCH NHẬP VỀ THEO NĂM / NĂM HỌC (SỔ ĐKTQ)"])
        ws3.append(["Năm nhập", "Năm học", "Số đầu sách", "Tổng số bản", "Tổng thành tiền (VND)"])
        for yr in rep.get("by_year", []):
            ws3.append([yr["import_year"], yr["school_year"], yr["titles_count"], yr["copies_count"], yr["total_amount_vnd"]])
        ws3.append([])
        ws3.append(["BẢNG 2: PHÂN BỔ SÁCH THEO 19 DÃY CHUẨN THƯ VIỆN (BBK RÚT GỌN)"])
        ws3.append(["STT", "Mã dãy", "Ký hiệu BBK", "Tên dãy phân loại", "Số đầu sách", "Số bản", "Thành tiền (VND)"])
        for r19 in rep.get("by_19_rows", []):
            ws3.append([r19["row_no"], r19["row_id"], r19["bbk_code"], r19["name"], r19["titles_count"], r19["copies_count"], r19["total_amount_vnd"]])
        tot = rep.get("totals", {})
        ws3.append(["", "TỔNG", "", "", tot.get("titles_count", 0), tot.get("copies_count", 0), tot.get("total_amount_vnd", 0)])
        for col_idx, w in enumerate((8, 12, 14, 46, 14, 14, 20), start=1):
            ws3.column_dimensions[get_column_letter(col_idx)].width = w

    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


MAUBMMOI_HEADERS = [
    "Stt", "Mã Bắt đầu", "Tên sách", "Tên sách sóng đôi", "Mô tả sách - Phụ đề",
    "Tập", "Tên tập", "Tác Giả Chính", "Đồng Tác Giả", "Dịch Giả",
    "Nơi XB", "Nhà XB", "Năm XB", "Lần XB", "Giá C. cấp", "Giá Bìa",
    "Mã P. Loại", "Số trang", "Khổ cỡ", "Số bản in", "ĐT Bạn đọc",
    "Số sổ ĐKTQ", "Tùng thư", "Phụ chú", "Tài liệu kèm theo", "Mã Thư mục",
    "TG ngoại", "Ghi chú", "Mã ĐKCB", "So sánh", "Mã Đoạn",
]


def export_maubmmoi_xlsx_bytes(
    biblio_rows: list[dict],
    school_title: str = "BẢNG LIỆT KÊ SÁCH THƯ VIỆN",
) -> bytes:
    """Xuất file Excel 31 cột chuẩn mẫu MAUBMMOI của thư viện trường (sạch lỗi #REF!)."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = "Sheet1"

    ws.append([school_title])
    ws["A1"].font = Font(name="Times New Roman", bold=True, size=14)
    ws.append([])
    ws.append([])
    ws.append(MAUBMMOI_HEADERS)

    hdr_fill = PatternFill(start_color="1E3A8A", end_color="1E3A8A", fill_type="solid")
    hdr_font = Font(name="Times New Roman", bold=True, color="FFFFFF", size=10)
    for col_idx in range(1, len(MAUBMMOI_HEADERS) + 1):
        c = ws.cell(row=4, column=col_idx)
        c.fill = hdr_fill
        c.font = hdr_font
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    for idx, r in enumerate(biblio_rows, start=1):
        row_num = idx + 4
        dkcb = str(r.get("Mã ĐKCB") or "").strip()
        ma_doan = str(r.get("Mã Đoạn") or "").strip()
        price = r.get("Giá Bìa", "")
        note = " | ".join(x for x in (str(r.get("Phụ chú 1") or "").strip(), str(r.get("Phụ chú 2") or "").strip()) if x)
        ws.append([
            idx,
            _xlsx_safe_cell(dkcb),
            _xlsx_safe_cell(r.get("Nhan đề (Tên sách)", "")),
            _xlsx_safe_cell(r.get("Nhan đề song song", "")),
            _xlsx_safe_cell(r.get("Mô tả bổ sung (Phụ đề)", "")),
            _xlsx_safe_cell(r.get("Tập", "")),
            _xlsx_safe_cell(r.get("Tên Tập", "")),
            _xlsx_safe_cell(r.get("Tác giả chính", "")),
            _xlsx_safe_cell(r.get("Đồng tác giả", "")),
            _xlsx_safe_cell(r.get("Dịch giả", "")),
            _xlsx_safe_cell(r.get("Nơi XB", "")),
            _xlsx_safe_cell(r.get("Nhà XB", "")),
            _xlsx_safe_cell(r.get("Năm XB", "")),
            _xlsx_safe_cell(r.get("Lần X. bản", "")),
            _xlsx_safe_cell(price),
            _xlsx_safe_cell(price),
            _xlsx_safe_cell(r.get("Mã P.Loại", "")),
            _xlsx_safe_cell(r.get("Số trang", "")),
            _xlsx_safe_cell(r.get("Khổ cỡ (cm)", "")),
            r.get("Số bản", 1),
            _xlsx_safe_cell(r.get("ĐT Bạn đọc", "")),
            _xlsx_safe_cell(r.get("Số sổ ĐKTQ", "")),
            _xlsx_safe_cell(r.get("Tùng Thư", "")),
            _xlsx_safe_cell(note),
            _xlsx_safe_cell(r.get("Tài liệu kèm theo", "")),
            _xlsx_safe_cell(r.get("Mã Thư Mục", "")),
            _xlsx_safe_cell(r.get("Tác Giả Ngoại", "")),
            "",
            _xlsx_safe_cell(dkcb),
            f'=IF(AND(B{row_num}<>"",AC{row_num}<>""),IF(B{row_num}=AC{row_num},"OK","LỆCH"),"")',
            _xlsx_safe_cell(ma_doan),
        ])

    ws.freeze_panes = "A5"
    for col_idx, h in enumerate(MAUBMMOI_HEADERS, start=1):
        ws.column_dimensions[get_column_letter(col_idx)].width = min(38, max(10, len(str(h)) + 4))

    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def parse_invoice_pdf_bytes(pdf_bytes: bytes) -> dict:
    """
    Phân tích file PDF Hóa đơn GTGT DEIDCO/VNPT bất kỳ tải lên từ web để xuất sang SLiMS.
    """
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(pdf_bytes))
    max_pages = 100
    if len(reader.pages) > max_pages:
        raise ValueError(f"Tệp PDF vượt quá giới hạn {max_pages} trang")
    full_text = "\n".join((p.extract_text() or "") for p in reader.pages[:max_pages])

    inv_no_m = re.search(r"Số\s*:\s*(\d{5,10})", full_text)
    serial_m = re.search(r"Ký hiệu\s*:\s*([A-Z0-9]+)", full_text)
    date_m = re.search(r"Ngày\s+(\d{1,2})\s+tháng\s+(\d{1,2})\s+năm\s+(\d{4})", full_text)
    buyer_m = re.search(r"Tên đơn vị\s*:\s*(.+)", full_text)

    sup_pdf_m = re.search(r"(?:Đơn\s*vị\s*bán\s*hàng|Nhà\s*cung\s*cấp)\s*[:：]?\s*(.+)", full_text, re.IGNORECASE)
    if not sup_pdf_m and "DEIDCO" in full_text.upper():
        _pdf_supplier = "Công ty Cổ phần Đầu tư và Phát triển Giáo dục Đà Nẵng (DEIDCO)"
    else:
        _pdf_supplier = sup_pdf_m.group(1).strip() if sup_pdf_m else ""
    header = {
        "invoice_no": inv_no_m.group(1) if inv_no_m else "",
        "invoice_serial": serial_m.group(1) if serial_m else "",
        "invoice_date": f"{int(date_m.group(1)):02d}/{int(date_m.group(2)):02d}/{date_m.group(3)}" if date_m else "",
        "supplier": _pdf_supplier,
        "buyer": buyer_m.group(1).strip() if buyer_m else "",
        "supply_source": "",
        "dkcb_prefix": "",
    }

    # Ghép các dòng mục hàng kết thúc bằng: (box) <Mã số> <ĐVT> <SL> <Đơn giá> <Thành tiền> (0%)
    item_pat = re.compile(
        r"\(\d+x\d+\+\d+\)\s+([A-Z0-9*]+)\s+(bản|Bản|cuốn|Cuốn)\s+(\d+)\s+([\d\.]+)\s+([\d\.]+)"
    )
    items: list[dict] = []
    lines = [ln.strip() for ln in full_text.splitlines() if ln.strip()]
    buf: list[str] = []
    for ln in lines:
        m = item_pat.search(ln)
        if m:
            raw_prefix = " ".join(buf + [ln[:m.start()]]).strip()
            raw_prefix = re.sub(r"^\d+\s+", "", raw_prefix)
            qty = int(m.group(3))
            price = int(m.group(4).replace(".", ""))
            amount = int(m.group(5).replace(".", ""))
            items.append({
                "stt": len(items) + 1,
                "raw_title": raw_prefix,
                "code": m.group(1),
                "unit": m.group(2),
                "qty": qty,
                "price": price,
                "amount": amount,
            })
            buf = []
        else:
            if re.match(r"^\d+$", ln) and len(ln) <= 3:
                buf = [ln]
            elif buf or not any(h in ln for h in ("CÔNG TY", "HÓA ĐƠN", "Tên đơn vị", "STT", "Mã số thuế", "Địa chỉ")):
                buf.append(ln)
                if len(buf) > 5:
                    buf = buf[-5:]

    return {"header": header, "items": items}


def _clean_cell_str(val) -> str:
    if val is None:
        return ""
    if hasattr(val, "strftime"):
        return val.strftime("%d/%m/%Y")
    return str(val).strip()


def _parse_int_money(val) -> int:
    if val is None:
        return 0
    if isinstance(val, (int, float)):
        return int(round(val))
    raw = str(val).strip()
    # Loại bỏ phần thập phân .00 / ,00 (vd '12000.00' -> '12000', tránh nhân 100 thành 1200000)
    raw = re.sub(r"[.,]0{1,2}\s*$", "", raw)
    s = re.sub(r"[^\d]", "", raw)
    return int(s) if s else 0


def _extract_voucher_header_from_lines(lines: list[str]) -> dict:
    full_text = "\n".join(lines)
    inv_no_m = re.search(
        r"(?:Số\s*(?:hóa\s*đơn|chứng\s*từ|CT|HĐ)|Số)\s*[:：]\s*([A-Za-z0-9\-/]+)",
        full_text,
        re.IGNORECASE,
    )
    serial_m = re.search(r"Ký\s*hiệu\s*[:：]\s*([A-Z0-9]+)", full_text, re.IGNORECASE)
    date_m = re.search(r"Ngày\s+(\d{1,2})\s+tháng\s+(\d{1,2})\s+năm\s+(\d{4})", full_text, re.IGNORECASE)
    if not date_m:
        date_m2 = re.search(r"(?:Ngày\s*(?:chứng\s*từ|HĐ|lập)?\s*[:：]?\s*)(\d{1,2}[/-]\d{1,2}[/-]\d{2,4})", full_text, re.IGNORECASE)
        invoice_date = date_m2.group(1).replace("-", "/") if date_m2 else ""
    else:
        invoice_date = f"{int(date_m.group(1)):02d}/{int(date_m.group(2)):02d}/{date_m.group(3)}"

    sup_m = re.search(r"(?:Nhà\s*cung\s*cấp|Đơn\s*vị\s*bán|NCC)\s*[:：]\s*(.+)", full_text, re.IGNORECASE)
    src_m = re.search(r"(?:Nguồn\s*cung\s*cấp|Nguồn\s*nhập|Nguồn)\s*[:：]\s*(.+)", full_text, re.IGNORECASE)
    dktq_m = re.search(r"(?:Số\s*sổ\s*ĐKTQ|Sổ\s*ĐKTQ|ĐKTQ)\s*[:：]\s*([A-Za-z0-9\-/]+)", full_text, re.IGNORECASE)
    buyer_m = re.search(r"(?:Tên\s*đơn\s*vị|Đơn\s*vị\s*mua)\s*[:：]\s*(.+)", full_text, re.IGNORECASE)

    return {
        "invoice_no": inv_no_m.group(1).strip() if inv_no_m else "",
        "invoice_serial": serial_m.group(1).strip() if serial_m else "",
        "invoice_date": invoice_date,
        "supplier": sup_m.group(1).strip() if sup_m else "",
        "supply_source": src_m.group(1).strip() if src_m else "",
        "dktq_no": dktq_m.group(1).strip() if dktq_m else "",
        "buyer": buyer_m.group(1).strip() if buyer_m else "",
        "dkcb_prefix": "",
    }


def _match_col_role(col_name: str) -> str:
    n = col_name.strip().lower()
    if not n:
        return ""
    if any(k in n for k in ("đktq", "dktq", "tổng quát", "tong quat")):
        return "dktq_no"
    if any(k in n for k in ("chứng từ", "chung tu", "số hđ", "so hd", "hóa đơn", "hoa don")):
        if "ngày" in n or "ngay" in n:
            return "invoice_date"
        return "invoice_no"
    if "ngày" in n or "ngay" in n:
        return "invoice_date"
    if any(k in n for k in ("nhà cung", "nha cung", "đơn vị bán", "ncc", "nhà c. cấp")):
        return "supplier"
    if any(k in n for k in ("nguồn", "nguon")):
        return "supply_source"
    if any(k in n for k in ("tên sách", "ten sach", "nhan đề", "nhan de", "tên hàng", "ten hang", "tên tài liệu", "tai lieu")):
        return "title"
    if any(k in n for k in ("số bản", "so ban", "số lượng", "so luong", "sl")):
        return "qty"
    if any(k in n for k in ("đơn giá", "don gia", "giá bìa", "gia bia")):
        return "price"
    if any(k in n for k in ("thành tiền", "thanh tien")):
        return "amount"
    if n in ("mã", "ma", "mã sách", "ma sach", "mã hàng"):
        return "code"
    if n in ("đvt", "dvt", "đơn vị tính"):
        return "unit"
    return ""


def _parse_tabular_rows(rows: list[list[str]], header: dict) -> list[dict]:
    items: list[dict] = []
    col_map: dict[int, str] = {}
    header_idx = -1
    for r_idx, row in enumerate(rows):
        mapped = {}
        for c_idx, cell in enumerate(row):
            role = _match_col_role(cell)
            if role:
                mapped[c_idx] = role
        if "title" in mapped.values():
            col_map = mapped
            header_idx = r_idx
            break

    if header_idx < 0:
        return items

    for row in rows[header_idx + 1:]:
        vals = [c.strip() for c in row]
        if not any(vals):
            continue
        first_non_empty = next((v for v in vals if v), "")
        if re.match(r"^(tổng|cộng|total)\b", first_non_empty, re.IGNORECASE):
            continue
        rec: dict = {}
        for c_idx, role in col_map.items():
            if c_idx < len(vals):
                rec[role] = vals[c_idx]
        title = rec.get("title", "").strip()
        if not title:
            continue
        qty = _parse_int_money(rec.get("qty")) or 1
        price = _parse_int_money(rec.get("price"))
        amount = _parse_int_money(rec.get("amount")) or (qty * price)
        items.append({
            "stt": len(items) + 1,
            "raw_title": title,
            "code": rec.get("code", ""),
            "unit": rec.get("unit", "bản") or "bản",
            "qty": qty,
            "price": price,
            "amount": amount,
            "dktq_no": rec.get("dktq_no", "") or header.get("dktq_no", ""),
            "invoice_no": rec.get("invoice_no", "") or header.get("invoice_no", ""),
            "invoice_date": rec.get("invoice_date", "") or header.get("invoice_date", ""),
            "supplier": rec.get("supplier", "") or header.get("supplier", ""),
            "supply_source": rec.get("supply_source", "") or header.get("supply_source", ""),
        })
    return items


def _parse_invoice_xlsx_bytes(xlsx_bytes: bytes) -> dict:
    import zipfile

    import openpyxl

    max_uncompressed = 30 * 1024 * 1024
    with zipfile.ZipFile(io.BytesIO(xlsx_bytes)) as zf:
        total_size = sum(info.file_size for info in zf.infolist())
        if total_size > max_uncompressed:
            raise ValueError("Tệp Excel sau giải nén vượt quá giới hạn 30 MB")

    wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), read_only=True, data_only=True)
    try:
        ws = wb.active
        all_rows: list[list[str]] = []
        top_lines: list[str] = []
        for r_idx, row in enumerate(ws.iter_rows(values_only=True)):
            str_row = [_clean_cell_str(c) for c in row]
            all_rows.append(str_row)
            if r_idx < 25:
                joined = " ".join(c for c in str_row if c)
                if joined:
                    top_lines.append(joined)
        header = _extract_voucher_header_from_lines(top_lines)
        items = _parse_tabular_rows(all_rows, header)
        return {"header": header, "items": items}
    finally:
        wb.close()


def _parse_invoice_docx_bytes(docx_bytes: bytes) -> dict:
    import zipfile
    import xml.etree.ElementTree as ET

    with zipfile.ZipFile(io.BytesIO(docx_bytes)) as zf:
        info = zf.getinfo("word/document.xml")
        if info.file_size > 20 * 1024 * 1024:
            raise ValueError("Tệp DOCX giải nén vượt quá giới hạn an toàn 20 MB")
        xml_bytes = zf.read(info)
    root = ET.fromstring(xml_bytes)

    def _local(tag: str) -> str:
        return tag.rsplit("}", 1)[-1]

    def _node_text(el) -> str:
        return "".join(el.itertext()).strip()

    body = None
    for child in root:
        if _local(child.tag) == "body":
            body = child
            break
    if body is None:
        return {"header": _extract_voucher_header_from_lines([]), "items": []}

    paragraphs: list[str] = []
    tables: list[list[list[str]]] = []
    for child in body:
        tag = _local(child.tag)
        if tag == "p":
            txt = _node_text(child)
            if txt:
                paragraphs.append(txt)
        elif tag == "tbl":
            tbl_rows: list[list[str]] = []
            for tr in child:
                if _local(tr.tag) != "tr":
                    continue
                row_cells: list[str] = []
                for tc in tr:
                    if _local(tc.tag) != "tc":
                        continue
                    cell_parts = [_node_text(p) for p in tc if _local(p.tag) == "p"]
                    row_cells.append(" ".join(p for p in cell_parts if p).strip())
                if any(row_cells):
                    tbl_rows.append(row_cells)
            if tbl_rows:
                tables.append(tbl_rows)

    header = _extract_voucher_header_from_lines(paragraphs)
    items: list[dict] = []
    for tbl in tables:
        parsed = _parse_tabular_rows(tbl, header)
        if parsed:
            items.extend(parsed)
    for idx, it in enumerate(items, start=1):
        it["stt"] = idx
    return {"header": header, "items": items}


def parse_invoice_file_bytes(filename: str, file_bytes: bytes) -> dict:
    """
    Phân tích chứng từ nhập sách từ PDF, Excel (.xlsx/.xlsm) hoặc Word (.docx).
    """
    ext = os.path.splitext(filename or "")[1].lower()
    if ext == ".pdf":
        return parse_invoice_pdf_bytes(file_bytes)
    if ext in (".xlsx", ".xlsm"):
        return _parse_invoice_xlsx_bytes(file_bytes)
    if ext == ".docx":
        return _parse_invoice_docx_bytes(file_bytes)
    raise ValueError(f"Định dạng chứng từ chưa hỗ trợ: {ext or 'unknown'} (hỗ trợ .pdf, .xlsx, .xlsm, .docx)")


if __name__ == "__main__":
    biblio, dkcb = build_slims_from_invoice()
    tot_qty = sum(int(r["Số bản"]) for r in biblio)
    tot_amt = sum(int(r["Số bản"]) * int(r["Giá Bìa"]) for r in biblio)
    assert len(biblio) == 52, f"Expected 52 titles, got {len(biblio)}"
    assert tot_qty == 1153, f"Expected 1153 copies, got {tot_qty}"
    assert tot_amt == 17403000, f"Expected 17403000 VND, got {tot_amt}"

    out_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "slims_exports")
    os.makedirs(out_dir, exist_ok=True)
    xlsx_p = os.path.join(out_dir, "SLiMS_BienMuc_HD_DEMO0001_20261024.xlsx")
    csv_b_p = os.path.join(out_dir, "SLiMS_BienMuc_HD_DEMO0001_20261024.csv")
    csv_d_p = os.path.join(out_dir, "SLiMS_DKCB_HD_DEMO0001_20261024.csv")

    with open(xlsx_p, "wb") as f:
        f.write(export_slims_xlsx_bytes(biblio, dkcb))
    with open(csv_b_p, "wb") as f:
        f.write(export_slims_csv_bytes(biblio))
    with open(csv_d_p, "wb") as f:
        f.write(export_slims_dkcb_csv_bytes(dkcb))

    print(f"Titles: {len(biblio)}")
    print(f"Total copies (DKCB): {len(dkcb)} ({dkcb[0]['Số ĐKCB']} .. {dkcb[-1]['Số ĐKCB']})")
    print(f"Total value: {tot_amt:,} VND")
    print(f"Exported: {xlsx_p}")
    print(f"Exported: {csv_b_p}")
    print(f"Exported: {csv_d_p}")
