# -*- coding: utf-8 -*-
"""Tiện ích chuẩn hóa ISBN và Đăng ký cá biệt (ĐKCB) dùng chung toàn hệ thống."""

from __future__ import annotations

import re
from typing import Any, Iterable

_DKCB_CODE_RE = re.compile(r"^([A-Za-z._-]*?)(\d+)$")
_DKCB_RANGE_TOKEN_RE = re.compile(r"([A-Za-z._-]*\d+)\s*-\s*([A-Za-z._-]*\d+)")


def normalize_isbn(raw: Any) -> str:
    """Chuẩn hóa ISBN: bỏ '-', khoảng trắng, '.'; giữ lại 0-9 và X viết hoa."""
    return re.sub(r"[^0-9Xx]", "", str(raw or "").strip()).upper()


def parse_dkcb_code(code: Any, prefix: str = "") -> tuple[str, int, int] | None:
    """Tách mã ĐKCB (vd 'GK00001', 'GK.0001' hoặc prefix chứa số 'G100005') thành (prefix, số_thứ_tự, độ_rộng_số)."""
    s = str(code or "").strip().upper()
    if not s:
        return None
    pref_hint = str(prefix or "").strip().upper()
    if pref_hint and s.startswith(pref_hint):
        rest = s[len(pref_hint):]
        if rest.isdigit():
            return (pref_hint, int(rest), len(rest))
    m = _DKCB_CODE_RE.fullmatch(s)
    if not m:
        return None
    return (m.group(1), int(m.group(2)), len(m.group(2)))


def format_dkcb_code(prefix: str, seq: int, width: int = 5) -> str:
    """Định dạng một mã ĐKCB từ tiền tố, số thứ tự và độ rộng chữ số."""
    pref = str(prefix or "").strip().upper()
    w = int(width or 0)
    num = int(seq)
    return f"{pref}{num:0{w}d}" if w > 0 else f"{pref}{num}"


def expand_dkcb_range(text: Any, first_code: Any = "", max_items: int = 2000) -> list[str]:
    """Khôi phục danh sách mã ĐKCB từ chuỗi Mã Đoạn (vd '(GK00001-GK00003)' hoặc '(00001-00003)')."""
    rng = str(text or "").strip().upper()
    if not rng:
        return []
    base_parsed = parse_dkcb_code(first_code)
    fallback_pref = base_parsed[0] if base_parsed else ""
    fallback_width = base_parsed[2] if base_parsed else 0
    out: list[str] = []
    seen: set[str] = set()
    for part in re.split(r"[,;]+", rng):
        seg = part.strip().strip("()")
        if not seg:
            continue
        m_pair = _DKCB_RANGE_TOKEN_RE.fullmatch(seg)
        if m_pair:
            s_tok, e_tok = m_pair.group(1), m_pair.group(2)
            ps = parse_dkcb_code(s_tok)
            pe = parse_dkcb_code(e_tok)
            if ps and pe:
                if ps[0] and pe[0] and ps[0] != pe[0]:
                    continue
                pref = ps[0] or pe[0] or fallback_pref
                width = max(ps[2], pe[2], fallback_width)
                s_num, e_num = ps[1], pe[1]
                if e_num >= s_num and (e_num - s_num + 1) <= max_items:
                    for num in range(s_num, e_num + 1):
                        code = format_dkcb_code(pref, num, width)
                        if code not in seen:
                            seen.add(code)
                            out.append(code)
            continue
        p_single = parse_dkcb_code(seg)
        if p_single:
            pref = p_single[0] or fallback_pref
            width = max(p_single[2], fallback_width)
            code = format_dkcb_code(pref, p_single[1], width)
            if code not in seen:
                seen.add(code)
                out.append(code)
    return out


def collect_dkcb_codes(*sources: Any) -> list[str]:
    """Gộp mã ĐKCB từ dict hồ sơ SLiMS hoặc nhiều chuỗi/danh sách theo thứ tự, loại bỏ trùng lặp."""
    seen: dict[str, None] = {}

    def _add_token(tok: Any) -> None:
        code = str(tok or "").strip().upper()
        if code:
            seen[code] = None

    for source in sources:
        if source is None:
            continue
        if isinstance(source, dict):
            c_main = str(source.get("Mã ĐKCB") or source.get("dkcb_first") or "").strip().upper()
            c_extra = source.get("Mã ĐKCB bổ sung")
            c_list = source.get("dkcb_list")
            if c_main:
                _add_token(c_main)
            for item in collect_dkcb_codes(c_extra, c_list):
                _add_token(item)
            if not c_extra and not c_list and source.get("Mã Đoạn"):
                for item in expand_dkcb_range(source.get("Mã Đoạn"), first_code=c_main):
                    _add_token(item)
            continue
        items = source if isinstance(source, (list, tuple, set)) else re.split(r"[,;|]", str(source))
        for item in items:
            _add_token(item)
    return list(seen)


def format_dkcb_segments(codes: Iterable[str] | str) -> str:
    """Định dạng Mã Đoạn chuẩn SLiMS từ danh sách mã ĐKCB (vd '(GK00001-GK00005)' hoặc '(GK00001-GK00003), (GK00005-GK00006)')."""
    src = list(codes) if not isinstance(codes, (list, tuple, set, str)) else codes
    clean = collect_dkcb_codes(src)
    if not clean:
        return ""
    parsed_items = []
    for c in clean:
        p = parse_dkcb_code(c)
        if p is None:
            return ", ".join(clean)
        parsed_items.append((p[0], p[1], p[2], c))
    parsed_items.sort(key=lambda x: (x[0], x[1], x[3]))
    runs: list[list[str]] = []
    prev_pref = None
    prev_num = None
    prev_w = None
    for pref, num, width, raw in parsed_items:
        if (
            runs
            and pref == prev_pref
            and width == prev_w
            and prev_num is not None
            and num == prev_num + 1
        ):
            runs[-1].append(raw)
        else:
            runs.append([raw])
        prev_pref, prev_num, prev_w = pref, num, width
    parts = [f"({r[0]}-{r[-1]})" if len(r) > 1 else f"({r[0]})" for r in runs]
    return ", ".join(parts)
