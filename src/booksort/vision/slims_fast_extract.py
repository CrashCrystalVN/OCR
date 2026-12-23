# -*- coding: utf-8 -*-
"""
slims_fast_extract.py - Trích xuất tất định (deterministic, 0 gọi LLM) các trường
biên mục SLiMS từ danh sách snippet/JSON web đã lọc an toàn.

Mục tiêu:
  - Cắt bỏ vòng lặp LLM thứ 2 (WEB_ENRICH) khi nguồn Tiki/GoogleBooks/OpenLibrary/Serper
    đã có đủ thông tin cấu trúc hoặc nhãn rõ ràng.
  - Zero-hallucination: mọi trường đều rút nguyên văn và qua kiểm chứng đầu mã ISBN,
    dải năm theo chương trình, ngưỡng giá SGK đơn cuốn và chặn URL công cụ tìm kiếm.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

_SEARCH_URL_RE = re.compile(
    r"(?:google\.[a-z.]+/search|bing\.com/search|duckduckgo\.com/\?q=|yahoo\.com/search)",
    re.IGNORECASE,
)
_ISBN13_RE = re.compile(r"(?<!\d)(97[89](?:[-\s]?\d){10})(?!\d)")
_PAGE_LABELED_RE = re.compile(
    r"(?:số\s*trang|so\s*trang|pages?|tr\.?)\s*(?:[:：]\s*)?(\d{2,4})\b|\b(\d{2,4})\s*(?:trang|tr\.|pages?)\b",
    re.IGNORECASE,
)
_SIZE_CM_RE = re.compile(
    r"\b(\d{1,2}(?:[.,]\d)?)\s*[x×X]\s*(\d{1,2}(?:[.,]\d)?)\s*(?:cm)?\b"
)
_YEAR_LABELED_RE = re.compile(
    r"(?:năm\s*(?:xb|xuất\s*bản|phát\s*hành|in)|nam\s*(?:xb|xuat\s*ban|phat\s*hanh)|published|xuất\s*bản\s*năm|tái\s*bản\s*năm)\s*(?:[:：]\s*)?(19\d{2}|20\d{2})\b",
    re.IGNORECASE,
)
_YEAR_PLAIN_RE = re.compile(r"\b(19[5-9]\d|20[0-3]\d)\b")
_PRICE_EXPLICIT_LABEL_RE = re.compile(
    r"(?:giá\s*bìa|giá\s*niêm\s*yết|giá\s*gốc|giá\s*bán|price)\s*(?:[:：]\s*)?(\d{1,3}(?:[.,]\d{3})+|\d{4,7})\s*(?:đ|vnđ|vnd|₫|d)?\b",
    re.IGNORECASE,
)
_PRICE_PREFIX_RE = re.compile(
    r"(?:giá\s*bìa|giá\s*bán|giá\s*niêm\s*yết|giá\s*gốc|giá|price)\s*(?:[:：]\s*)?(\d{1,3}(?:[.,]\d{3})+|\d{4,7})\s*(?:đ|vnđ|vnd|₫|d)?\b",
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
    r"hoan\s*tien|tiet\s*kiem|khuyen\s*mai|uu\s*dai|chi\s*tu)\s*(?:[:：]\s*)?$",
    re.IGNORECASE,
)
_EXPLICIT_PRICE_BEFORE_RE = re.compile(
    r"(?:gia\s*bia|gia\s*niem\s*yet|gia\s*goc|gia\s*ban|price)\s*(?:[:：]\s*)?$",
    re.IGNORECASE,
)
_SERIES_ALIAS_MAP = (
    ("ket noi tri thuc", ("ket noi tri thuc", "kntt")),
    ("chan troi sang tao", ("chan troi sang tao", "ctst")),
    ("canh dieu", ("canh dieu",)),
    ("cung hoc de phat trien", ("cung hoc de phat trien",)),
    ("vi su binh dang", ("vi su binh dang",)),
    ("global success", ("global success",)),
)
_DDC_RE = re.compile(r"(?:DDC|mã\s*phân\s*loại)\s*(?:[:：]\s*)?(\d{3}(?:\.\d+)?)\b", re.IGNORECASE)
_AUTHOR_LABEL_RE = re.compile(
    r"(?:tác\s*giả|tac\s*gia|chủ\s*biên|chu\s*bien|author)\s*[:：]\s*([^|\n;]+)",
    re.IGNORECASE,
)
_BUNDLE_RE = re.compile(
    r"\b(?:combo|tron\s*bo|bo\s*\d+\s*cuon|bo\s*sach|tap\s*hop|bo\s*de|set\s*\d+)\b",
    re.IGNORECASE,
)


def _strip_accents(s: str) -> str:
    raw = str(s or "").strip().lower().replace("đ", "d")
    return re.sub(
        r"\s+",
        " ",
        "".join(ch for ch in unicodedata.normalize("NFD", raw) if unicodedata.category(ch) != "Mn"),
    ).strip()


def _valid_isbn13(digs: str) -> bool:
    if len(digs) != 13 or not digs.isdigit() or not digs.startswith(("978", "979")):
        return False
    if digs == "9786040000000" or "000000" in digs:
        return False
    s = sum(int(d) * (1 if idx % 2 == 0 else 3) for idx, d in enumerate(digs[:12]))
    return ((10 - (s % 10)) % 10) == int(digs[12])


def _parse_price(val: Any) -> int:
    if val is None or isinstance(val, bool):
        return 0
    if isinstance(val, (int, float)):
        v = int(round(val))
        return v if 1000 <= v <= 5_000_000 else 0
    s = str(val).strip()
    if not s:
        return 0
    m = re.fullmatch(r"(\d+)\.0{1,2}", s)
    if m:
        v = int(m.group(1))
        return v if 1000 <= v <= 5_000_000 else 0
    digs = re.sub(r"[^0-9]", "", s)
    if not digs:
        return 0
    v = int(digs)
    return v if 1000 <= v <= 5_000_000 else 0


def _isbn_ok_for_publisher(digs: str, publisher: str) -> bool:
    try:
        from booksort.vision.gemini_vision import _isbn_matches_publisher
        return _isbn_matches_publisher(digs, publisher)
    except (ImportError, AttributeError, ValueError, TypeError):
        return True


def _year_ok_for_curriculum(yr_int: int, curr: str) -> bool:
    c = str(curr or "").strip().lower()
    if c == "ct2006":
        return 2006 <= yr_int <= 2023
    if c == "ct2018":
        return 2020 <= yr_int <= 2030
    return 1900 <= yr_int <= 2030


def _is_single_textbook(init_d: dict[str, Any]) -> bool:
    curr = str(init_d.get("chuong_trinh") or "").strip().lower()
    return init_d.get("la_sgk") is not False and (
        init_d.get("la_sgk") is True
        or curr in ("ct2006", "ct2018")
        or bool(str(init_d.get("bo_sach") or "").strip())
    )


def _is_non_book_price_context(text: str, match_start: int) -> bool:
    """Chặn số tiền vận chuyển / giảm giá / voucher / đơn tối thiểu đứng ngay trước mức giá."""
    prefix_raw = str(text[max(0, match_start - 48) : match_start] or "")
    prefix_n = _strip_accents(prefix_raw)
    if not prefix_n:
        return False
    if _EXPLICIT_PRICE_BEFORE_RE.search(prefix_n):
        return False
    return bool(_NON_BOOK_PRICE_CTX_RE.search(prefix_n))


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


def _snippet_confirms_series_for_isbn(
    sn: dict[str, Any],
    comb_n: str,
    q_series: str,
    init_author: str,
) -> bool:
    """Khi bộ sách CT2018 đã xác định (KNTT/CTST/Cánh Diều), yêu cầu snippet có ISBN phải khớp bộ sách hoặc tác giả chính."""
    if not q_series:
        return True
    if str(sn.get("source") or "").strip() == "PPDVN-Verified":
        return True
    c_series = _detect_series_key(comb_n)
    if c_series:
        return c_series == q_series
    auth_n = re.sub(r"[^a-z0-9]+", " ", _strip_accents(init_author)).strip()
    if auth_n and len(auth_n.split()) >= 2:
        comb_sp = re.sub(r"[^a-z0-9]+", " ", comb_n).strip()
        if re.search(rf"(?<![a-z0-9]){re.escape(auth_n)}(?![a-z0-9])", comb_sp):
            return True
    return False


def _strip_parens_linear(text: str) -> str:
    """Remove `(...)` segments in O(n) time without regex backtracking."""
    if "(" not in text:
        return text
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        o = text.find("(", i)
        if o == -1:
            out.append(text[i:])
            break
        c = text.find(")", o + 1)
        if c == -1:
            out.append(text[i:])
            break
        out.append(text[i:o])
        i = c + 1
    return "".join(out)


def _normalize_author(name: str, hint: str = "") -> str:
    s = " ".join(str(name or "").split()).strip()
    s = _strip_parens_linear(s).strip(" ,;.-:")
    if not s:
        return ""
    try:
        from booksort.library import standards as lstd
        return lstd.normalize_vn_author_name(s, hint_author=hint)
    except (ImportError, AttributeError, ValueError, TypeError):
        return s


def extract_structured_fields_from_snippets(
    snippets: list[dict[str, Any]] | None,
    init: dict[str, Any] | None = None,
) -> dict[str, str]:
    """
    Rút tất định các trường SLiMS từ danh sách snippet/JSON đã lọc an toàn.
    Chỉ trả về giá trị có bằng chứng trực tiếp trong snippet; trường thiếu để "".
    """
    init_d = init if isinstance(init, dict) else {}
    sn_list = [s for s in (snippets or []) if isinstance(s, dict)]
    out: dict[str, str] = {
        "tac_gia_chinh": "",
        "dong_tac_gia": "",
        "dich_gia": "",
        "nha_xb": "",
        "noi_xb": "",
        "nam_xb": "",
        "so_trang": "",
        "kho_co_cm": "",
        "gia_bia": "",
        "isbn": "",
        "ma_pl_ddc": "",
        "nguon_tra_cuu": "",
    }
    if not sn_list:
        return out

    init_pub = str(init_d.get("publisher") or "").strip()
    init_curr = str(init_d.get("chuong_trinh") or "").strip().lower()
    init_auth = str(init_d.get("author") or "").strip()
    init_title_n = _strip_accents(str(init_d.get("title") or ""))
    init_series_n = _strip_accents(str(init_d.get("bo_sach") or ""))
    q_series = _detect_series_key(init_series_n) or _detect_series_key(init_title_n)
    init_is_bundle = bool(_BUNDLE_RE.search(init_title_n))
    single_tb = _is_single_textbook(init_d)

    for sn in sn_list:
        s_title = str(sn.get("title") or "").strip()
        s_body = str(sn.get("snippet") or "").strip()
        s_link = str(sn.get("link") or "").strip()
        det = sn.get("detail") if isinstance(sn.get("detail"), dict) else {}
        full_txt = f"{s_title} | {s_body}"
        comb_n = _strip_accents(full_txt)
        is_bundle_sn = bool(_BUNDLE_RE.search(comb_n)) and not init_is_bundle

        # 1. URL xác thực (không phải search URL)
        if not out["nguon_tra_cuu"] and s_link:
            if s_link.lower().startswith(("http://", "https://")) and not _SEARCH_URL_RE.search(s_link):
                out["nguon_tra_cuu"] = s_link

        # 2. ISBN-13 (checksum + khớp NXB + khớp bộ sách CT2018 nếu đã rõ)
        if not out["isbn"] and _snippet_confirms_series_for_isbn(sn, comb_n, q_series, init_auth):
            for cand in (det.get("isbn"), sn.get("isbn")):
                dig = re.sub(r"[^0-9]", "", str(cand or ""))
                if _valid_isbn13(dig) and _isbn_ok_for_publisher(dig, init_pub or out["nha_xb"]):
                    out["isbn"] = dig
                    break
            if not out["isbn"]:
                for m in _ISBN13_RE.findall(full_txt):
                    dig = re.sub(r"[^0-9]", "", m)
                    if _valid_isbn13(dig) and _isbn_ok_for_publisher(dig, init_pub or out["nha_xb"]):
                        out["isbn"] = dig
                        break

        # 3. Năm xuất bản
        if not out["nam_xb"]:
            for cand in (det.get("publish_year"), sn.get("publish_year"), sn.get("year")):
                m_y = re.search(r"\b(19\d{2}|20\d{2})\b", str(cand or ""))
                if m_y and _year_ok_for_curriculum(int(m_y.group(1)), init_curr):
                    out["nam_xb"] = m_y.group(1)
                    break
        if not out["nam_xb"]:
            m_yl = _YEAR_LABELED_RE.search(full_txt)
            if m_yl and _year_ok_for_curriculum(int(m_yl.group(1)), init_curr):
                out["nam_xb"] = m_yl.group(1)
            elif sn.get("source") in ("GoogleBooks", "OpenLibrary", "PPDVN-Verified"):
                m_yp = _YEAR_PLAIN_RE.search(s_body)
                if m_yp and _year_ok_for_curriculum(int(m_yp.group(1)), init_curr):
                    out["nam_xb"] = m_yp.group(1)

        # 4. Số trang
        if not out["so_trang"]:
            for cand in (det.get("page_count"), sn.get("page_count")):
                m_pg = re.search(r"\b(\d{1,5})\b", str(cand or ""))
                if m_pg and 1 <= int(m_pg.group(1)) <= 5000:
                    out["so_trang"] = m_pg.group(1)
                    break
        if not out["so_trang"]:
            m_pgl = _PAGE_LABELED_RE.search(s_body)
            if m_pgl:
                pg = m_pgl.group(1) or m_pgl.group(2)
                if pg and 10 <= int(pg) <= 3000:
                    out["so_trang"] = pg

        # 5. Khổ cỡ (cm)
        if not out["kho_co_cm"]:
            cand_sz = str(det.get("size_cm") or sn.get("size_cm") or "").strip()
            src_sz = cand_sz if cand_sz else s_body
            m_sz = _SIZE_CM_RE.search(src_sz)
            if m_sz:
                w = float(m_sz.group(1).replace(",", "."))
                h = float(m_sz.group(2).replace(",", "."))
                if 8.0 <= min(w, h) <= 35.0 and 12.0 <= max(w, h) <= 50.0:
                    if cand_sz or "cm" in m_sz.group(0).lower() or "kích thước" in s_body.lower() or "khổ" in s_body.lower():
                        out["kho_co_cm"] = f"{m_sz.group(1).replace(',', '.')} x {m_sz.group(2).replace(',', '.')}"

        # 6. Giá bìa (đơn cuốn, loại trừ ship/voucher/giảm giá; SGK không nhãn rõ <= 32.000đ, có nhãn/structured <= 50.000đ)
        if not out["gia_bia"] and not is_bundle_sn:
            cand_pr = 0
            cand_explicit = False
            for pv_raw in (det.get("price_vnd"), sn.get("price")):
                pv = _parse_price(pv_raw)
                if pv > 0:
                    cand_pr = pv
                    cand_explicit = True
                    break
            if cand_pr <= 0:
                for rx, is_exp in (
                    (_PRICE_EXPLICIT_LABEL_RE, True),
                    (_PRICE_PREFIX_RE, False),
                    (_PRICE_SUFFIX_RE, False),
                    (_PRICE_GROUPED_D_RE, False),
                ):
                    for m_p in rx.finditer(full_txt):
                        if _is_non_book_price_context(full_txt, m_p.start()):
                            continue
                        pv = _parse_price(m_p.group(1))
                        if pv > 0:
                            if single_tb and pv > (50_000 if is_exp else 32_000):
                                continue
                            cand_pr = pv
                            cand_explicit = is_exp
                            break
                    if cand_pr > 0:
                        break
            if cand_pr > 0 and not (single_tb and cand_pr > (50_000 if cand_explicit else 32_000)):
                out["gia_bia"] = str(cand_pr)

        # 7. Tác giả (chỉ từ field cấu trúc hoặc nhãn rõ ràng)
        if not out["tac_gia_chinh"] and not init_auth:
            cand_aus = det.get("authors") or sn.get("authors") or []
            if isinstance(cand_aus, str):
                cand_aus = [p.strip() for p in re.split(r"[,;]+", cand_aus) if p.strip()]
            if cand_aus:
                na = _normalize_author(cand_aus[0], hint=init_auth)
                if na and len(na.split()) >= 2:
                    out["tac_gia_chinh"] = na
                if len(cand_aus) > 1 and not out["dong_tac_gia"]:
                    cos = [_normalize_author(a, hint=init_auth) for a in cand_aus[1:]]
                    out["dong_tac_gia"] = ", ".join(c for c in cos if c and c != out["tac_gia_chinh"])
            else:
                m_au = _AUTHOR_LABEL_RE.search(s_body)
                if m_au:
                    na = _normalize_author(m_au.group(1), hint=init_auth)
                    if na and len(na.split()) >= 2:
                        out["tac_gia_chinh"] = na

        # 8. DDC rõ nhãn
        if not out["ma_pl_ddc"]:
            m_ddc = _DDC_RE.search(s_body)
            if m_ddc:
                out["ma_pl_ddc"] = m_ddc.group(1)

    return out


def needs_llm_fallback(
    extracted: dict[str, str] | None,
    init: dict[str, Any] | None = None,
    snippets: list[dict[str, Any]] | None = None,
) -> bool:
    """
    Chỉ gọi text-only LLM khi vẫn thiếu trường cốt lõi (ISBN/năm/tác giả)
    VÀ vẫn còn nội dung snippet tự do chưa rút được hết.
    """
    ext = extracted if isinstance(extracted, dict) else {}
    init_d = init if isinstance(init, dict) else {}
    if not snippets:
        return False
    has_isbn = bool(ext.get("isbn") or init_d.get("isbn"))
    has_year = bool(ext.get("nam_xb") or init_d.get("publish_year"))
    has_auth = bool(ext.get("tac_gia_chinh") or init_d.get("author"))
    if has_isbn and has_year and has_auth:
        return False
    # Chỉ fallback nếu còn đoạn văn mô tả đủ dài (có khả năng chứa thông tin mà regex chưa bắt)
    total_chars = sum(len(str(s.get("snippet") or "")) for s in snippets if isinstance(s, dict))
    return total_chars >= 60
