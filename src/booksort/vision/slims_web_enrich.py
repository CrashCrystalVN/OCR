# -*- coding: utf-8 -*-
"""SLiMS grounded web-search enrichment and metadata sanitization."""

from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor, as_completed
import copy
import json
import logging
import math
import os
import re
import threading
import time
import unicodedata

import cv2
import requests

from booksort.core import debug_logger as dbglog
from booksort.ocr import core as core
from booksort.vision.gemini_vision import (
    DEFAULT_GEMINI_MODEL,
    DEFAULT_SLIMS_OPENROUTER_MODEL,
    GEMINI_API_URL_TEMPLATE,
    OPENROUTER_API_URL,
    _GEMINI_SESSION,
    _extract_gemini_text,
    extract_and_encode_roi,
    load_app_config,
)
from booksort.vision.openrouter_client import _extract_openrouter_text

_LOG = logging.getLogger("booksort.vision.gemini_vision")



_SLIMS_WEB_ENRICH_PROMPT = (
    "Chuyên viên biên mục thư viện SLiMS. Bạn được cung cấp ảnh bìa cuốn sách, thông tin đã đọc từ bìa và 'Kết quả tìm kiếm web'.\n"
    "CHỈ trích xuất các trường có căn cứ rõ ràng từ 'Kết quả tìm kiếm web' hoặc nhìn thấy trực tiếp trên ảnh bìa. "
    "TUYỆT ĐỐI KHÔNG nội suy từ trí nhớ, KHÔNG đoán, KHÔNG tự bịa bất kỳ thông tin nào; trường nào không có trong kết quả tìm kiếm hoặc trên bìa thì để chuỗi rỗng \"\".\n"
    "Quy tắc bắt buộc:\n"
    "- NẾU thông tin đầu vào ghi 'Chương trình: ct2006' (SGK chương trình cũ trước 2022) hoặc bìa là ấn bản cũ trước tái bản: CHỈ lấy thông tin đúng ấn bản cũ đó (TUYỆT ĐỐI KHÔNG lấy tác giả, năm XB hay giá bìa của bộ Kết nối tri thức / Chân trời sáng tạo / Cánh diều hoặc bản tái bản mới).\n"
    "- 'tac_gia_chinh': CHỈ ghi 1 tên người có mặt trong snippet hoặc trên bìa (không kèm học hàm/chức danh).\n"
    "- 'dong_tac_gia': các đồng tác giả/chủ biên khác có mặt trong snippet hoặc trên bìa, cách nhau bởi dấu phẩy (không lặp lại tác giả chính).\n"
    "- 'so_trang': chỉ ghi số trang có trong snippet (vd '240'); 'kho_co_cm': khổ sách theo cm có trong snippet (vd '14 x 20.5 cm'); 'isbn': chỉ ghi ISBN-13 có trong snippet hoặc trên bìa, tuyệt đối không bịa.\n"
    "- 'gia_bia': ghi số nguyên VNĐ của ĐÚNG 1 cuốn sách lẻ (vd '16200') từ snippet có ghi giá rõ ràng; TUYỆT ĐỐI KHÔNG lấy giá của combo / bộ nhiều cuốn / trọn bộ; riêng sách 'ct2006' tuyệt đối KHÔNG lấy giá bản tái bản CT 2018 mới.\n"
    "- 'nguon_tra_cuu': sao chép NGUYÊN VĂN 1 URL có thật từ 'Kết quả tìm kiếm web' ở trên; nếu không có URL nào trong kết quả tìm kiếm thì để \"\".\n"
    "- Chỉ trả về đúng 1 JSON:\n"
    '{"tac_gia_chinh":"","dong_tac_gia":"","dich_gia":"","nha_xb":"","noi_xb":"","nam_xb":"",'
    '"so_trang":"","kho_co_cm":"","gia_bia":"","isbn":"","ma_pl_ddc":"","nguon_tra_cuu":""}'
)

_SLIMS_WEB_ENRICH_KEYS = (
    "tac_gia_chinh",
    "dong_tac_gia",
    "dich_gia",
    "nha_xb",
    "noi_xb",
    "nam_xb",
    "so_trang",
    "kho_co_cm",
    "gia_bia",
    "isbn",
    "ma_pl_ddc",
    "nguon_tra_cuu",
)
_SEARCH_ENGINE_URL_RE = re.compile(
    r"(?:google\.[^/]+/search|bing\.com/search|duckduckgo\.com|yahoo\.com/search|search\?q=)",
    re.IGNORECASE,
)
_CT2018_SERIES_MARKERS = ("ket noi tri thuc", "chan troi sang tao", "canh dieu", "global success", "ct 2018", "gdpt 2018")
_SERIES_ALIAS_MAP = (
    ("ket noi tri thuc", ("ket noi tri thuc", "kntt")),
    ("chan troi sang tao", ("chan troi sang tao", "ctst")),
    ("canh dieu", ("canh dieu",)),
    ("cung hoc de phat trien", ("cung hoc de phat trien",)),
    ("vi su binh dang", ("vi su binh dang",)),
    ("global success", ("global success",)),
)
_PRICE_EXPLICIT_LABEL_RE = re.compile(
    r"(?:gi[aá]\s*(?:b[iì]a|ni[eê]m\s*y[eế]t|g[oố]c|b[aá]n)|price)\s*[:：]?\s*(\d{1,3}(?:[.,]\d{3})+|\d{4,7})(?!\d)",
    re.IGNORECASE,
)
_PRICE_PREFIX_RE = re.compile(
    r"(?:gi[aá](?:\s*b[iì]a|\s*tham\s*kh[aả]o|\s*b[aá]n)?|price)\s*[:：]?\s*(\d{1,3}(?:[.,]\d{3})+|\d{4,7})(?!\d)",
    re.IGNORECASE,
)
_PRICE_SUFFIX_RE = re.compile(
    r"(?<![\d.-])(\d{1,3}(?:[.,]\d{3})+|\d{4,7})\s*(?:đ|vnđ|vnd|₫)(?![a-zA-ZÀ-ỹĐđ])",
    re.IGNORECASE,
)
_PRICE_GROUPED_D_RE = re.compile(
    r"(?<![\d.-])(\d{1,3}(?:[.,]\d{3})+)\s*d(?![a-zA-ZÀ-ỹĐđ])",
    re.IGNORECASE,
)
_NON_BOOK_PRICE_CTX_RE = re.compile(
    r"(?:mien\s*phi\s*ship|free\s*ship|freeship|phi\s*ship|van\s*chuyen|giao\s*hang|"
    r"don\s*(?:hang\s*)?tu|giam\s*(?:ngay|them|toi\s*da|den)?|voucher|ma\s*giam|"
    r"hoan\s*tien|tiet\s*kiem|khuyen\s*mai|uu\s*dai|chi\s*tu)\s*[:：]?\s*$",
    re.IGNORECASE,
)
_EXPLICIT_PRICE_BEFORE_RE = re.compile(
    r"(?:gia\s*bia|gia\s*niem\s*yet|gia\s*goc|gia\s*ban|price)\s*[:：]?\s*$",
    re.IGNORECASE,
)


def _is_non_book_price_context(text: str, match_start: int) -> bool:
    prefix_raw = str(text[max(0, match_start - 48) : match_start] or "").strip().lower().replace("đ", "d")
    prefix_n = "".join(
        ch for ch in unicodedata.normalize("NFD", prefix_raw) if unicodedata.category(ch) != "Mn"
    )
    prefix_n = re.sub(r"\s+", " ", prefix_n).strip()
    if not prefix_n:
        return False
    if _EXPLICIT_PRICE_BEFORE_RE.search(prefix_n):
        return False
    return bool(_NON_BOOK_PRICE_CTX_RE.search(prefix_n))


def _snippet_confirms_series_for_isbn(sn: dict, comb_n: str, q_series: str, init_author: str, bl=None) -> bool:
    if not q_series:
        return True
    if str(sn.get("source") or "").strip() == "PPDVN-Verified":
        return True
    c_series = _detect_series_key(comb_n)
    if c_series:
        return c_series == q_series
    if bl is not None:
        auth_n = re.sub(r"[^a-z0-9]+", " ", bl._norm(init_author)).strip()
    else:
        auth_n = re.sub(r"[^a-z0-9]+", " ", str(init_author or "").lower()).strip()
    if auth_n and len(auth_n.split()) >= 2:
        comb_sp = re.sub(r"[^a-z0-9]+", " ", comb_n).strip()
        if re.search(rf"(?<![a-z0-9]){re.escape(auth_n)}(?![a-z0-9])", comb_sp):
            return True
    return False


def _valid_isbn13_chk(digs: str) -> bool:
    if len(digs) != 13 or not digs.isdigit() or not digs.startswith(("978", "979")):
        return False
    if digs == "9786040000000" or "000000" in digs:
        return False
    s = sum(int(d) * (1 if idx % 2 == 0 else 3) for idx, d in enumerate(digs[:12]))
    return ((10 - (s % 10)) % 10) == int(digs[12])


def _isbn_matches_publisher(isbn_digits: str, publisher: str) -> bool:
    digs = re.sub(r"[^0-9]", "", str(isbn_digits or ""))
    if len(digs) != 13:
        return True
    pub_raw = str(publisher or "").strip().lower().replace("đ", "d")
    pub_norm = "".join(
        ch for ch in unicodedata.normalize("NFD", pub_raw) if unicodedata.category(ch) != "Mn"
    )
    pub_norm = re.sub(r"\s+", " ", pub_norm).strip()
    if digs.startswith("978128") and not any(
        tok in pub_norm for tok in ("ebook", "e-book", "proquest", "ebrary", "myilibrary")
    ):
        return False
    if not pub_norm or not digs.startswith("978604"):
        return True
    if "giao duc" in pub_norm:
        return digs.startswith("9786040")
    if "kim dong" in pub_norm:
        return digs.startswith("9786042")
    if "nxb tre" in pub_norm or "nha xuat ban tre" in pub_norm:
        return digs.startswith("9786041")
    if "van hoc" in pub_norm and digs.startswith(("9786040", "9786041", "9786042")):
        return False
    return True


def _parse_price_vnd_safe(val) -> int:
    if val is None or isinstance(val, bool):
        return 0
    if isinstance(val, (int, float)):
        v = int(round(val))
        return v if 1000 <= v <= 5000000 else 0
    s = str(val).strip()
    if not s:
        return 0
    s = re.sub(r"[.,]\d{1,2}(?=\s*(?:đ|vnđ|vnd|₫)?$)", "", s, flags=re.IGNORECASE)
    digits = re.sub(r"[^\d]", "", s)
    if not digits:
        return 0
    v = int(digits)
    return v if 1000 <= v <= 5000000 else 0


def _detect_series_key(norm_txt: str) -> str:
    if not norm_txt:
        return ""
    for canon, aliases in _SERIES_ALIAS_MAP:
        for al in aliases:
            if len(al) <= 4:
                if re.search(rf"\b{re.escape(al)}\b", norm_txt):
                    return canon
            elif al in norm_txt:
                return canon
    return ""


def _strip_parentheticals(text: str) -> str:
    """Remove `(...)` segments in strict O(n) time without regex backtracking."""
    s = str(text or "")
    if "(" not in s:
        return s
    out: list[str] = []
    i = 0
    n = len(s)
    while i < n:
        open_idx = s.find("(", i)
        if open_idx == -1:
            out.append(s[i:])
            break
        close_idx = s.find(")", open_idx + 1)
        if close_idx == -1:
            out.append(s[i:])
            break
        out.append(s[i:open_idx])
        out.append(" ")
        i = close_idx + 1
    return "".join(out)


def _compact_digit_separators(text: str) -> str:
    """Remove `-` and whitespace runs strictly between digits in O(n) time."""
    parts = re.split(r"([-\s]+)", text)
    if len(parts) < 3:
        return text
    out = [parts[0]]
    for idx in range(1, len(parts) - 1, 2):
        sep = parts[idx]
        nxt = parts[idx + 1]
        prev = parts[idx - 1]
        if not (prev and nxt and prev[-1].isdigit() and nxt[0].isdigit()):
            out.append(sep)
        out.append(nxt)
    return "".join(out)


def _filter_grounded_snippets(snippets_list: list[dict], init: dict, bl=None) -> list[dict]:
    if not snippets_list:
        return []
    if bl is None:
        from booksort.data import book_lookup as bl

    init_d = init if isinstance(init, dict) else {}
    init_title_raw = str(init_d.get("title") or "").strip()
    init_title_n = bl._norm(init_title_raw)
    init_title_base_raw = _strip_parentheticals(init_title_raw).strip()
    init_title_base_n = init_title_n if init_title_base_raw == init_title_raw else (bl._norm(init_title_base_raw) or init_title_n)
    init_toks = [t for t in init_title_base_n.split() if len(t) >= 2 or t.isdigit()]
    init_tok_set = set(init_toks)
    init_curr = str(init_d.get("chuong_trinh") or "").strip().lower()
    init_series_n = bl._norm(str(init_d.get("bo_sach") or ""))
    q_series = _detect_series_key(init_series_n) or _detect_series_key(init_title_n)
    init_is_bundle = bool(bl._VN_BUNDLE_RE.search(init_title_n))

    kept: list[dict] = []
    for sn in snippets_list:
        if not isinstance(sn, dict):
            continue
        link = str(sn.get("link") or "").strip()
        if link and _SEARCH_ENGINE_URL_RE.search(link):
            continue
        sn_src = str(sn.get("source") or "").strip()
        cand_title = str(sn.get("title") or "").strip()
        cand_snip = str(sn.get("snippet") or "").strip()
        cand_title_n = bl._norm(cand_title)
        cand_title_base_raw = _strip_parentheticals(cand_title)
        cand_title_base_n = cand_title_n if cand_title_base_raw == cand_title else (bl._norm(cand_title_base_raw) or cand_title_n)
        comb_n = bl._norm(f"{cand_title} {cand_snip}")
        if not comb_n:
            continue
        if bl._VN_BUNDLE_RE.search(comb_n) and not init_is_bundle:
            continue
        if init_title_n and cand_title_n and bl._has_book_match_conflict(init_title_n[:512], cand_title_n[:512]):
            continue
        if (
            init_title_base_n
            and init_title_base_n != init_title_n
            and cand_title_n
            and bl._has_book_match_conflict(init_title_base_n[:512], cand_title_n[:512])
        ):
            continue
        c_series = _detect_series_key(comb_n)
        if init_curr == "ct2006" and (bool(c_series) or any(mk in comb_n for mk in _CT2018_SERIES_MARKERS) or re.search(r"\b(?:kntt|ctst)\b", comb_n)):
            continue
        if init_curr == "ct2018" and re.search(r"\b(199\d|200\d|201[0-7])\b", comb_n) and "2018" not in comb_n and not c_series and not any(mk in comb_n for mk in _CT2018_SERIES_MARKERS):
            continue
        if q_series and c_series and c_series != q_series:
            continue
        if sn_src != "PPDVN-Verified" and init_toks and cand_title_n:
            cand_toks_list = [t for t in cand_title_base_n.split() if len(t) >= 2 or t.isdigit()]
            cand_tok_set = set(cand_toks_list)
            init_cov = sum(1 for t in init_toks if t in cand_tok_set) / len(init_toks)
            cand_cov = (sum(1 for t in cand_toks_list if t in init_tok_set) / len(cand_toks_list)) if cand_toks_list else 0.0
            if init_cov < 0.60 and not (len(cand_toks_list) >= 2 and cand_cov >= 0.60):
                continue
        kept.append(sn)
    return kept


def _sanitize_web_enrich_fields(
    data: dict,
    snippets: list[dict] | None,
    init: dict | None,
    used_live_search: bool = False,
    fallback_isbn: str = "",
) -> dict:
    from booksort.data import book_lookup as _bl

    raw_d = data if isinstance(data, dict) else {}
    init_d = init if isinstance(init, dict) else {}
    sn_list = [s for s in (snippets or []) if isinstance(s, dict)]

    def _norm_author_entry(val: str, hint: str = "") -> str:
        s = " ".join(str(val or "").split()).strip()
        if not s:
            return ""
        s = re.sub(r"\([^)]*\)", "", s).strip(" ,;.-:")
        if not s:
            return ""
        try:
            from booksort.library import standards as _ls
            return _ls.normalize_vn_author_name(s, hint_author=hint)
        except ImportError:
            return s

    out = {k: str(raw_d.get(k) or "").strip() for k in _SLIMS_WEB_ENRICH_KEYS}
    init_author = str(init_d.get("author") or "").strip()
    init_curr = str(init_d.get("chuong_trinh") or "").strip().lower()
    is_single_tb = (
        init_d.get("la_sgk") is not False
        and (
            init_d.get("la_sgk") is True
            or init_curr in ("ct2006", "ct2018")
            or bool(str(init_d.get("bo_sach") or "").strip())
        )
    )

    # Luôn chuẩn hóa & kiểm tra định dạng / ngưỡng an toàn (kể cả khi used_live_search=True)
    if out["nguon_tra_cuu"]:
        u = out["nguon_tra_cuu"]
        if _SEARCH_ENGINE_URL_RE.search(u) or not u.lower().startswith(("http://", "https://")):
            out["nguon_tra_cuu"] = ""

    if out["isbn"]:
        digs = re.sub(r"[^0-9X]", "", out["isbn"].upper())
        isbn_pub = str(init_d.get("publisher") or out.get("nha_xb") or "")
        out["isbn"] = digs if (_valid_isbn13_chk(digs) and _isbn_matches_publisher(digs, isbn_pub)) else ""

    if out["ma_pl_ddc"]:
        if not re.fullmatch(r"\d{3}(?:\.\d+)?", out["ma_pl_ddc"]):
            out["ma_pl_ddc"] = ""

    if out["gia_bia"]:
        p_int = _parse_price_vnd_safe(out["gia_bia"])
        if p_int <= 0 or (is_single_tb and p_int > 50000):
            out["gia_bia"] = ""
        else:
            out["gia_bia"] = str(p_int)

    if out["nam_xb"]:
        m_y = re.search(r"\b(19\d{2}|20\d{2})\b", out["nam_xb"])
        if not m_y:
            out["nam_xb"] = ""
        else:
            yi = int(m_y.group(1))
            if init_curr == "ct2006" and not (2006 <= yi <= 2023) or init_curr == "ct2018" and not (2020 <= yi <= 2030):
                out["nam_xb"] = ""
            else:
                out["nam_xb"] = str(yi)

    if out["so_trang"]:
        m_pg = re.search(r"\b(\d{1,5})\b", out["so_trang"])
        if not m_pg or not (1 <= int(m_pg.group(1)) <= 5000):
            out["so_trang"] = ""
        else:
            out["so_trang"] = m_pg.group(1)

    if used_live_search:
        if out["tac_gia_chinh"]:
            out["tac_gia_chinh"] = _norm_author_entry(out["tac_gia_chinh"], hint=init_author)
        if out["dong_tac_gia"]:
            seen_co: set[str] = set()
            for excl in (out["tac_gia_chinh"], init_author):
                en = _bl._norm(excl)
                if en:
                    seen_co.add(en)
            kept_co: list[str] = []
            for part in re.split(r"[,;]+", out["dong_tac_gia"]):
                na = _norm_author_entry(part, hint=init_author)
                nan = _bl._norm(na)
                if na and nan and nan not in seen_co:
                    seen_co.add(nan)
                    kept_co.append(na)
            out["dong_tac_gia"] = ", ".join(kept_co)
        return out

    # Chế độ grounded snippets (used_live_search=False): mọi trường phải có căn cứ từ snippets hoặc init
    raw_sn_parts: list[str] = []
    snippet_links: set[str] = set()
    labeled_prices: set[int] = set()
    explicit_prices: set[int] = set()
    series_confirmed_isbn_parts: list[str] = []
    extra_author_phrases: list[str] = []
    init_title_n = _bl._norm(str(init_d.get("title") or ""))
    init_series_n = _bl._norm(str(init_d.get("bo_sach") or ""))
    q_series = _detect_series_key(init_series_n) or _detect_series_key(init_title_n)
    init_is_bundle = bool(_bl._VN_BUNDLE_RE.search(init_title_n))

    for sn in sn_list:
        s_title = str(sn.get("title") or "").strip()
        s_body = str(sn.get("snippet") or "").strip()
        s_src = str(sn.get("source") or "").strip()
        s_link = str(sn.get("link") or "").strip()
        if s_link:
            snippet_links.add(s_link)
        raw_sn_parts.append(f"{s_title} {s_body} {s_src}")

        comb_sn_n = _bl._norm(f"{s_title} {s_body}")
        if _snippet_confirms_series_for_isbn(sn, comb_sn_n, q_series, init_author, _bl):
            series_confirmed_isbn_parts.append(f"{s_title} {s_body}")
        if not (_bl._VN_BUNDLE_RE.search(comb_sn_n) and not init_is_bundle):
            raw_sn_txt = f"{s_title} {s_body}"
            for rx, is_exp in (
                (_PRICE_EXPLICIT_LABEL_RE, True),
                (_PRICE_PREFIX_RE, False),
                (_PRICE_SUFFIX_RE, False),
                (_PRICE_GROUPED_D_RE, False),
            ):
                for m_p in rx.finditer(raw_sn_txt):
                    if _is_non_book_price_context(raw_sn_txt, m_p.start()):
                        continue
                    pv = _parse_price_vnd_safe(m_p.group(1))
                    if pv > 0:
                        labeled_prices.add(pv)
                        if is_exp:
                            explicit_prices.add(pv)
            for pv_raw in (sn.get("price"), (sn.get("detail") or {}).get("price_vnd") if isinstance(sn.get("detail"), dict) else None):
                pv = _parse_price_vnd_safe(pv_raw)
                if pv > 0:
                    labeled_prices.add(pv)
                    explicit_prices.add(pv)

        for m_au in re.finditer(r"(?:Tác giả|Đồng tác giả|Chủ biên|Dịch giả)\s*[:：]\s*([^|\n]+)", s_body, flags=re.IGNORECASE):
            seg = m_au.group(1).strip()
            na_seg = _norm_author_entry(seg, hint=init_author)
            if na_seg:
                extra_author_phrases.append(na_seg)
            for sub in re.split(r"[;]+", seg):
                na_sub = _norm_author_entry(sub, hint=init_author)
                if na_sub:
                    extra_author_phrases.append(na_sub)

    raw_init_parts = [
        str(init_d.get(k) or "").strip()
        for k in ("title", "author", "dong_tac_gia", "publisher", "bo_sach", "isbn", "publish_year", "page_count", "size_cm")
    ]
    raw_corpus = " | ".join(p for p in (raw_sn_parts + raw_init_parts) if p)
    norm_corpus = _bl._norm(raw_corpus)
    norm_corpus_sp = re.sub(r"[^a-z0-9]+", " ", norm_corpus).strip()
    author_corpus_sp = re.sub(
        r"[^a-z0-9]+",
        " ",
        _bl._norm(raw_corpus + " " + " ".join(extra_author_phrases)),
    ).strip()
    digit_corpus = _compact_digit_separators(f"{raw_corpus} {fallback_isbn}")
    isbn_digit_corpus = (
        _compact_digit_separators(
            " | ".join(series_confirmed_isbn_parts + [str(init_d.get("isbn") or ""), fallback_isbn])
        )
        if q_series
        else digit_corpus
    )

    def _phrase_grounded(val: str, corpus_sp: str, min_tokens: int = 2) -> bool:
        vn = re.sub(r"[^a-z0-9]+", " ", _bl._norm(val)).strip()
        if not vn or len(vn.split()) < min_tokens:
            return False
        return bool(re.search(rf"(?<![a-z0-9]){re.escape(vn)}(?![a-z0-9])", corpus_sp))

    # 1. nguon_tra_cuu
    if out["nguon_tra_cuu"] and out["nguon_tra_cuu"] not in snippet_links:
        out["nguon_tra_cuu"] = ""

    # 2. isbn
    if out["isbn"]:
        digs = out["isbn"]
        if not re.search(rf"(?<!\d){re.escape(digs)}(?!\d)", isbn_digit_corpus):
            out["isbn"] = ""

    # 3. gia_bia
    if out["gia_bia"]:
        p_int = int(out["gia_bia"])
        if p_int not in labeled_prices or is_single_tb and p_int > 32000 and p_int not in explicit_prices:
            out["gia_bia"] = ""

    # 4. tac_gia_chinh & dong_tac_gia & dich_gia
    if out["tac_gia_chinh"]:
        cand_a = _norm_author_entry(out["tac_gia_chinh"], hint=init_author)
        if _phrase_grounded(cand_a, author_corpus_sp, min_tokens=2):
            out["tac_gia_chinh"] = cand_a
        else:
            out["tac_gia_chinh"] = ""

    if out["dong_tac_gia"]:
        seen_co_g: set[str] = set()
        for excl in (out["tac_gia_chinh"], init_author):
            en = _bl._norm(excl)
            if en:
                seen_co_g.add(en)
        kept_co_g: list[str] = []
        for part in re.split(r"[,;]+", out["dong_tac_gia"]):
            na = _norm_author_entry(part, hint=init_author)
            nan = _bl._norm(na)
            if na and nan and nan not in seen_co_g and _phrase_grounded(na, author_corpus_sp, min_tokens=2):
                seen_co_g.add(nan)
                kept_co_g.append(na)
        out["dong_tac_gia"] = ", ".join(kept_co_g)

    if out["dich_gia"]:
        kept_tr: list[str] = []
        seen_tr: set[str] = set()
        for part in re.split(r"[,;]+", out["dich_gia"]):
            na = _norm_author_entry(part)
            nan = _bl._norm(na)
            if na and nan and nan not in seen_tr and _phrase_grounded(na, author_corpus_sp, min_tokens=2):
                seen_tr.add(nan)
                kept_tr.append(na)
        out["dich_gia"] = ", ".join(kept_tr)

    # 5. so_trang, nam_xb, kho_co_cm, ma_pl_ddc
    if out["so_trang"]:
        pg = out["so_trang"]
        if not re.search(rf"(?<!\d){re.escape(pg)}(?!\d)", raw_corpus):
            out["so_trang"] = ""

    if out["nam_xb"]:
        yr = out["nam_xb"]
        if not re.search(rf"(?<!\d){re.escape(yr)}(?!\d)", raw_corpus):
            out["nam_xb"] = ""

    if out["kho_co_cm"]:
        nums = re.findall(r"\d+(?:[.,]\d+)?", out["kho_co_cm"])
        corpus_dot = raw_corpus.replace(",", ".")
        if not nums or not all(
            re.search(rf"(?<![\d.]){re.escape(n.replace(',', '.'))}(?![\d.])", corpus_dot)
            for n in nums
        ):
            out["kho_co_cm"] = ""

    if out["ma_pl_ddc"]:
        ddc = out["ma_pl_ddc"]
        if not re.search(rf"(?<![\d.]){re.escape(ddc)}(?![\d.])", raw_corpus):
            out["ma_pl_ddc"] = ""

    # 6. nha_xb & noi_xb
    if out["nha_xb"]:
        nx_n = re.sub(r"[^a-z0-9]+", " ", _bl._norm(out["nha_xb"])).strip()
        nx_core = re.sub(r"^(?:nha xuat ban|nxb)\s+", "", nx_n).strip()
        is_gdvn_out = "giao duc" in nx_n
        gdvn_ok = is_gdvn_out and any(k in norm_corpus_sp for k in ("giao duc", "nxbgd", "gdvn"))
        if not gdvn_ok and not (nx_core and len(nx_core) >= 3 and re.search(rf"(?<![a-z0-9]){re.escape(nx_core)}(?![a-z0-9])", norm_corpus_sp)):
            out["nha_xb"] = ""

    if out["noi_xb"]:
        loc_n = re.sub(r"[^a-z0-9]+", " ", _bl._norm(out["noi_xb"])).strip()
        if not loc_n or not re.search(rf"(?<![a-z0-9]){re.escape(loc_n)}(?![a-z0-9])", norm_corpus_sp):
            out["noi_xb"] = ""

    return out


def _parse_json_dict_safe(raw_text: str) -> dict | None:
    cleaned = re.sub(r"<think>.*?</think>", "", raw_text or "", flags=re.S).strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.I)
    if cleaned.endswith("```"):
        cleaned = cleaned[:-3].rstrip()
    try:
        data = json.loads(cleaned)
        return data if isinstance(data, dict) else None
    except (json.JSONDecodeError, ValueError, TypeError):
        m_j = re.search(r"\{.*\}", cleaned, flags=re.S)
        if m_j:
            try:
                data = json.loads(m_j.group(0))
                return data if isinstance(data, dict) else None
            except (json.JSONDecodeError, ValueError, TypeError):
                return None
    return None


def enrich_slims_with_web_search(
    frame,
    initial_fields: dict | None = None,
    cfg: dict | None = None,
    timeout: float = 25.0,
    post_fn=None,
    search_backend: str | None = None,
    bypass_cache: bool = False,
    snippets: list[dict] | None = None,
) -> dict:
    """
    Dùng AI kết hợp Web Search (Serper.dev, Free Search Tiki+GBooks+DDG, hoặc Gemini/OpenRouter)
    để trích xuất có căn cứ tác giả, đồng tác giả, NXB, năm XB, số trang, khổ cỡ cho cuốn sách giống bìa.
    """
    t0 = time.time()
    conf = cfg if isinstance(cfg, dict) else load_app_config()
    provider = str(conf.get("cloud_provider") or "gemini").strip().lower()
    or_key = str(conf.get("openrouter_api_key") or "").strip()
    raw_or_mod = str(conf.get("slims_openrouter_model") or conf.get("openrouter_model") or "").strip()
    or_mod = DEFAULT_SLIMS_OPENROUTER_MODEL if (not raw_or_mod or "decision" in raw_or_mod.lower()) else raw_or_mod
    gm_key = str(conf.get("gemini_api_key") or "").strip()
    gm_mod = str(conf.get("gemini_model") or "").strip().replace("models/", "")
    slims_gm_mod = str(conf.get("slims_gemini_model") or "").strip().replace("models/", "")
    eff_gm_mod = slims_gm_mod or gm_mod or DEFAULT_GEMINI_MODEL
    serper_key = str(conf.get("serper_api_key") or "").strip()
    eff_backend = str(search_backend or conf.get("web_search_backend") or "auto").strip().lower()

    init = initial_fields if isinstance(initial_fields, dict) else {}
    has_explicit_snippets = snippets is not None
    explicit_snippets_in = [dict(s) for s in snippets if isinstance(s, dict)] if has_explicit_snippets else []
    cache_obj = None
    cache_key = ""
    if post_fn is None and not has_explicit_snippets and not bypass_cache and str(init.get("title") or "").strip():
        try:
            from booksort.data import book_lookup as _bl
            cache_obj = _bl.get_default_cache()
            cache_key = "slims_web::v4::" + "::".join(
                _bl._norm(str(init.get(k) or ""))
                for k in ("title", "publisher", "chuong_trinh", "author", "isbn", "bo_sach", "publish_year")
            )
            cached_w = cache_obj.get(cache_key)
            if isinstance(cached_w, dict) and cached_w.get("ok") and isinstance(cached_w.get("fields"), dict):
                return dict(cached_w, via=f"{cached_w.get('via', 'Web')} (Cache)")
        except (ImportError, OSError, ValueError, TypeError, AttributeError, RuntimeError):
            cache_obj = None
    hints = []
    for k, lbl in (("title", "Nhan đề"), ("author", "Tác giả"), ("chuong_trinh", "Chương trình"), ("bo_sach", "Bộ sách"), ("publisher", "NXB"), ("isbn", "ISBN"), ("publish_year", "Năm XB")):
        v = str(init.get(k) or "").strip()
        if v:
            hints.append(f"{lbl}: {v}")
    hint_txt = " | ".join(hints) if hints else "Chưa rõ tên sách"

    snippets_list: list[dict] = []
    snippet_src = ""
    fallback_isbn = ""

    if has_explicit_snippets or (post_fn is None and eff_backend in ("auto", "serper", "free", "vn_book_api")):
        try:
            from booksort.data import book_lookup as _bl
            if has_explicit_snippets:
                snippets_list = explicit_snippets_in
                snippet_src = "Snippets" if snippets_list else ""
            else:
                q_parts = [str(init.get("title") or "").strip()]
                if init.get("bo_sach"):
                    q_parts.append(str(init["bo_sach"]).strip())
                if init.get("publisher"):
                    q_parts.append(str(init["publisher"]).strip())
                if init.get("author"):
                    q_parts.append(str(init["author"]).strip())
                if str(init.get("chuong_trinh") or "").strip().lower() == "ct2006":
                    q_parts.append("NXB Giáo dục cũ")
                q_str = " ".join(p for p in q_parts if p).strip()
                if q_str:
                    if eff_backend == "serper":
                        if serper_key:
                            snippets_list = _bl.search_web_snippets_serper(f"{q_str} sách tác giả NXB năm xuất bản", serper_key, num=4, timeout=3.0)
                            snippet_src = "Serper"
                    elif eff_backend in ("free", "vn_book_api"):
                        snippets_list = _bl.vietnam_book_search(
                            title=str(init.get("title") or ""),
                            publisher=str(init.get("publisher") or ""),
                            author=str(init.get("author") or ""),
                            curriculum=str(init.get("chuong_trinh") or ""),
                            timeout=1.25,
                            use_cache=(not bypass_cache),
                        )
                        snippet_src = "VNBookAPI"
                    else:  # auto: chạy song song VNBookAPI + SerperISBN cho sách VN chưa có ISBN
                        _q_norm = _bl._norm(q_str)
                        is_vn_s = any(ord(ch) > 127 for ch in q_str) or any(
                            kw in _q_norm for kw in ("vat li", "vat ly", "hoa hoc", "sinh hoc", "toan ", "ngu van", "lich su", "dia li", "dia ly", "tin hoc", "cong nghe", "tieng viet", "tieng anh", "gdcd", "giao duc")
                        )
                        need_isbn_par = bool(serper_key and not str(init.get("isbn") or "").strip() and is_vn_s)
                        include_ppdvn_in_enrich = bool(conf.get("slims_enrich_include_ppdvn", False))
                        if need_isbn_par:
                            from concurrent.futures import ThreadPoolExecutor as _TPEW
                            isbn_prefix = "978-604-0" if "giao duc" in _bl._norm(str(init.get("publisher") or "")) else "978"
                            isbn_q = f'{init.get("title", "")} {init.get("bo_sach") or init.get("publisher") or ""} ISBN {isbn_prefix}'.strip()
                            ppdvn_to = min(1.5, max(0.8, float(timeout or 5.5) * 0.35))
                            with _TPEW(max_workers=3 if include_ppdvn_in_enrich else 2) as _pw:
                                _fv = _pw.submit(
                                    _bl.vietnam_book_search,
                                    title=str(init.get("title") or ""),
                                    publisher=str(init.get("publisher") or ""),
                                    author=str(init.get("author") or ""),
                                    curriculum=str(init.get("chuong_trinh") or ""),
                                    timeout=1.25,
                                    use_cache=(not bypass_cache),
                                    include_ppdvn=False,
                                )
                                _fp = _pw.submit(
                                    _bl.lookup_ppdvn,
                                    str(init.get("title") or ""),
                                    ppdvn_to,
                                    None,
                                    str(init.get("publisher") or ""),
                                    str(init.get("author") or ""),
                                    (not bypass_cache),
                                ) if include_ppdvn_in_enrich else None
                                _fs = _pw.submit(_bl.search_web_snippets_serper, isbn_q, serper_key, 4, 2.2)
                                try:
                                    snippets_list = _fv.result() or []
                                except (requests.RequestException, OSError, RuntimeError, ValueError, TypeError, AttributeError, KeyError):
                                    snippets_list = []
                                if _fp is not None:
                                    try:
                                        pp_res = _fp.result() or {}
                                    except (requests.RequestException, OSError, RuntimeError, ValueError, TypeError, AttributeError, KeyError):
                                        pp_res = {}
                                else:
                                    pp_res = {}
                                try:
                                    s_isbn = _fs.result() or []
                                except (requests.RequestException, OSError, RuntimeError, ValueError, TypeError, AttributeError, KeyError):
                                    s_isbn = []
                            if isinstance(pp_res, dict) and pp_res.get("found"):
                                pp_sn = {
                                    "source": "PPDVN-Verified",
                                    "title": str(pp_res.get("title") or ""),
                                    "snippet": " | ".join(
                                        x for x in (
                                            f"ISBN: {pp_res.get('isbn')}" if pp_res.get("isbn") else "",
                                            f"Tác giả: {', '.join(pp_res.get('authors') or [])}" if pp_res.get("authors") else "",
                                            f"NXB: {pp_res.get('publisher')}" if pp_res.get("publisher") else "",
                                            f"Năm XB: {pp_res.get('publish_year')}" if pp_res.get("publish_year") else "",
                                        ) if x
                                    ),
                                    "link": "",
                                }
                                snippets_list = [pp_sn] + list(snippets_list)
                            if s_isbn:
                                if snippets_list:
                                    snippets_list = [snippets_list[0]] + list(s_isbn[:2]) + list(snippets_list[1:])
                                    snippet_src = "VNBookAPI+SerperISBN"
                                else:
                                    snippets_list = list(s_isbn)
                                    snippet_src = "Serper"
                            elif snippets_list:
                                snippet_src = "VNBookAPI"
                        else:
                            snippets_list = _bl.vietnam_book_search(
                                title=str(init.get("title") or ""),
                                publisher=str(init.get("publisher") or ""),
                                author=str(init.get("author") or ""),
                                curriculum=str(init.get("chuong_trinh") or ""),
                                timeout=1.25,
                                use_cache=(not bypass_cache),
                                include_ppdvn=include_ppdvn_in_enrich,
                            )
                            if snippets_list:
                                snippet_src = "VNBookAPI"
                            elif serper_key:
                                snippets_list = _bl.search_web_snippets_serper(f"{q_str} sách tác giả NXB năm xuất bản ISBN", serper_key, num=4, timeout=3.0)
                                if snippets_list:
                                    snippet_src = "Serper"

            snippets_list = _filter_grounded_snippets(snippets_list, init, _bl)
            _q_series_fb = _detect_series_key(_bl._norm(str(init.get("bo_sach") or ""))) or _detect_series_key(
                _bl._norm(str(init.get("title") or ""))
            )
            _init_auth_fb = str(init.get("author") or "").strip()
            for _si in snippets_list:
                _txt = f"{_si.get('title') or ''} {_si.get('snippet') or ''}"
                if not _snippet_confirms_series_for_isbn(_si, _bl._norm(_txt), _q_series_fb, _init_auth_fb, _bl):
                    continue
                for _m in re.findall(r"(?<!\d)(97[89](?:[-\s]?\d){10})(?!\d)", _txt):
                    _dig = re.sub(r"[^0-9]", "", _m)
                    if _valid_isbn13_chk(_dig) and _isbn_matches_publisher(_dig, str(init.get("publisher") or "")):
                        fallback_isbn = _dig
                        break
                if fallback_isbn:
                    break
            snippet_txt = _bl.format_web_snippets_for_prompt(snippets_list, max_chars=2200) if snippets_list else ""
        except (ImportError, requests.RequestException, OSError, RuntimeError, ValueError, TypeError, AttributeError, KeyError):
            snippets_list = []
            snippet_txt = ""
    else:
        snippet_txt = ""

    if eff_backend in ("auto", "free", "vn_book_api", "serper") and (post_fn is None or has_explicit_snippets) and not snippet_txt:
        return {
            "ok": False,
            "fields": {},
            "t_api_ms": int((time.time() - t0) * 1000),
            "via": "Không có snippet xác thực",
            "error": "no_grounded_snippets",
            "snippet_count": 0,
        }

    det_fields: dict = {}
    if snippets_list and eff_backend in ("auto", "free", "vn_book_api", "serper"):
        try:
            from booksort.vision.slims_fast_extract import (
                extract_structured_fields_from_snippets as _det_extract,
                needs_llm_fallback as _det_needs_llm,
            )
            det_fields = _det_extract(snippets_list, init)
            has_det_val = any(
                str(det_fields.get(k) or "").strip()
                for k in _SLIMS_WEB_ENRICH_KEYS
                if k != "nguon_tra_cuu"
            )
            if has_det_val and not _det_needs_llm(det_fields, init, snippets_list):
                det_out = {
                    "ok": True,
                    "fields": det_fields,
                    "t_api_ms": int((time.time() - t0) * 1000),
                    "via": f"Deterministic ({snippet_src or eff_backend})",
                    "error": "",
                    "snippet_count": len(snippets_list),
                    "snippet_backend": snippet_src or eff_backend,
                    "used_deterministic": True,
                }
                if not bypass_cache and not has_explicit_snippets and cache_obj is not None and cache_key:
                    cache_obj.put(cache_key, det_out, ttl=30.0 * 86400.0)
                return det_out
        except (ImportError, RuntimeError, ValueError, TypeError, AttributeError, KeyError):
            det_fields = {}

    if snippet_txt:
        user_txt = (
            f"Thông tin đã đọc từ bìa: {hint_txt}.\n"
            f"Kết quả tìm kiếm web:\n{snippet_txt}\n\n"
            "Hãy đối chiếu ảnh bìa với kết quả tìm kiếm trên và trả JSON bổ sung."
        )
    else:
        user_txt = f"Thông tin đã đọc từ bìa: {hint_txt}. Hãy tìm đúng cuốn sách giống ảnh bìa này trên web và trả JSON bổ sung."

    img_url_obj = None
    b64_jpeg = ""
    _need_img_for_disambig = (
        not snippet_txt
        or not str(init.get("title") or "").strip()
    )
    if frame is not None and _need_img_for_disambig:
        jpeg_bytes, _, _ = extract_and_encode_roi(frame, roi_mode="full", max_dim=640, min_dim=384, jpeg_quality=75, sharpen=True)
        if jpeg_bytes:
            b64_jpeg = base64.b64encode(jpeg_bytes).decode("ascii")
            img_url_obj = {"url": f"data:image/jpeg;base64,{b64_jpeg}"}

    sender = post_fn or _GEMINI_SESSION.post

    def _remaining_timeout() -> float:
        total_budget = float(timeout or 25.0)
        elapsed = max(0.0, time.time() - t0)
        return max(3.0, total_budget - elapsed)

    def _call_openrouter_web(use_plugin: bool) -> dict:
        if not or_key:
            return {"ok": False, "fields": {}, "via": "Thiếu OpenRouter Key", "error": "no key"}
        content = [{"type": "text", "text": user_txt}]
        if img_url_obj is not None and _need_img_for_disambig:
            content.append({"type": "image_url", "image_url": img_url_obj})
        payload = {
            "model": or_mod,
            "temperature": 0.0,
            "max_tokens": 400,
            "reasoning": {"effort": "none"},
            "messages": [
                {"role": "system", "content": _SLIMS_WEB_ENRICH_PROMPT},
                {"role": "user", "content": content},
            ],
        }
        if use_plugin:
            payload["plugins"] = [{"id": "web", "max_results": 1}]
        else:
            payload["response_format"] = {"type": "json_object"}
        headers = {
            "Authorization": f"Bearer {or_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "https://booksort.local",
            "X-Title": "BookSort AI",
        }
        try:
            resp = sender(OPENROUTER_API_URL, headers=headers, json=payload, timeout=_remaining_timeout())
            ms = int((time.time() - t0) * 1000)
            status = int(getattr(resp, "status_code", 500) or 500)
            if status >= 400:
                return {"ok": False, "fields": {}, "t_api_ms": ms, "via": f"OpenRouter Web HTTP {status}", "error": f"HTTP {status}"}
            rj = resp.json()
            raw_text, ext_err = _extract_openrouter_text(rj)
            if ext_err:
                return {"ok": False, "fields": {}, "t_api_ms": ms, "via": "OpenRouter Web lỗi", "error": ext_err}
            data = _parse_json_dict_safe(raw_text)
            if not isinstance(data, dict):
                return {"ok": False, "fields": {}, "t_api_ms": ms, "via": "OpenRouter Web JSON lỗi", "error": "invalid json"}
            if not str(data.get("isbn") or "").strip() and fallback_isbn:
                data["isbn"] = fallback_isbn
            via_lbl = f"{snippet_src}+OR ({or_mod})" if (not use_plugin and snippet_src) else f"OpenRouter Web ({or_mod})"
            return {
                "ok": True,
                "fields": data,
                "t_api_ms": ms,
                "via": via_lbl,
                "error": "",
                "snippet_count": len(snippets_list),
                "snippet_backend": snippet_src or eff_backend,
                "used_or_plugin": bool(use_plugin),
                "_used_live_search": bool(use_plugin),
            }
        except (requests.RequestException, OSError, json.JSONDecodeError, ValueError, TypeError, KeyError, AttributeError, RuntimeError) as e:
            return {"ok": False, "fields": {}, "t_api_ms": int((time.time() - t0) * 1000), "via": "OpenRouter Web lỗi", "error": str(e)}

    def _call_gemini_grounding(use_search_tool: bool = True) -> dict:
        if not gm_key:
            return {"ok": False, "fields": {}, "via": "Thiếu Gemini Key", "error": "no key"}
        parts = [{"text": user_txt}]
        if b64_jpeg and _need_img_for_disambig:
            parts.append({"inline_data": {"mime_type": "image/jpeg", "data": b64_jpeg}})
        gen_cfg = {"temperature": 0.0, "maxOutputTokens": 700}
        if not use_search_tool:
            gen_cfg["responseMimeType"] = "application/json"
        payload = {
            "systemInstruction": {"parts": [{"text": _SLIMS_WEB_ENRICH_PROMPT}]},
            "contents": [{"parts": parts}],
            "generationConfig": gen_cfg,
        }
        if use_search_tool:
            payload["tools"] = [{"google_search": {}}]
        try:
            url = GEMINI_API_URL_TEMPLATE.format(model=eff_gm_mod)
            resp = sender(
                url,
                headers={"x-goog-api-key": gm_key, "Content-Type": "application/json"},
                json=payload,
                timeout=_remaining_timeout(),
            )
            ms = int((time.time() - t0) * 1000)
            status = int(getattr(resp, "status_code", 500) or 500)
            if status >= 400:
                return {"ok": False, "fields": {}, "t_api_ms": ms, "via": f"Gemini Web HTTP {status}", "error": f"HTTP {status}"}
            rj = resp.json()
            raw_text, ext_err = _extract_gemini_text(rj)
            if ext_err:
                return {"ok": False, "fields": {}, "t_api_ms": ms, "via": "Gemini Web lỗi", "error": ext_err}
            data = _parse_json_dict_safe(raw_text)
            if not isinstance(data, dict):
                return {"ok": False, "fields": {}, "t_api_ms": ms, "via": "Gemini Web JSON lỗi", "error": "invalid json"}
            if not str(data.get("isbn") or "").strip() and fallback_isbn:
                data["isbn"] = fallback_isbn
            via_lbl = f"{snippet_src}+Gemini ({eff_gm_mod})" if (not use_search_tool and snippet_src) else f"Gemini Google Search ({eff_gm_mod})"
            return {
                "ok": True,
                "fields": data,
                "t_api_ms": ms,
                "via": via_lbl,
                "error": "",
                "snippet_count": len(snippets_list),
                "snippet_backend": snippet_src or eff_backend,
                "used_or_plugin": False,
                "_used_live_search": bool(use_search_tool),
            }
        except (requests.RequestException, OSError, json.JSONDecodeError, ValueError, TypeError, KeyError, AttributeError, RuntimeError) as e:
            return {"ok": False, "fields": {}, "t_api_ms": int((time.time() - t0) * 1000), "via": "Gemini Web lỗi", "error": str(e)}

    def _finalize_and_cache(out_res: dict) -> dict:
        if not isinstance(out_res, dict) or not out_res.get("ok"):
            return out_res
        used_live = bool(out_res.pop("_used_live_search", False))
        sanitized = _sanitize_web_enrich_fields(
            out_res.get("fields") or {},
            snippets_list,
            init,
            used_live_search=used_live,
            fallback_isbn=fallback_isbn,
        )
        if det_fields:
            for _dk in _SLIMS_WEB_ENRICH_KEYS:
                if str(det_fields.get(_dk) or "").strip() and not str(sanitized.get(_dk) or "").strip() or _dk in ("isbn", "nam_xb", "so_trang", "kho_co_cm", "gia_bia") and str(det_fields.get(_dk) or "").strip():
                    sanitized[_dk] = str(det_fields[_dk]).strip()
        has_meaningful = any(str(sanitized.get(k) or "").strip() for k in _SLIMS_WEB_ENRICH_KEYS if k != "nguon_tra_cuu")
        if not has_meaningful:
            return {
                "ok": False,
                "fields": {},
                "t_api_ms": out_res.get("t_api_ms", int((time.time() - t0) * 1000)),
                "via": out_res.get("via", ""),
                "error": "ungrounded_fields_filtered",
                "snippet_count": out_res.get("snippet_count", len(snippets_list)),
            }
        clean_res = dict(out_res, fields=sanitized)
        if not bypass_cache and not has_explicit_snippets and cache_obj is not None and cache_key:
            raw_isbn = re.sub(r"[^0-9X]", "", str(sanitized.get("isbn") or "").upper())
            if raw_isbn and not _valid_isbn13_chk(raw_isbn):
                return clean_res
            cache_obj.put(cache_key, clean_res, ttl=30.0 * 86400.0)
        return clean_res

    def _fallback_to_det(failed_res: dict) -> dict:
        if det_fields and any(
            str(det_fields.get(k) or "").strip()
            for k in _SLIMS_WEB_ENRICH_KEYS
            if k != "nguon_tra_cuu"
        ):
            fb_out = {
                "ok": True,
                "fields": dict(det_fields),
                "t_api_ms": int((time.time() - t0) * 1000),
                "via": f"Deterministic-Fallback ({snippet_src or eff_backend})",
                "error": "",
                "snippet_count": len(snippets_list),
                "snippet_backend": snippet_src or eff_backend,
                "used_deterministic": True,
            }
            if not bypass_cache and not has_explicit_snippets and cache_obj is not None and cache_key:
                raw_isbn = re.sub(r"[^0-9X]", "", str(det_fields.get("isbn") or "").upper())
                if not raw_isbn or _valid_isbn13_chk(raw_isbn):
                    cache_obj.put(cache_key, fb_out, ttl=30.0 * 86400.0)
            return fb_out
        return failed_res

    if eff_backend in ("serper", "free", "vn_book_api", "auto"):
        if provider == "gemini" and gm_key and conf.get("slims_force_openrouter") is not True:
            res = _call_gemini_grounding(use_search_tool=False)
            if res.get("ok"):
                return _finalize_and_cache(res)
            if or_key:
                r_or = _call_openrouter_web(use_plugin=False)
                if r_or.get("ok"):
                    return _finalize_and_cache(r_or)
            return _fallback_to_det(res)
        elif or_key:
            res = _call_openrouter_web(use_plugin=False)
            if res.get("ok"):
                return _finalize_and_cache(res)
            if gm_key:
                r_gm = _call_gemini_grounding(use_search_tool=False)
                if r_gm.get("ok"):
                    return _finalize_and_cache(r_gm)
            return _fallback_to_det(res)
        elif gm_key:
            res = _call_gemini_grounding(use_search_tool=False)
            return _finalize_and_cache(res) if res.get("ok") else _fallback_to_det(res)
    elif provider == "gemini" and conf.get("slims_force_openrouter") is not True:
        res = _call_gemini_grounding()
        if res.get("ok"):
            return _finalize_and_cache(res)
        if or_key:
            r_or = _call_openrouter_web(use_plugin=(eff_backend == "openrouter_plugin"))
            if r_or.get("ok"):
                return _finalize_and_cache(r_or)
        return _fallback_to_det(res)
    else:
        res = _call_openrouter_web(use_plugin=(eff_backend == "openrouter_plugin"))
        if res.get("ok"):
            return _finalize_and_cache(res)
        if gm_key:
            r_gm = _call_gemini_grounding()
            if r_gm.get("ok"):
                return _finalize_and_cache(r_gm)
        if eff_backend == "openrouter_plugin":
            r_fb = _call_openrouter_web(use_plugin=False)
            return _finalize_and_cache(r_fb) if r_fb.get("ok") else _fallback_to_det(res)
        return _fallback_to_det(res)
