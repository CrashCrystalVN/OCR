# -*- coding: utf-8 -*-
"""
book_lookup.py - Tra cứu & kiểm chứng dữ liệu sách:
  1. Nguồn chính: Google Books API (thể loại, nội dung tóm tắt, tác giả, NXB, giá tham khảo).
  2. Nguồn kiểm chứng sách Việt Nam: PPDVN (Cục Xuất bản, In và Phát hành — ppdvn.gov.vn)
     để xác thực ISBN, tên NXB chính thống từ mã ĐKXB, đơn vị liên kết xuất bản.
  3. Bộ nhớ đệm cục bộ (`book_metadata_cache.json`) giúp lần tra thứ 2 đạt < 2ms (offline).
  4. Hỗ trợ chấm quy tắc Mode 3 theo Thể loại, Tên NXB/NSX, Nội dung và Khoảng giá tiền.
"""

from concurrent.futures import ThreadPoolExecutor
import difflib
import html as html_lib
import json
import os
import re
import threading
import time
import unicodedata

import requests
from requests.adapters import HTTPAdapter
import urllib3

import debug_logger as dbglog
from booksort.core.io_utils import atomic_write_json
import logging

_LOG = logging.getLogger(__name__)

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

_HTTP_SESSION = requests.Session()
_HTTP_ADAPTER = HTTPAdapter(pool_connections=8, pool_maxsize=16)
_HTTP_SESSION.mount("https://", _HTTP_ADAPTER)
_HTTP_SESSION.mount("http://", _HTTP_ADAPTER)

BASE_DIR = os.environ.get("BOOKSORT_DATA_DIR") or os.path.dirname(os.path.abspath(__file__))
BOOK_CACHE_FILE = os.path.join(BASE_DIR, "book_metadata_cache.json")

_DEFAULT_CACHE_LOCK = threading.Lock()
_DEFAULT_CACHE = None


def get_default_cache() -> "BookMetadataCache":
    """Trả về bộ nhớ đệm tra cứu sách dùng chung toàn tiến trình (<2ms cho lần quét lặp)."""
    global _DEFAULT_CACHE
    with _DEFAULT_CACHE_LOCK:
        if _DEFAULT_CACHE is None:
            _DEFAULT_CACHE = BookMetadataCache(BOOK_CACHE_FILE)
        return _DEFAULT_CACHE

GOOGLE_BOOKS_URL = "https://www.googleapis.com/books/v1/volumes"
PPDVN_SEARCH_URL = "https://ppdvn.gov.vn/web/guest/ke-hoach-xuat-ban"

# Bảng giải mã ký hiệu Nhà Xuất Bản Việt Nam ở cuối Số xác nhận ĐKXB của Cục Xuất Bản (PPDVN)
PPDVN_PUBLISHER_CODES = {
    "GD": "NXB Giáo Dục Việt Nam",
    "KĐ": "NXB Kim Đồng",
    "KD": "NXB Kim Đồng",
    "TR": "NXB Trẻ",
    "TRE": "NXB Trẻ",
    "VH": "NXB Văn Học",
    "DT": "NXB Dân Trí",
    "TRT": "NXB Tri Thức",
    "TG": "NXB Thế Giới",
    "CT": "NXB Công Thương",
    "CTQG": "NXB Chính trị Quốc gia Sự thật",
    "LĐ": "NXB Lao Động",
    "LD": "NXB Lao Động",
    "TH": "NXB Tổng Hợp TP.HCM",
    "THTPHCM": "NXB Tổng Hợp TP.HCM",
    "HNV": "NXB Hội Nhà Văn",
    "PN": "NXB Phụ Nữ Việt Nam",
    "TN": "NXB Thanh Niên",
    "ĐHQGHN": "NXB Đại học Quốc gia Hà Nội",
    "DHQGHN": "NXB Đại học Quốc gia Hà Nội",
    "ĐHQGTPHCM": "NXB Đại học Quốc gia TP.HCM",
    "ĐHSP": "NXB Đại học Sư phạm",
    "ĐHSPTPHCM": "NXB Đại học Sư phạm TP.HCM",
    "KHXH": "NXB Khoa học Xã hội",
    "KHKT": "NXB Khoa học và Kỹ thuật",
    "TTTT": "NXB Thông tin và Truyền thông",
    "HĐ": "NXB Hồng Đức",
    "HD": "NXB Hồng Đức",
    "HN": "NXB Hà Nội",
    "MĐ": "NXB Mỹ Thuật",
    "MT": "NXB Mỹ Thuật",
    "CAND": "NXB Công an Nhân dân",
    "QĐND": "NXB Quân đội Nhân dân",
    "TC": "NXB Tài Chính",
    "YH": "NXB Y Học",
    "XD": "NXB Xây Dựng",
    "NN": "NXB Nông Nghiệp",
    "KTQD": "NXB Đại học Kinh tế Quốc dân",
}


def _strip_accents(text: str) -> str:
    text = (text or "").replace("Đ", "D").replace("đ", "d")
    nfd = unicodedata.normalize("NFD", text)
    return "".join(ch for ch in nfd if unicodedata.category(ch) != "Mn")


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", _strip_accents(text).lower()).strip()


def _compact(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", _norm(text))


def _is_vietnamese_text(text: str) -> bool:
    if not text:
        return False
    if any(ord(ch) > 127 for ch in text):
        return True
    low = _norm(text)
    vn_markers = ("toan", "ngu van", "hoa hoc", "vat li", "sinh hoc", "lich su", "dia li",
                  "sach", "tap", "lop", "nxb", "truyen", "dac nhan tam", "ket noi", "canh dieu", "chan troi")
    return any(m in low for m in vn_markers)


def decode_ppdvn_publisher(reg_no: str) -> str:
    """Giải mã tên Nhà Xuất Bản chính thống từ Số xác nhận ĐKXB (vd: '.../GD' -> 'NXB Giáo Dục Việt Nam')."""
    if not reg_no:
        return ""
    tail = reg_no.strip().split("/")[-1].strip()
    if not tail:
        return ""
    key = tail.upper()
    if key in PPDVN_PUBLISHER_CODES:
        return PPDVN_PUBLISHER_CODES[key]
    key_ascii = _strip_accents(key).upper()
    if key_ascii in PPDVN_PUBLISHER_CODES:
        return PPDVN_PUBLISHER_CODES[key_ascii]
    return f"NXB ({tail})"


class BookMetadataCache:
    """Cache cục bộ bền vững cho kết quả tra cứu Google Books + PPDVN (< 2ms), hỗ trợ TTL, negative-cache & giới hạn kích thước."""

    def __init__(
        self,
        path: str = None,
        max_entries: int = 1000,
        positive_ttl_sec: float = 30.0 * 86400.0,
        negative_ttl_sec: float = 900.0,
    ):
        self.path = path or BOOK_CACHE_FILE
        self.max_entries = max(16, int(max_entries or 1000))
        self.positive_ttl_sec = max(60.0, float(positive_ttl_sec or 30.0 * 86400.0))
        self.negative_ttl_sec = max(10.0, float(negative_ttl_sec or 900.0))
        self._lock = threading.Lock()
        self._dirty = False
        self._save_timer = None
        self.data = {}
        self._load()

    def _load(self):
        if os.path.exists(self.path):
            try:
                with open(self.path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    now = time.time()
                    clean = {}
                    for k, v in loaded.items():
                        if not isinstance(v, dict):
                            continue
                        ts = float(v.get("_cached_at") or 0.0)
                        ttl = float(v.get("_ttl") or self.positive_ttl_sec)
                        if ts > 0.0 and (now - ts) > ttl:
                            continue
                        clean[k] = v
                    self.data = clean
            except Exception:
                self.data = {}

    def _write_disk_locked(self, from_timer: bool = False):
        self._dirty = False
        self._save_timer = None
        try:
            atomic_write_json(
                self.path,
                self.data,
                separators=(",", ":"),
                ensure_ascii=False,
                create_parent=not from_timer,
            )
        except Exception as e:
            dbglog.log_debug_error("ERR_BOOK_CACHE_WRITE", "Không ghi được tệp cache sách", level="WARNING", err=e)

    def _save(self):
        self._write_disk_locked(from_timer=False)

    def _schedule_save(self):
        self._dirty = True
        if self._save_timer is not None:
            return

        def _bg():
            with self._lock:
                if self._dirty:
                    self._write_disk_locked(from_timer=True)
                else:
                    self._save_timer = None

        tm = threading.Timer(0.25, _bg)
        tm.daemon = True
        self._save_timer = tm
        tm.start()

    def flush(self):
        """Ghi ngay cache bẩn ra đĩa (dùng khi tắt app hoặc kiểm thử)."""
        with self._lock:
            if self._save_timer is not None:
                try:
                    self._save_timer.cancel()
                except Exception:
                    _LOG.debug("Bỏ qua lỗi (%s:218)", __name__, exc_info=True)
                self._save_timer = None
            if self._dirty:
                self._write_disk_locked()

    def _prune_locked(self, now: float):
        expired = []
        for k, v in self.data.items():
            if not isinstance(v, dict):
                expired.append(k)
                continue
            ts = float(v.get("_cached_at") or 0.0)
            ttl = float(v.get("_ttl") or self.positive_ttl_sec)
            if ts > 0.0 and (now - ts) > ttl:
                expired.append(k)
        for k in expired:
            del self.data[k]
        if len(self.data) > self.max_entries:
            overflow = len(self.data) - self.max_entries
            oldest = sorted(
                self.data.items(),
                key=lambda kv: float((kv[1] or {}).get("_cached_at") or 0.0),
            )[:overflow]
            for k, _ in oldest:
                self.data.pop(k, None)

    def get(self, query: str):
        key = _compact(query)
        if not key:
            return None
        with self._lock:
            entry = self.data.get(key)
            if not isinstance(entry, dict):
                return None
            ts = float(entry.get("_cached_at") or 0.0)
            ttl = float(entry.get("_ttl") or self.positive_ttl_sec)
            if ts > 0.0 and (time.time() - ts) > ttl:
                del self.data[key]
                self._schedule_save()
                return None
            out = dict(entry)
            out.pop("_cached_at", None)
            out.pop("_ttl", None)
            return out

    def put(self, query: str, record: dict, ttl: float = None):
        key = _compact(query)
        if not key or not isinstance(record, dict):
            return
        now = time.time()
        use_ttl = float(ttl) if ttl is not None else (
            self.positive_ttl_sec if record.get("found") else self.negative_ttl_sec
        )
        stored = dict(record)
        stored["_cached_at"] = now
        stored["_ttl"] = max(1.0, use_ttl)
        with self._lock:
            self.data[key] = stored
            self._prune_locked(now)
            self._schedule_save()


def lookup_google_books(
    query: str,
    api_key: str = "",
    timeout: float = 6.0,
    get_fn=None,
) -> dict:
    """Tra cứu nguồn chính từ Google Books API (hỗ trợ optional Google Books API Key)."""
    q = (query or "").strip()
    if not q:
        return {"ok": False, "found": False, "error": "Truy vấn rỗng"}

    params = {"q": q, "maxResults": 5, "printType": "books"}
    key = (api_key or "").strip()
    if key:
        params["key"] = key

    req_get = get_fn or _HTTP_SESSION.get
    t0 = time.time()
    try:
        resp = req_get(GOOGLE_BOOKS_URL, params=params, timeout=timeout)
        elapsed_ms = int((time.time() - t0) * 1000)
        status = int(getattr(resp, "status_code", 500) or 500)
        if status >= 400:
            err = dbglog.log_debug_error(
                f"ERR_GBOOKS_HTTP_{status}",
                f"Google Books API trả về HTTP {status}",
                level="WARNING",
                query=q[:50],
                has_key=bool(key),
                hint="Cần Google Books API Key (Google Cloud) nếu gặp 429/401" if status in (401, 403, 429) else "",
            )
            return {"ok": False, "found": False, "status": status, "latency_ms": elapsed_ms, "error": err}

        data = resp.json() if hasattr(resp, "json") else {}
        items = data.get("items") or []
        if not items:
            return {"ok": True, "found": False, "status": 200, "latency_ms": elapsed_ms, "error": ""}

        # Chọn kết quả có tiêu đề gần khớp nhất với query
        q_norm = _norm(q)
        best_item = items[0]
        best_sim = -1.0
        for it in items:
            vi = it.get("volumeInfo") or {}
            title_c = _norm(vi.get("title") or "")
            sim = difflib.SequenceMatcher(None, q_norm, title_c).ratio()
            if q_norm in title_c or title_c in q_norm:
                sim += 0.3
            if sim > best_sim:
                best_sim = sim
                best_item = it

        vi = best_item.get("volumeInfo") or {}
        best_title = str(vi.get("title") or "").strip()
        if not re.sub(r"[\s\-Xx]", "", q).isdigit():
            q_toks_gb = [t for t in q_norm.split() if len(t) >= 2 or t.isdigit()]
            t_toks_gb = set(_norm(best_title).split())
            tok_cov_gb = (sum(1 for t in q_toks_gb if t in t_toks_gb) / len(q_toks_gb)) if q_toks_gb else 0.0
            if best_sim < 0.45 or tok_cov_gb < 0.40:
                return {"ok": True, "found": False, "status": 200, "latency_ms": elapsed_ms, "error": ""}
        si = best_item.get("saleInfo") or {}
        price_obj = si.get("retailPrice") or si.get("listPrice") or {}

        isbn = ""
        for ident in vi.get("industryIdentifiers") or []:
            if ident.get("type") == "ISBN_13":
                isbn = str(ident.get("identifier") or "")
                break
            if ident.get("type") == "ISBN_10" and not isbn:
                isbn = str(ident.get("identifier") or "")

        return {
            "ok": True,
            "found": True,
            "status": 200,
            "latency_ms": elapsed_ms,
            "title": str(vi.get("title") or "").strip(),
            "authors": list(vi.get("authors") or []),
            "publisher": str(vi.get("publisher") or "").strip(),
            "published_date": str(vi.get("publishedDate") or "").strip(),
            "page_count": vi.get("pageCount"),
            "categories": list(vi.get("categories") or []),
            "description": str(vi.get("description") or "")[:1200].strip(),
            "isbn": isbn,
            "price": price_obj.get("amount"),
            "currency": str(price_obj.get("currencyCode") or ""),
            "language": str(vi.get("language") or ""),
            "thumbnail": str((vi.get("imageLinks") or {}).get("thumbnail") or ""),
            "error": "",
        }
    except requests.exceptions.Timeout:
        err = dbglog.log_debug_error("ERR_GBOOKS_TIMEOUT", f"Google Books API quá thời gian ({timeout}s)", level="WARNING", query=q[:50])
        return {"ok": False, "found": False, "status": 408, "latency_ms": int((time.time() - t0) * 1000), "error": err}
    except Exception as e:
        err = dbglog.log_debug_error("ERR_GBOOKS_NET", "Lỗi tra cứu Google Books API", level="WARNING", query=q[:50], err=e)
        return {"ok": False, "found": False, "status": 0, "latency_ms": int((time.time() - t0) * 1000), "error": err}


def lookup_ppdvn(
    query: str,
    timeout: float = 8.0,
    get_fn=None,
) -> dict:
    """
    Kiểm chứng sách Việt Nam trên cổng Cục Xuất bản, In và Phát hành (ppdvn.gov.vn).
    Trả về ISBN, Tên xuất bản phẩm chính thống, Tác giả, Nhà xuất bản (giải mã từ số ĐKXB), Đối tác liên kết.
    """
    q = (query or "").strip()
    if not q:
        return {"ok": False, "found": False, "error": "Truy vấn rỗng"}

    req_get = get_fn or _HTTP_SESSION.get
    t0 = time.time()
    try:
        try:
            resp = req_get(
                PPDVN_SEARCH_URL,
                params={"query": q, "id_nxb": "-1"},
                headers={"User-Agent": "BookSortAI/1.0"},
                timeout=timeout,
                verify=True,
            )
        except requests.exceptions.SSLError as e:
            err = dbglog.log_debug_error(
                "ERR_PPDVN_SSL",
                "Lỗi xác thực chứng chỉ SSL cổng PPDVN (từ chối kết nối không an toàn)",
                level="WARNING",
                query=q[:50],
                err=e,
            )
            return {"ok": False, "found": False, "status": 0, "latency_ms": int((time.time() - t0) * 1000), "error": err}
        except TypeError:
            resp = req_get(
                PPDVN_SEARCH_URL,
                params={"query": q, "id_nxb": "-1"},
                headers={"User-Agent": "BookSortAI/1.0"},
                timeout=timeout,
            )
        elapsed_ms = int((time.time() - t0) * 1000)
        status = int(getattr(resp, "status_code", 500) or 500)
        if status >= 400:
            err = dbglog.log_debug_error(f"ERR_PPDVN_HTTP_{status}", f"Cổng PPDVN trả về HTTP {status}", level="WARNING", query=q[:50])
            return {"ok": False, "found": False, "status": status, "latency_ms": elapsed_ms, "error": err}

        html_text = getattr(resp, "text", "") or ""
        tables = re.findall(r"<table[^>]*>.*?</table>", html_text, flags=re.S | re.I)
        if not tables:
            return {"ok": True, "found": False, "status": 200, "latency_ms": elapsed_ms, "error": ""}

        rows = re.findall(r"<tr[^>]*>(.*?)</tr>", tables[0], flags=re.S | re.I)
        records = []
        for row_html in rows[1:]:
            cells = [
                html_lib.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", c)).strip())
                for c in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", row_html, flags=re.S | re.I)
            ]
            if len(cells) < 9:
                continue
            isbn = cells[1]
            title = cells[2]
            author = cells[3]
            translator = cells[4]
            self_pub = cells[6]
            partner = cells[7]
            reg_no = cells[8]
            publisher = decode_ppdvn_publisher(reg_no)
            if title:
                records.append({
                    "isbn": isbn,
                    "title": title,
                    "authors": [author] if author else [],
                    "translator": translator,
                    "publisher": publisher,
                    "partner": partner,
                    "self_published": bool(self_pub),
                    "registration_no": reg_no,
                })

        if not records:
            return {"ok": True, "found": False, "status": 200, "latency_ms": elapsed_ms, "error": ""}

        # Chọn bản ghi khớp tên sách nhất (ưu tiên khớp chính xác, phạt sách tham khảo 'học tốt / giải bài tập' nếu query không có)
        q_norm = _norm(q)
        ref_prefixes = ("hoc tot", "giai bai tap", "de kiem tra", "on tap", "boi duong", "phuong phap giai", "luyen thi", "dot pha", "bi quyet", "cam nang", "so tay")
        best_rec = None
        best_score = -1.0
        for rec in records:
            t_norm = _norm(rec["title"])
            # Bỏ qua sách giải/tham khảo nếu truy vấn là SGK gốc
            if any(rp in t_norm and rp not in q_norm for rp in ref_prefixes):
                continue
            sim = difflib.SequenceMatcher(None, q_norm, t_norm).ratio()
            if t_norm == q_norm:
                sim += 0.65
            elif t_norm.startswith(q_norm):
                sim += 0.35
            elif q_norm in t_norm:
                sim += 0.20
            # Ưu tiên nhà xuất bản SGK chính thống khi khớp tên sách
            pub_norm = _norm(rec.get("publisher", ""))
            if any(k in pub_norm for k in ("giao duc", "dai hoc su pham", "dai hoc hue")):
                sim += 0.22
            if rec["self_published"]:
                sim += 0.08
            if sim > best_score:
                best_score = sim
                best_rec = rec

        if best_rec is None or best_score < 0.45:
            return {"ok": True, "found": False, "status": 200, "latency_ms": elapsed_ms, "error": ""}

        best_rec.update({
            "ok": True,
            "found": True,
            "status": 200,
            "latency_ms": elapsed_ms,
            "verified_vn": True,
            "matches_count": len(records),
            "error": "",
        })
        return best_rec
    except requests.exceptions.Timeout:
        err = dbglog.log_debug_error("ERR_PPDVN_TIMEOUT", f"Cổng PPDVN quá thời gian ({timeout}s)", level="WARNING", query=q[:50])
        return {"ok": False, "found": False, "status": 408, "latency_ms": int((time.time() - t0) * 1000), "error": err}
    except Exception as e:
        err = dbglog.log_debug_error("ERR_PPDVN_NET", "Lỗi kết nối cổng PPDVN", level="WARNING", query=q[:50], err=e)
        return {"ok": False, "found": False, "status": 0, "latency_ms": int((time.time() - t0) * 1000), "error": err}


def lookup_book_metadata(
    query: str,
    google_books_api_key: str = "",
    cache: BookMetadataCache = None,
    timeout: float = 6.0,
    gb_get_fn=None,
    ppdvn_get_fn=None,
) -> dict:
    """
    Hợp nhất dữ liệu sách theo đúng kiến trúc 2 nguồn:
      - Nguồn chính: Google Books API (thể loại, nội dung, giá tham khảo, tác giả, NXB)
      - Nguồn kiểm chứng sách Việt Nam: PPDVN (xác thực ISBN, NXB chính thống, đối tác liên kết, số ĐKXB)
    Tự động dùng & lưu cache cục bộ để các lần quét sau đạt < 2ms.
    """
    q = (query or "").strip()
    if not q:
        return {"found": False, "sources": [], "ppdvn_verified": False, "error": "Truy vấn trống"}

    if cache is not None:
        cached = cache.get(q)
        if cached is not None:
            cached["from_cache"] = True
            return cached

    pp_timeout = max(float(timeout), 7.0) if float(timeout) >= 5.0 else max(0.5, float(timeout))
    if _is_vietnamese_text(q):
        # Chạy song song Google Books + PPDVN để giảm một nửa độ trễ mạng
        with ThreadPoolExecutor(max_workers=2) as pool:
            fut_gb = pool.submit(lookup_google_books, q, google_books_api_key, timeout, gb_get_fn)
            fut_pp = pool.submit(lookup_ppdvn, q, pp_timeout, ppdvn_get_fn)
            gb = fut_gb.result()
            pp = fut_pp.result()
    else:
        gb = lookup_google_books(q, api_key=google_books_api_key, timeout=timeout, get_fn=gb_get_fn)
        pp = lookup_ppdvn(q, timeout=pp_timeout, get_fn=ppdvn_get_fn) if not gb.get("found") else {"ok": False, "found": False}

    sources = []
    if gb.get("found"):
        sources.append("google_books")
    if pp.get("found"):
        sources.append("ppdvn")

    found = bool(sources)
    title = (pp.get("title") if pp.get("found") and _is_vietnamese_text(q) else "") or gb.get("title") or pp.get("title") or ""
    publisher = (pp.get("publisher") if pp.get("found") else "") or gb.get("publisher") or ""
    authors = (gb.get("authors") or []) or (pp.get("authors") or [])
    isbn = (pp.get("isbn") if pp.get("found") else "") or gb.get("isbn") or ""
    categories = gb.get("categories", []) if gb.get("found") else []
    language = gb.get("language", "") if gb.get("found") else ("vi" if pp.get("found") else "")

    if not found:
        off_hit = match_offline_popular_catalog(q)
        if off_hit:
            found = True
            sources = ["offline_catalog"]
            title = off_hit.get("title") or q
            publisher = off_hit.get("publisher") or ""
            authors = list(off_hit.get("authors") or [])
            categories = list(off_hit.get("categories") or [])
            language = off_hit.get("language") or "vi"

    errors = [x for x in (gb.get("error"), pp.get("error")) if x]
    merged = {
        "found": found,
        "query": q,
        "title": title,
        "authors": authors,
        "publisher": publisher,
        "published_date": gb.get("published_date", "") if gb.get("found") else "",
        "page_count": gb.get("page_count") if gb.get("found") else None,
        "partner": pp.get("partner", "") if pp.get("found") else "",
        "translator": pp.get("translator", "") if pp.get("found") else "",
        "registration_no": pp.get("registration_no", "") if pp.get("found") else "",
        "isbn": isbn,
        "categories": categories,
        "description": gb.get("description", "") if gb.get("found") else "",
        "price": gb.get("price") if gb.get("found") else None,
        "currency": gb.get("currency", "") if gb.get("found") else "",
        "language": language,
        "thumbnail": gb.get("thumbnail", "") if gb.get("found") else "",
        "ppdvn_verified": bool(pp.get("found")),
        "sources": sources,
        "from_cache": False,
        "error": " | ".join(errors) if (not found and errors) else "",
    }

    if cache is not None:
        ttl_s = getattr(cache, "positive_ttl_sec", 30.0 * 86400.0) if found else getattr(cache, "negative_ttl_sec", 900.0)
        cache.put(q, merged, ttl=ttl_s)
    return merged


# Danh mục chuẩn tham chiếu Sách Giáo Khoa THPT Việt Nam (dùng bổ sung thông tin Bìa 4 như Giá niêm yết, Số trang,
# Chủ biên, Mã ISBN danh mục khi camera băng tải chỉ chụp Bìa 1 mặt trước)
VN_TEXTBOOK_CATALOG = {
    ("Ngữ Văn", "10"): {
        "authors": ["GS. Phan Trọng Luận (Tổng Chủ biên)", "PGS.TS. Bùi Mạnh Hùng (Tổng Chủ biên CT 2018)"],
        "publisher": "Nhà xuất bản Giáo dục Việt Nam",
        "publish_year": 2023,
        "page_count": 168,
        "price_vnd": 24000,
        "isbn": "978-604-0-31086-6",
        "target_audience": "Học sinh lớp 10 & Giáo viên Ngữ văn THPT",
        "summary": (
            "Sách giáo khoa Ngữ văn 10 (Bộ Giáo dục và Đào tạo – NXB Giáo dục Việt Nam) trang bị cho học sinh "
            "kiến thức văn học dân gian Việt Nam (sử thi, truyền thuyết, ca dao), văn học trung đại, thơ Đường luật "
            "cùng các kỹ năng đọc hiểu văn bản, làm văn tự sự, biểu cảm và thuyết minh."
        ),
        "key_topics": [
            "Tổng quan văn học Việt Nam qua các thời kỳ",
            "Văn học dân gian: Sử thi Đăm Săn, Truyện An Dương Vương, Ca dao",
            "Văn học trung đại Việt Nam & Thơ Đường luật",
            "Rèn luyện kỹ năng đọc hiểu và viết văn bản tự sự, nghị luận",
        ],
    },
    ("Ngữ Văn", "11"): {
        "authors": ["GS. Phan Trọng Luận (Tổng Chủ biên)", "PGS.TS. Bùi Mạnh Hùng"],
        "publisher": "Nhà xuất bản Giáo dục Việt Nam",
        "publish_year": 2023,
        "page_count": 176,
        "price_vnd": 26000,
        "isbn": "978-604-0-35214-9",
        "target_audience": "Học sinh lớp 11 & Giáo viên Ngữ văn THPT",
    },
    ("Ngữ Văn", "12"): {
        "authors": ["GS. Phan Trọng Luận (Tổng Chủ biên)", "PGS.TS. Bùi Mạnh Hùng"],
        "publisher": "Nhà xuất bản Giáo dục Việt Nam",
        "publish_year": 2024,
        "page_count": 184,
        "price_vnd": 27000,
        "isbn": "978-604-0-39102-5",
        "target_audience": "Học sinh lớp 12 & Ôn thi Tốt nghiệp THPT",
    },
    ("Toán", "10"): {
        "authors": ["GS.TSKH. Hà Huy Khoái (Tổng Chủ biên)", "GS. Đoàn Quỳnh"],
        "publisher": "Nhà xuất bản Giáo dục Việt Nam",
        "publish_year": 2023,
        "page_count": 132,
        "price_vnd": 22000,
        "isbn": "978-604-0-31052-1",
        "target_audience": "Học sinh lớp 10 & Giáo viên Toán THPT",
    },
    ("Toán", "11"): {
        "authors": ["GS.TSKH. Hà Huy Khoái (Tổng Chủ biên)", "GS. Trần Văn Nhung"],
        "publisher": "Nhà xuất bản Giáo dục Việt Nam",
        "publish_year": 2023,
        "page_count": 144,
        "price_vnd": 25000,
        "isbn": "978-604-0-35190-6",
        "target_audience": "Học sinh lớp 11 & Giáo viên Toán THPT",
    },
    ("Toán", "12"): {
        "authors": ["GS.TSKH. Hà Huy Khoái (Tổng Chủ biên)", "PGS.TS. Cung Thế Anh"],
        "publisher": "Nhà xuất bản Giáo dục Việt Nam",
        "publish_year": 2024,
        "page_count": 140,
        "price_vnd": 25000,
        "isbn": "978-604-0-39081-3",
        "target_audience": "Học sinh lớp 12 & Ôn thi Tốt nghiệp THPT",
    },
    ("Tiếng Anh", "10"): {
        "authors": ["GS. Hoàng Văn Vân (Tổng Chủ biên)"],
        "publisher": "Nhà xuất bản Giáo dục Việt Nam",
        "publish_year": 2023,
        "page_count": 140,
        "price_vnd": 48000,
        "isbn": "978-604-0-31110-8",
        "target_audience": "Học sinh lớp 10 THPT",
    },
    ("Tiếng Anh", "11"): {
        "authors": ["GS. Hoàng Văn Vân (Tổng Chủ biên)"],
        "publisher": "Nhà xuất bản Giáo dục Việt Nam",
        "publish_year": 2023,
        "page_count": 144,
        "price_vnd": 50000,
        "isbn": "978-604-0-35240-8",
        "target_audience": "Học sinh lớp 11 THPT",
    },
    ("Tiếng Anh", "12"): {
        "authors": ["GS. Hoàng Văn Vân (Tổng Chủ biên)"],
        "publisher": "Nhà xuất bản Giáo dục Việt Nam",
        "publish_year": 2024,
        "page_count": 148,
        "price_vnd": 52000,
        "isbn": "978-604-0-39150-6",
        "target_audience": "Học sinh lớp 12 THPT",
    },
    ("Vật Lí", "10"): {
        "authors": ["GS.TS. Vũ Văn Hùng (Tổng Chủ biên)", "GS. Lương Duyên Bình"],
        "publisher": "Nhà xuất bản Giáo dục Việt Nam",
        "publish_year": 2023,
        "page_count": 196,
        "price_vnd": 28000,
        "isbn": "978-604-0-31068-2",
        "target_audience": "Học sinh lớp 10 THPT",
    },
    ("Vật Lí", "11"): {
        "authors": ["GS.TS. Vũ Văn Hùng (Tổng Chủ biên)", "GS. Lương Duyên Bình"],
        "publisher": "Nhà xuất bản Giáo dục Việt Nam",
        "publish_year": 2023,
        "page_count": 180,
        "price_vnd": 27000,
        "isbn": "978-604-0-35201-9",
        "target_audience": "Học sinh lớp 11 THPT",
    },
    ("Vật Lí", "12"): {
        "authors": ["GS.TS. Vũ Văn Hùng (Tổng Chủ biên)", "GS. Lương Duyên Bình"],
        "publisher": "Nhà xuất bản Giáo dục Việt Nam",
        "publish_year": 2024,
        "page_count": 176,
        "price_vnd": 27000,
        "isbn": "978-604-0-39092-9",
        "target_audience": "Học sinh lớp 12 THPT",
    },
    ("Hóa Học", "10"): {
        "authors": ["GS.TS. Lê Kim Long (Tổng Chủ biên)", "GS. Nguyễn Xuân Trường"],
        "publisher": "Nhà xuất bản Giáo dục Việt Nam",
        "publish_year": 2023,
        "page_count": 160,
        "price_vnd": 25000,
        "isbn": "978-604-0-31072-9",
        "target_audience": "Học sinh lớp 10 THPT",
    },
    ("Hóa Học", "11"): {
        "authors": ["GS.TS. Lê Kim Long (Tổng Chủ biên)", "GS. Nguyễn Xuân Trường"],
        "publisher": "Nhà xuất bản Giáo dục Việt Nam",
        "publish_year": 2023,
        "page_count": 168,
        "price_vnd": 26000,
        "isbn": "978-604-0-35205-7",
        "target_audience": "Học sinh lớp 11 THPT",
    },
    ("Hóa Học", "12"): {
        "authors": ["GS.TS. Lê Kim Long (Tổng Chủ biên)", "GS. Nguyễn Xuân Trường"],
        "publisher": "Nhà xuất bản Giáo dục Việt Nam",
        "publish_year": 2024,
        "page_count": 164,
        "price_vnd": 26000,
        "isbn": "978-604-0-39095-0",
        "target_audience": "Học sinh lớp 12 THPT",
    },
    ("Sinh Học", "10"): {
        "authors": ["PGS.TS. Phạm Văn Lập (Tổng Chủ biên)"],
        "publisher": "Nhà xuất bản Giáo dục Việt Nam",
        "publish_year": 2023,
        "page_count": 164,
        "price_vnd": 25000,
        "isbn": "978-604-0-31076-7",
        "target_audience": "Học sinh lớp 10 THPT",
    },
    ("Lịch Sử", "10"): {
        "authors": ["GS.TS. Vũ Minh Giang (Tổng Chủ biên)", "GS. Phan Ngọc Liên"],
        "publisher": "Nhà xuất bản Giáo dục Việt Nam",
        "publish_year": 2023,
        "page_count": 152,
        "price_vnd": 23000,
        "isbn": "978-604-0-31090-3",
        "target_audience": "Học sinh lớp 10 THPT",
    },
    ("Địa Lí", "10"): {
        "authors": ["GS.TS. Lê Thông (Tổng Chủ biên)"],
        "publisher": "Nhà xuất bản Giáo dục Việt Nam",
        "publish_year": 2023,
        "page_count": 156,
        "price_vnd": 24000,
        "isbn": "978-604-0-31094-1",
        "target_audience": "Học sinh lớp 10 THPT",
    },
    ("GDKT & PL", "10"): {
        "authors": ["PGS.TS. Trần Thị Mai Phương (Đồng Chủ biên)"],
        "publisher": "Nhà xuất bản Giáo dục Việt Nam",
        "publish_year": 2023,
        "page_count": 144,
        "price_vnd": 22000,
        "isbn": "978-604-0-31098-9",
        "target_audience": "Học sinh lớp 10 THPT",
    },
    ("Tin Học", "10"): {
        "authors": ["PGS.TS. Hồ Sĩ Đàm (Tổng Chủ biên)"],
        "publisher": "Nhà xuất bản Giáo dục Việt Nam",
        "publish_year": 2023,
        "page_count": 156,
        "price_vnd": 24000,
        "isbn": "978-604-0-31102-3",
        "target_audience": "Học sinh lớp 10 THPT",
    },
    ("Công Nghệ", "10"): {
        "authors": ["GS.TS. Lê Huy Hoàng (Tổng Chủ biên)"],
        "publisher": "Nhà xuất bản Giáo dục Việt Nam",
        "publish_year": 2023,
        "page_count": 148,
        "price_vnd": 23000,
        "isbn": "978-604-0-31106-1",
        "target_audience": "Học sinh lớp 10 THPT",
    },
}


def infer_subject_and_grade(text: str) -> tuple[str, str]:
    """Suy luận nhanh môn học và khối lớp từ tiêu đề sách hoặc chữ OCR."""
    s = _norm(text)
    subj_map = [
        ("Ngữ Văn", ("ngu van", "van hoc", "lam van")),
        ("Toán", ("toan", "dai so", "hinh hoc", "giai tich")),
        ("Tiếng Anh", ("tieng anh", "english", "global success")),
        ("Vật Lí", ("vat li", "vat ly")),
        ("Hóa Học", ("hoa hoc",)),
        ("Sinh Học", ("sinh hoc",)),
        ("Lịch Sử", ("lich su",)),
        ("Địa Lí", ("dia li", "dia ly")),
        ("GDKT & PL", ("kinh te va phap luat", "giao duc cong dan", "gdcd", "gdkt")),
        ("Tin Học", ("tin hoc",)),
        ("Công Nghệ", ("cong nghe",)),
    ]
    subject = "Khác & Truyện"
    for label, kws in subj_map:
        if any(k in s for k in kws):
            subject = label
            break
    grade = "Khác"
    m_gr = re.search(r"\b(10|11|12)\b", s)
    if m_gr:
        grade = m_gr.group(1)
    return subject, grade


_NON_TEXTBOOK_KW = (
    "sach bai tap", "sbt", "bai tap", "chuyen de", "tham khao",
    "on thi", "luyen thi", "nang cao", "de thi", "boi duong",
    "giao trinh", "tu dien", "truyen", "tieu thuyet", "so tay",
)


def match_vn_textbook_catalog(title_or_query: str, subject: str = "", grade: str = "") -> dict | None:
    """Chỉ tra danh mục chuẩn SGK THPT Việt Nam khi cuốn sách thực sự là SGK tiếng Việt (KHÔNG áp cho sách nước ngoài)."""
    if not _is_vietnamese_text(title_or_query):
        return None
    qn_chk = _norm(title_or_query)
    if any(re.search(rf"\b{re.escape(kw)}\b", qn_chk) for kw in _NON_TEXTBOOK_KW):
        return None
    subj, gr = subject, grade
    if not subj or subj == "Khác & Truyện" or not gr or gr == "Khác":
        i_subj, i_gr = infer_subject_and_grade(title_or_query)
        if not subj or subj == "Khác & Truyện":
            subj = i_subj
        if not gr or gr == "Khác":
            gr = i_gr
    if subj == "Khác & Truyện" or gr not in ("10", "11", "12"):
        return None
    if (subj, gr) in VN_TEXTBOOK_CATALOG:
        return dict(VN_TEXTBOOK_CATALOG[(subj, gr)], subject=subj, grade=gr)
    if (subj, "10") in VN_TEXTBOOK_CATALOG:
        base_ref = dict(VN_TEXTBOOK_CATALOG[(subj, "10")], subject=subj, grade=gr)
        base_ref["target_audience"] = f"Học sinh lớp {gr} THPT"
        return base_ref
    return None


OFFLINE_POPULAR_BOOKS_CATALOG = [
    {"title": "Cho tôi xin một vé đi tuổi thơ", "authors": ["Nguyễn Nhật Ánh"], "publisher": "NXB Trẻ", "categories": ["Truyện dài", "Văn học thiếu nhi", "Tiểu thuyết"], "language": "vi"},
    {"title": "Tôi thấy hoa vàng trên cỏ xanh", "authors": ["Nguyễn Nhật Ánh"], "publisher": "NXB Trẻ", "categories": ["Truyện dài", "Văn học Việt Nam", "Tiểu thuyết"], "language": "vi"},
    {"title": "Mắt biếc", "authors": ["Nguyễn Nhật Ánh"], "publisher": "NXB Trẻ", "categories": ["Tiểu thuyết", "Văn học lãng mạn"], "language": "vi"},
    {"title": "Cô gái đến từ hôm qua", "authors": ["Nguyễn Nhật Ánh"], "publisher": "NXB Trẻ", "categories": ["Truyện dài", "Văn học tuổi học trò"], "language": "vi"},
    {"title": "Kính vạn hoa", "authors": ["Nguyễn Nhật Ánh"], "publisher": "NXB Kim Đồng", "categories": ["Truyện thiếu nhi", "Văn học"], "language": "vi"},
    {"title": "Làm bạn với bầu trời", "authors": ["Nguyễn Nhật Ánh"], "publisher": "NXB Trẻ", "categories": ["Truyện dài", "Văn học"], "language": "vi"},
    {"title": "Dế Mèn phiêu lưu ký", "authors": ["Tô Hoài"], "publisher": "NXB Kim Đồng", "categories": ["Truyện đồng thoại", "Văn học thiếu nhi"], "language": "vi"},
    {"title": "Đất rừng phương Nam", "authors": ["Đoàn Giỏi"], "publisher": "NXB Kim Đồng", "categories": ["Tiểu thuyết", "Văn học thiếu nhi"], "language": "vi"},
    {"title": "Số đỏ", "authors": ["Vũ Trọng Phụng"], "publisher": "NXB Văn Học", "categories": ["Tiểu thuyết", "Văn học hiện thực"], "language": "vi"},
    {"title": "Tắt đèn", "authors": ["Ngô Tất Tố"], "publisher": "NXB Văn Học", "categories": ["Tiểu thuyết", "Văn học hiện thực"], "language": "vi"},
    {"title": "Chí Phèo", "authors": ["Nam Cao"], "publisher": "NXB Văn Học", "categories": ["Truyện ngắn", "Văn học hiện thực"], "language": "vi"},
    {"title": "Đắc nhân tâm", "authors": ["Dale Carnegie"], "publisher": "NXB Tổng Hợp TP.HCM", "categories": ["Kỹ năng sống", "Tâm lý", "Phát triển bản thân"], "language": "vi"},
    {"title": "Quẳng gánh lo đi và vui sống", "authors": ["Dale Carnegie"], "publisher": "NXB Tổng Hợp TP.HCM", "categories": ["Kỹ năng sống", "Tâm lý"], "language": "vi"},
    {"title": "Hạt giống tâm hồn", "authors": ["Nhiều tác giả"], "publisher": "NXB Tổng Hợp TP.HCM", "categories": ["Kỹ năng sống", "Tâm lý"], "language": "vi"},
    {"title": "Nhà giả kim", "authors": ["Paulo Coelho"], "publisher": "NXB Hội Nhà Văn", "categories": ["Tiểu thuyết", "Văn học nước ngoài"], "language": "vi"},
    {"title": "Cây cam ngọt của tôi", "authors": ["José Mauro de Vasconcelos"], "publisher": "NXB Hội Nhà Văn", "categories": ["Tiểu thuyết", "Văn học nước ngoài"], "language": "vi"},
    {"title": "Hoàng tử bé", "authors": ["Antoine de Saint-Exupéry"], "publisher": "NXB Kim Đồng", "categories": ["Tiểu thuyết", "Truyện thiếu nhi"], "language": "vi"},
    {"title": "Tuổi trẻ đáng giá bao nhiêu", "authors": ["Rosie Nguyễn"], "publisher": "NXB Hội Nhà Văn", "categories": ["Kỹ năng sống", "Phát triển bản thân"], "language": "vi"},
    {"title": "Trên đường băng", "authors": ["Tony Buổi Sáng"], "publisher": "NXB Trẻ", "categories": ["Kỹ năng sống", "Tản văn"], "language": "vi"},
    {"title": "Cà phê cùng Tony", "authors": ["Tony Buổi Sáng"], "publisher": "NXB Trẻ", "categories": ["Kỹ năng sống", "Kinh doanh"], "language": "vi"},
    {"title": "Muôn kiếp nhân sinh", "authors": ["Nguyên Phong"], "publisher": "NXB Tổng Hợp TP.HCM", "categories": ["Tâm lý", "Triết lý sống"], "language": "vi"},
    {"title": "Dạy con làm giàu", "authors": ["Robert Kiyosaki"], "publisher": "NXB Trẻ", "categories": ["Kinh doanh", "Tài chính cá nhân", "Kinh tế"], "language": "vi"},
    {"title": "Cha giàu cha nghèo", "authors": ["Robert Kiyosaki"], "publisher": "NXB Trẻ", "categories": ["Kinh doanh", "Tài chính cá nhân", "Kinh tế"], "language": "vi"},
    {"title": "Thay đổi thói quen nguyên tử", "authors": ["James Clear"], "publisher": "NXB Thế Giới", "categories": ["Kỹ năng sống", "Phát triển bản thân"], "language": "vi"},
    {"title": "Sapiens Lược sử loài người", "authors": ["Yuval Noah Harari"], "publisher": "NXB Thế Giới", "categories": ["Khoa học", "Lịch sử", "Tri thức"], "language": "vi"},
    {"title": "Rừng Na Uy", "authors": ["Haruki Murakami"], "publisher": "NXB Hội Nhà Văn", "categories": ["Tiểu thuyết", "Văn học Nhật Bản"], "language": "vi"},
    {"title": "Doraemon", "authors": ["Fujiko F. Fujio"], "publisher": "NXB Kim Đồng", "categories": ["Truyện tranh", "Manga", "Thiếu nhi"], "language": "vi"},
    {"title": "Thám tử lừng danh Conan", "authors": ["Aoyama Gosho"], "publisher": "NXB Kim Đồng", "categories": ["Truyện tranh", "Manga", "Trinh thám"], "language": "vi"},
]


def match_offline_popular_catalog(query: str) -> dict | None:
    """So khớp ngoại tuyến an toàn với danh mục sách văn học / kỹ năng / truyện phổ biến tại Việt Nam."""
    qn = _norm(query)
    if not qn or len(qn) < 4:
        return None
    q_comp = _compact(qn)
    for rec in OFFLINE_POPULAR_BOOKS_CATALOG:
        tn = _norm(rec["title"])
        tc = _compact(tn)
        if qn == tn or q_comp == tc or tn in qn or tc in q_comp:
            return dict(rec)
        if len(qn) >= 6 and (qn in tn or difflib.SequenceMatcher(None, qn, tn).ratio() >= 0.84):
            return dict(rec)
    return None


def lookup_offline_catalog(query: str, cache: BookMetadataCache = None) -> dict:
    """Tra cứu siêu dữ liệu hoàn toàn cục bộ (0ms, 0 gọi mạng) từ Cache, danh mục SGK và danh mục sách phổ biến."""
    q = (query or "").strip()
    if not q or len(_compact(q)) < 4:
        return {"found": False, "sources": []}
    if cache is not None:
        cached = cache.get(q)
        if isinstance(cached, dict):
            is_found = bool(cached.get("found")) or ("found" not in cached and bool(cached.get("title")) and not cached.get("error"))
            if is_found:
                rec = dict(cached)
                rec["found"] = True
                rec.setdefault("sources", [rec.get("source") or "offline_cache"])
                rec["from_cache"] = True
                return rec
    vn_hit = match_vn_textbook_catalog(q)
    if vn_hit:
        subj = vn_hit.get("subject", "")
        gr = vn_hit.get("grade", "")
        base_t = f"{subj} {gr}".strip()
        keep_t = q if (len(q) > len(base_t) + 2 and not q.isdigit()) else (base_t or q)
        return {
            "found": True,
            "query": q,
            "title": keep_t,
            "authors": list(vn_hit.get("authors") or []),
            "publisher": vn_hit.get("publisher", ""),
            "categories": ["Sách giáo khoa", subj, f"Lớp {gr}".strip()],
            "isbn": vn_hit.get("isbn_ref", ""),
            "language": "vi",
            "ppdvn_verified": False,
            "sources": ["vn_catalog"],
        }
    off_hit = match_offline_popular_catalog(q)
    if off_hit:
        return {
            "found": True,
            "query": q,
            "title": off_hit.get("title") or q,
            "authors": list(off_hit.get("authors") or []),
            "publisher": off_hit.get("publisher") or "",
            "categories": list(off_hit.get("categories") or []),
            "language": off_hit.get("language") or "vi",
            "ppdvn_verified": False,
            "sources": ["offline_catalog"],
        }
    return {"found": False, "sources": []}


_VN_BUNDLE_RE = re.compile(r"\b(combo|bo\s*\d+|tron\s*bo|hop\s*qua|qua\s*tang)\b")


def _parse_vnd_int(val) -> int:
    if val is None:
        return 0
    if isinstance(val, (int, float)):
        v = int(round(val))
        return v if 1000 <= v <= 5000000 else 0
    digits = re.sub(r"[^\d]", "", str(val))
    if not digits:
        return 0
    v = int(digits)
    return v if 1000 <= v <= 5000000 else 0


_VOL_WORD_MAP = {"mot": "1", "hai": "2", "ba": "3", "bon": "4", "i": "1", "ii": "2", "iii": "3", "iv": "4"}
_BOOK_TYPE_FLAGS = (
    ("sbt", "sach bai tap", "bai tap"),
    ("chuyen de",),
    (
        "tham khao", "on thi", "luyen thi", "de thi", "nang cao", "boi duong",
        "hoc tot", "de hoc tot", "giai bai tap", "giai toan", "huong dan",
        "phuong phap", "cam nang", "tu hoc", "trong tam", "tuyen tap",
        "bo de", "bi quyet", "phan loai", "so tay", "chinh phuc",
    ),
)
_BOOK_SERIES_FLAGS = (
    ("ket noi tri thuc",),
    ("chan troi sang tao",),
    ("canh dieu",),
)


def _extract_vol_token(norm_txt: str) -> str:
    m = re.search(r"\btap\s*(\d+|mot|hai|ba|bon|i{1,3}|iv)\b", norm_txt)
    if not m:
        return ""
    tok = m.group(1)
    return _VOL_WORD_MAP.get(tok, tok)


def _extract_grade_set(norm_txt: str) -> set[str]:
    cleaned = re.sub(r"\btap\s*(\d+|mot|hai|ba|bon|i{1,3}|iv)\b", " ", norm_txt)
    return set(re.findall(r"\b(1[0-2]|[1-9])\b", cleaned))


def _has_book_match_conflict(qn: str, cn: str) -> bool:
    qv = _extract_vol_token(qn)
    cv = _extract_vol_token(cn)
    if qv and cv and qv != cv:
        return True
    qg = _extract_grade_set(qn)
    cg = _extract_grade_set(cn)
    if qg and cg and qg != cg:
        return True
    for grp in _BOOK_TYPE_FLAGS:
        q_has = any(re.search(rf"\b{re.escape(k)}\b", qn) for k in grp)
        c_has = any(re.search(rf"\b{re.escape(k)}\b", cn) for k in grp)
        if q_has != c_has:
            return True
    q_ser = next((i for i, grp in enumerate(_BOOK_SERIES_FLAGS) if any(k in qn for k in grp)), -1)
    c_ser = next((i for i, grp in enumerate(_BOOK_SERIES_FLAGS) if any(k in cn for k in grp)), -1)
    if q_ser >= 0 and c_ser >= 0 and q_ser != c_ser:
        return True
    return False


def _score_book_match(query_title: str, cand_title: str) -> float:
    qn = _norm(query_title)
    cn = _norm(cand_title)
    if not qn or not cn:
        return 0.0
    if _VN_BUNDLE_RE.search(cn) and not _VN_BUNDLE_RE.search(qn):
        return 0.0
    if _has_book_match_conflict(qn, cn):
        return 0.0
    seq = difflib.SequenceMatcher(None, qn, cn).ratio()
    q_toks = [t for t in qn.split() if len(t) >= 2 or t.isdigit()]
    c_toks_list = [t for t in cn.split() if len(t) >= 2 or t.isdigit()]
    c_toks = set(c_toks_list)
    q_set = set(q_toks)
    tok_cov = (sum(1 for t in q_toks if t in c_toks) / len(q_toks)) if q_toks else 0.0
    cand_cov = (sum(1 for t in c_toks_list if t in q_set) / len(c_toks_list)) if c_toks_list else 0.0
    tok_f1 = (2.0 * tok_cov * cand_cov / (tok_cov + cand_cov)) if (tok_cov + cand_cov) > 0 else 0.0
    return 0.45 * seq + 0.55 * tok_f1


def lookup_official_vn_price(
    title: str,
    publisher: str = "",
    isbn: str = "",
    timeout: float = 2.5,
    cache: BookMetadataCache = None,
    get_fn=None,
) -> dict:
    """
    Tra cứu giá bìa chính thống từ các trang NXB & nhà sách Việt Nam:
      - NXB Kim Đồng (nxbkimdong.com.vn)
      - Nhã Nam (nhanam.vn)
      - Nhà Sách Tiki API (tiki.vn, lấy original_price / price)
    Chạy song song tối đa 3.5s và lưu cache cục bộ.
    """
    q = " ".join(str(title or "").split()).strip()
    if not q or re.sub(r"[\s\-Xx]", "", q).isdigit():
        return {"found": False, "price_vnd": 0, "source": "", "error": "Thiếu tên sách hợp lệ"}

    cache_key = f"vn_price::{_norm(q)}::{_norm(publisher)}"
    if cache is not None:
        cached = cache.get(cache_key)
        if isinstance(cached, dict):
            out_c = dict(cached)
            out_c["from_cache"] = True
            return out_c

    import urllib.parse
    q_enc = urllib.parse.quote(q)
    eff_to = min(max(0.8, float(timeout or 2.5)), 2.5)
    getter = get_fn or _HTTP_SESSION.get
    hdrs = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    pub_norm = _norm(publisher)

    def _fetch_sapo(domain: str, label: str):
        url = f"https://{domain}/search?type=product&q={q_enc}&view=json"
        cands = []
        try:
            resp = getter(url, headers=hdrs, timeout=eff_to)
            if int(getattr(resp, "status_code", 0) or 0) != 200:
                return cands
            data = resp.json()
            for item in (data.get("results") or [])[:6]:
                ctitle = str(item.get("title") or "").strip()
                price_v = _parse_vnd_int(item.get("price"))
                if not ctitle or not price_v:
                    continue
                sc = _score_book_match(q, ctitle)
                if sc < 0.64:
                    continue
                if ("kim dong" in pub_norm and "kimdong" in domain) or ("nha nam" in pub_norm and "nhanam" in domain):
                    sc += 0.25
                rel_url = str(item.get("url") or "").strip()
                full_url = f"https://{domain}{rel_url}" if rel_url.startswith("/") else rel_url
                cands.append({
                    "score": sc,
                    "price_vnd": price_v,
                    "source": domain,
                    "source_label": label,
                    "matched_title": ctitle,
                    "url": full_url,
                    "author": "",
                })
        except Exception:
            _LOG.debug("Bỏ qua lỗi (%s:1116)", __name__, exc_info=True)
        return cands

    def _fetch_tiki():
        url = f"https://tiki.vn/api/v2/products?limit=6&category=8322&q={q_enc}"
        cands = []
        try:
            resp = getter(url, headers=hdrs, timeout=eff_to)
            if int(getattr(resp, "status_code", 0) or 0) != 200:
                return cands
            data = resp.json()
            for item in (data.get("data") or [])[:6]:
                ctitle = str(item.get("name") or "").strip()
                price_v = _parse_vnd_int(item.get("original_price")) or _parse_vnd_int(item.get("price"))
                if not ctitle or not price_v:
                    continue
                sc = _score_book_match(q, ctitle)
                if sc < 0.64:
                    continue
                u_path = str(item.get("url_path") or "").strip().lstrip("/")
                full_url = f"https://tiki.vn/{u_path}" if u_path else ""
                cands.append({
                    "score": sc,
                    "price_vnd": price_v,
                    "source": "tiki.vn",
                    "source_label": "Nhà Sách Tiki (Giá bìa)",
                    "matched_title": ctitle,
                    "url": full_url,
                    "author": str(item.get("author_name") or "").strip(),
                })
        except Exception:
            _LOG.debug("Bỏ qua lỗi (%s:1147)", __name__, exc_info=True)
        return cands

    all_cands = []
    with ThreadPoolExecutor(max_workers=3) as pool:
        futs = [
            pool.submit(_fetch_sapo, "nxbkimdong.com.vn", "NXB Kim Đồng"),
            pool.submit(_fetch_sapo, "nhanam.vn", "Nhã Nam"),
            pool.submit(_fetch_tiki),
        ]
        for f in futs:
            try:
                all_cands.extend(f.result())
            except Exception:
                _LOG.debug("Bỏ qua lỗi (%s:1161)", __name__, exc_info=True)

    if not all_cands:
        res = {"found": False, "price_vnd": 0, "source": "", "source_label": "", "matched_title": "", "url": "", "author": "", "from_cache": False}
    else:
        best = max(all_cands, key=lambda c: c["score"])
        res = {
            "found": True,
            "price_vnd": best["price_vnd"],
            "source": best["source"],
            "source_label": best["source_label"],
            "matched_title": best["matched_title"],
            "url": best["url"],
            "author": best["author"],
            "from_cache": False,
        }

    if cache is not None:
        ttl_s = getattr(cache, "positive_ttl_sec", 30.0 * 86400.0) if res["found"] else getattr(cache, "negative_ttl_sec", 900.0)
        cache.put(cache_key, res, ttl=ttl_s)
    return res


def compute_cover_similarity(img_bgr, thumb_bytes: bytes) -> float:
    """
    So sánh độ giống bìa sách trực quan (0.0..1.0) giữa ảnh chụp camera (`img_bgr`)
    và ảnh bìa tải từ mạng (`thumb_bytes`) bằng HSV Color Histogram + Grayscale Correlation.
    """
    if img_bgr is None or not thumb_bytes:
        return 0.0
    try:
        import cv2
        import numpy as np
        arr = np.frombuffer(thumb_bytes, dtype=np.uint8)
        thumb = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if thumb is None or getattr(thumb, "size", 0) == 0 or getattr(img_bgr, "size", 0) == 0:
            return 0.0

        h_cam, w_cam = img_bgr.shape[:2]
        if h_cam < 16 or w_cam < 16:
            return 0.0
        # Cắt vùng trung tâm 80% để giảm ảnh hưởng nền băng tải
        y0, y1 = int(h_cam * 0.1), int(h_cam * 0.9)
        x0, x1 = int(w_cam * 0.1), int(w_cam * 0.9)
        cam_crop = img_bgr[y0:y1, x0:x1] if (y1 > y0 and x1 > x0) else img_bgr

        hsv1 = cv2.cvtColor(cv2.resize(cam_crop, (128, 160)), cv2.COLOR_BGR2HSV)
        hsv2 = cv2.cvtColor(cv2.resize(thumb, (128, 160)), cv2.COLOR_BGR2HSV)
        hist1 = cv2.calcHist([hsv1], [0, 1, 2], None, [12, 8, 4], [0, 180, 0, 256, 0, 256])
        hist2 = cv2.calcHist([hsv2], [0, 1, 2], None, [12, 8, 4], [0, 180, 0, 256, 0, 256])
        cv2.normalize(hist1, hist1, 0, 1, cv2.NORM_MINMAX)
        cv2.normalize(hist2, hist2, 0, 1, cv2.NORM_MINMAX)
        hist_sim = float(cv2.compareHist(hist1, hist2, cv2.HISTCMP_CORREL))
        hist_sim = max(0.0, min(1.0, (hist_sim + 1.0) / 2.0))

        g1 = cv2.cvtColor(cv2.resize(cam_crop, (64, 64)), cv2.COLOR_BGR2GRAY).astype(np.float32)
        g2 = cv2.cvtColor(cv2.resize(thumb, (64, 64)), cv2.COLOR_BGR2GRAY).astype(np.float32)
        g1 = (g1 - g1.mean()) / (g1.std() + 1e-6)
        g2 = (g2 - g2.mean()) / (g2.std() + 1e-6)
        ncc = float(np.mean(g1 * g2))
        struct_sim = max(0.0, min(1.0, (ncc + 1.0) / 2.0))

        return round(0.65 * hist_sim + 0.35 * struct_sim, 4)
    except Exception:
        return 0.0


def _fetch_tiki_product_detail(
    product_id: int | str,
    timeout: float = 2.5,
    get_fn=None,
) -> dict:
    """Lấy chi tiết tác giả, đồng tác giả, NXB, năm XB, số trang, khổ cỡ, ISBN, giá bìa từ Tiki Product API."""
    pid = str(product_id or "").strip()
    if not pid:
        return {}
    getter = get_fn or _HTTP_SESSION.get
    hdrs = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    try:
        resp = getter(f"https://tiki.vn/api/v2/products/{pid}", headers=hdrs, timeout=float(timeout or 2.5))
        if int(getattr(resp, "status_code", 0) or 0) != 200:
            return {}
        data = resp.json() if hasattr(resp, "json") else {}
        if not isinstance(data, dict):
            return {}

        authors_list = []
        for au in (data.get("authors") or []):
            nm = str(au.get("name") or "").strip() if isinstance(au, dict) else str(au or "").strip()
            if nm and nm not in authors_list:
                authors_list.append(nm)
        author = authors_list[0] if authors_list else str(data.get("author_name") or "").strip()
        co_authors = ", ".join(authors_list[1:]) if len(authors_list) > 1 else ""

        publisher = ""
        publish_year = ""
        page_count = ""
        size_cm = ""
        translator = ""
        isbn = ""
        for spec in (data.get("specifications") or []):
            for attr in (spec.get("attributes") or []):
                code = str(attr.get("code") or "").strip().lower()
                val = html_lib.unescape(re.sub(r"<[^>]+>", " ", str(attr.get("value") or "")).strip())
                if not val:
                    continue
                if code in ("publisher_vn", "manufacturer", "issuing_company") and not publisher:
                    if code == "publisher_vn" or not publisher:
                        publisher = val
                elif code == "publication_date" and not publish_year:
                    m_yr = re.search(r"\b(19\d{2}|20\d{2})\b", val)
                    if m_yr:
                        publish_year = m_yr.group(1)
                elif code == "number_of_page" and not page_count:
                    m_pg = re.search(r"\d+", val)
                    if m_pg:
                        page_count = m_pg.group(0)
                elif code == "dimensions" and not size_cm:
                    m_sz = re.search(r"(\d+(?:[.,]\d+)?\s*[x×]\s*\d+(?:[.,]\d+)?)", val)
                    if m_sz:
                        size_cm = re.sub(r"\s*[x×]\s*", " x ", m_sz.group(1).replace(",", "."))
                    else:
                        size_cm = val[:30]
                elif code == "translator" and not translator:
                    translator = val
                elif code in ("isbn13", "isbn", "book_isbn") and not isbn:
                    digits = re.sub(r"[^0-9]", "", val)
                    if len(digits) in (10, 13):
                        isbn = digits

        price_v = _parse_vnd_int(data.get("original_price")) or _parse_vnd_int(data.get("price"))
        return {
            "author": author,
            "co_authors": co_authors,
            "authors": authors_list,
            "publisher": publisher,
            "publish_year": publish_year,
            "page_count": page_count,
            "size_cm": size_cm,
            "translator": translator,
            "isbn": isbn,
            "price_vnd": price_v,
        }
    except Exception:
        return {}


def lookup_slims_web_match(
    title: str,
    img_bgr=None,
    publisher: str = "",
    isbn: str = "",
    google_books_api_key: str = "",
    timeout: float = 2.2,
    cache: BookMetadataCache = None,
    get_fn=None,
    author: str = "",
    curriculum: str = "",
) -> dict:
    """
    Tra cứu mạng đa nguồn (Tiki + PPDVN + NXB Kim Đồng/Nhã Nam + Google Books) kết hợp
    so khớp trực quan ảnh bìa (`compute_cover_similarity`) để nội suy chính xác tác giả,
    đồng tác giả, NXB, năm XB, số trang, khổ cỡ, giá bìa và ISBN.
    """
    import urllib.parse

    q_title = " ".join(str(title or "").split()).strip()
    q_author = " ".join(str(author or "").split()).strip()
    q_curr = str(curriculum or "").strip().lower()
    q_isbn = re.sub(r"[^0-9Xx]", "", str(isbn or "").strip())
    if not q_title and not q_isbn:
        return {"found": False, "sources": []}

    def _is_ct2018_title(t_str: str) -> bool:
        nt = _norm(t_str)
        return any(k in nt for k in ("ket noi tri thuc", "chan troi sang tao", "canh dieu", "global success"))

    is_numeric_title = bool(q_title and re.sub(r"[\s\-Xx]", "", q_title).isdigit())
    eff_title = "" if is_numeric_title else q_title
    q_for_meta = q_isbn or (f"{eff_title} {q_author}".strip() if (eff_title and q_author) else eff_title)

    eff_to = min(max(1.0, float(timeout or 2.2)), 5.0)
    getter = get_fn or _HTTP_SESSION.get
    hdrs = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    pub_norm = _norm(publisher)

    def _search_tiki():
        if not eff_title and not q_isbn:
            return []
        q_enc = urllib.parse.quote(eff_title or q_isbn)
        url = f"https://tiki.vn/api/v2/products?limit=6&category=8322&q={q_enc}"
        out = []
        try:
            resp = getter(url, headers=hdrs, timeout=min(eff_to, 1.3))
            if int(getattr(resp, "status_code", 0) or 0) != 200:
                return out
            data = resp.json() if hasattr(resp, "json") else {}
            for item in (data.get("data") or [])[:6]:
                ctitle = str(item.get("name") or "").strip()
                if not ctitle:
                    continue
                if q_curr == "ct2006" and _is_ct2018_title(ctitle):
                    continue
                sc = _score_book_match(eff_title, ctitle) if eff_title else 0.72
                if eff_title and sc < 0.58:
                    continue
                price_v = _parse_vnd_int(item.get("original_price")) or _parse_vnd_int(item.get("price"))
                u_path = str(item.get("url_path") or "").strip().lstrip("/")
                out.append({
                    "source": "tiki.vn",
                    "source_label": "Nhà Sách Tiki",
                    "product_id": item.get("id"),
                    "matched_title": ctitle,
                    "title_score": sc,
                    "price_vnd": price_v,
                    "author": str(item.get("author_name") or "").strip(),
                    "thumbnail_url": str(item.get("thumbnail_url") or "").strip(),
                    "url": f"https://tiki.vn/{u_path}" if u_path else "",
                })
        except Exception:
            _LOG.debug("Bỏ qua lỗi (%s:1381)", __name__, exc_info=True)
        return out

    def _search_sapo(domain: str, label: str):
        if not eff_title:
            return []
        q_enc = urllib.parse.quote(eff_title)
        url = f"https://{domain}/search?type=product&q={q_enc}&view=json"
        out = []
        try:
            resp = getter(url, headers=hdrs, timeout=min(eff_to, 1.2))
            if int(getattr(resp, "status_code", 0) or 0) != 200:
                return out
            data = resp.json() if hasattr(resp, "json") else {}
            for item in (data.get("results") or [])[:5]:
                ctitle = str(item.get("title") or "").strip()
                if not ctitle:
                    continue
                if q_curr == "ct2006" and _is_ct2018_title(ctitle):
                    continue
                sc = _score_book_match(eff_title, ctitle)
                if sc < 0.62:
                    continue
                if ("kim dong" in pub_norm and "kimdong" in domain) or ("nha nam" in pub_norm and "nhanam" in domain):
                    sc += 0.15
                rel_url = str(item.get("url") or "").strip()
                img_u = str(item.get("featured_image") or item.get("image") or "").strip()
                if img_u.startswith("//"):
                    img_u = "https:" + img_u
                out.append({
                    "source": domain,
                    "source_label": label,
                    "product_id": "",
                    "matched_title": ctitle,
                    "title_score": sc,
                    "price_vnd": _parse_vnd_int(item.get("price")),
                    "author": "",
                    "thumbnail_url": img_u,
                    "url": f"https://{domain}{rel_url}" if rel_url.startswith("/") else rel_url,
                })
        except Exception:
            _LOG.debug("Bỏ qua lỗi (%s:1422)", __name__, exc_info=True)
        return out

    def _search_openlibrary_meta():
        if get_fn is not None or (not eff_title and not q_isbn):
            return {}
        try:
            q_ol = q_isbn or (f"{eff_title} {q_author}".strip() if q_author else eff_title)
            q_enc = urllib.parse.quote(q_ol)
            url = (
                f"https://openlibrary.org/search.json?q={q_enc}&limit=3"
                "&fields=title,author_name,publisher,first_publish_year,number_of_pages_median,isbn"
            )
            resp = getter(url, headers=hdrs, timeout=min(eff_to, 1.4))
            if int(getattr(resp, "status_code", 0) or 0) != 200:
                return {}
            docs = (resp.json() or {}).get("docs") or []
            for d in docs:
                d_title = str(d.get("title") or "").strip()
                if eff_title and _score_book_match(eff_title, d_title) < 0.45:
                    continue
                isbns = [re.sub(r"[^0-9Xx]", "", str(x)) for x in (d.get("isbn") or [])]
                isbn13 = next((x for x in isbns if len(x) == 13 and x.startswith(("978", "979"))), "")
                isbn10 = next((x for x in isbns if len(x) == 10), "")
                aus = [str(a).strip() for a in (d.get("author_name") or []) if str(a).strip()]
                pubs = [str(p).strip() for p in (d.get("publisher") or []) if str(p).strip()]
                pg = d.get("number_of_pages_median")
                return {
                    "title": d_title,
                    "author": aus[0] if aus else "",
                    "publisher": pubs[0] if pubs else "",
                    "publish_year": str(d.get("first_publish_year") or "").strip(),
                    "page_count": str(int(pg)) if pg else "",
                    "isbn": isbn13 or isbn10,
                }
        except Exception:
            _LOG.debug("Bỏ qua lỗi (%s:1458)", __name__, exc_info=True)
        return {}

    is_vn_q = _is_vietnamese_text(eff_title) if eff_title else True
    is_sgk_q = (q_curr in ("ct2006", "ct2018")) or ("giao duc" in pub_norm)
    with ThreadPoolExecutor(max_workers=5) as pool:
        f_tiki = pool.submit(_search_tiki)
        f_kd = pool.submit(_search_sapo, "nxbkimdong.com.vn", "NXB Kim Đồng") if (is_vn_q and not is_sgk_q) else None
        f_nn = pool.submit(_search_sapo, "nhanam.vn", "Nhã Nam") if (is_vn_q and not is_sgk_q) else None
        f_ol = pool.submit(_search_openlibrary_meta) if (get_fn is None and not is_vn_q) else None
        f_meta = pool.submit(
            lookup_book_metadata,
            q_for_meta,
            google_books_api_key=google_books_api_key,
            cache=cache,
            timeout=min(eff_to, 1.5),
            gb_get_fn=get_fn,
            ppdvn_get_fn=get_fn,
        )
        cands = []
        for f in (f_tiki, f_kd, f_nn):
            if f is None:
                continue
            try:
                cands.extend(f.result())
            except Exception:
                _LOG.debug("Bỏ qua lỗi (%s:1483)", __name__, exc_info=True)
        try:
            meta_res = f_meta.result() or {}
            if q_curr == "ct2006" and meta_res.get("found") and _is_ct2018_title(meta_res.get("title") or ""):
                meta_res = {}
        except Exception:
            meta_res = {}
        try:
            ol_res = (f_ol.result() or {}) if f_ol is not None else {}
        except Exception:
            ol_res = {}

    # So khớp trực quan ảnh bìa với tối đa 3 ứng viên hàng đầu
    if img_bgr is not None and cands:
        top_cands = sorted(cands, key=lambda c: c["title_score"], reverse=True)[:3]
        thumb_urls = [c["thumbnail_url"] for c in top_cands if c.get("thumbnail_url")]
        if thumb_urls:
            def _dl_thumb(u: str) -> tuple[str, bytes]:
                try:
                    r = getter(u, headers=hdrs, timeout=0.7)
                    if int(getattr(r, "status_code", 0) or 0) == 200:
                        return u, getattr(r, "content", b"") or b""
                except Exception:
                    _LOG.debug("Bỏ qua lỗi (%s:1506)", __name__, exc_info=True)
                return u, b""

            thumb_map = {}
            with ThreadPoolExecutor(max_workers=3) as tpool:
                for u, b in tpool.map(_dl_thumb, thumb_urls):
                    if b:
                        thumb_map[u] = b
            for c in top_cands:
                tb = thumb_map.get(c.get("thumbnail_url") or "")
                if tb:
                    sim = compute_cover_similarity(img_bgr, tb)
                    c["cover_similarity"] = sim
                    c["total_score"] = c["title_score"] + 0.35 * sim
                else:
                    c["cover_similarity"] = 0.0
                    c["total_score"] = c["title_score"]
        for c in cands:
            c.setdefault("cover_similarity", 0.0)
            c.setdefault("total_score", c["title_score"])
    else:
        for c in cands:
            c["cover_similarity"] = 0.0
            c["total_score"] = c["title_score"]

    best_cand = max(cands, key=lambda c: c["total_score"]) if cands else None
    tiki_detail = {}
    if best_cand and best_cand.get("source") == "tiki.vn" and best_cand.get("product_id"):
        tiki_detail = _fetch_tiki_product_detail(best_cand["product_id"], timeout=1.2, get_fn=get_fn)

    out: dict = {
        "found": bool(best_cand or (meta_res and meta_res.get("found")) or ol_res),
        "sources": [],
    }
    if not out["found"]:
        return out

    # Hợp nhất thông tin từ Tiki Detail -> Meta (PPDVN / Google Books) -> OpenLibrary -> Candidate
    authors_meta = list(meta_res.get("authors") or []) if meta_res.get("found") else []
    meta_author = authors_meta[0] if authors_meta else ""
    meta_co = ", ".join(authors_meta[1:]) if len(authors_meta) > 1 else ""

    out["title"] = (best_cand.get("matched_title") if best_cand else "") or (meta_res.get("title") if meta_res.get("found") else "") or ol_res.get("title") or eff_title
    out["matched_title"] = best_cand.get("matched_title", "") if best_cand else out["title"]
    out["author"] = tiki_detail.get("author") or meta_author or (best_cand.get("author") if best_cand else "") or ol_res.get("author") or ""
    out["co_authors"] = tiki_detail.get("co_authors") or meta_co or ""
    if out["author"] or out["co_authors"]:
        out["authors"] = [x.strip() for x in [out["author"], *out["co_authors"].split(",")] if x.strip()]
    out["translator"] = tiki_detail.get("translator") or (meta_res.get("translator") if meta_res.get("found") else "") or ""
    tiki_pub = tiki_detail.get("publisher") or ""
    meta_pub = (meta_res.get("publisher") if meta_res.get("found") else "") or ""
    if best_cand and best_cand.get("source") == "tiki.vn" and best_cand.get("cover_similarity", 0.0) < 0.35 and not _is_vietnamese_text(eff_title) and (meta_pub or ol_res.get("publisher")):
        out["publisher"] = meta_pub or ol_res.get("publisher") or ""
    else:
        out["publisher"] = tiki_pub or meta_pub or ol_res.get("publisher") or ""

    pdate = str((meta_res.get("published_date") if meta_res.get("found") else "") or "")
    m_yr = re.search(r"\b(19\d{2}|20\d{2})\b", pdate)
    out["publish_year"] = tiki_detail.get("publish_year") or (m_yr.group(1) if m_yr else "") or ol_res.get("publish_year") or ""
    out["page_count"] = tiki_detail.get("page_count") or (str(meta_res.get("page_count") or "") if meta_res.get("found") else "") or ol_res.get("page_count") or ""
    out["size_cm"] = tiki_detail.get("size_cm") or ""
    out["isbn"] = tiki_detail.get("isbn") or (meta_res.get("isbn") if meta_res.get("found") else "") or ol_res.get("isbn") or q_isbn

    pr_val = int(tiki_detail.get("price_vnd") or (best_cand.get("price_vnd") if best_cand else 0) or 0)
    if pr_val > 0:
        out["price_vnd"] = pr_val
        out["price_source"] = (best_cand.get("source_label") or best_cand.get("source") or "web_match") if best_cand else "web_match"
    elif meta_res.get("found") and meta_res.get("price") and str(meta_res.get("currency") or "").upper() == "VND":
        pr_gb = _parse_vnd_int(meta_res.get("price"))
        if pr_gb > 0:
            out["price_vnd"] = pr_gb
            out["price_source"] = "google_books"

    if best_cand:
        out["cover_similarity"] = best_cand.get("cover_similarity", 0.0)
        out["web_match_url"] = best_cand.get("url", "")
        out["web_match_source"] = best_cand.get("source_label") or best_cand.get("source") or ""
        out["sources"].append(best_cand.get("source") or "web_match")
    if meta_res.get("found"):
        for s in (meta_res.get("sources") or []):
            if s not in out["sources"]:
                out["sources"].append(s)
    return out


def _extract_ai_json(raw_txt: str):
    """Phân tích JSON trả về từ Cloud Vision (Gemini/OpenRouter) an toàn."""
    cleaned = re.sub(r"<think>.*?</think>", "", str(raw_txt or ""), flags=re.S).strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.I)
    cleaned = re.sub(r"\s*```$", "", cleaned).strip()
    try:
        parsed = json.loads(cleaned)
        return parsed[0] if isinstance(parsed, list) and parsed else parsed
    except Exception:
        m_js = re.search(r"\{.*\}", cleaned, flags=re.S)
        if m_js:
            try:
                return json.loads(m_js.group(0))
            except Exception:
                return None
    return None


def enrich_book_dossier(
    query: str,
    image_path: str = "",
    google_books_api_key: str = "",
    gemini_api_key: str = "",
    gemini_model: str = "gemini-flash-lite-latest",
    timeout: float = 12.0,
    cloud_provider: str = "gemini",
    openrouter_api_key: str = "",
    openrouter_model: str = "google/gemini-2.5-flash-lite",
) -> dict:
    """
    Làm giàu hồ sơ chi tiết 1 cuốn sách từ ảnh chụp + chữ OCR (hỗ trợ cả sách Việt Nam & sách ngoại văn):
      1. Tra cứu Google Books API + Cục Xuất bản Việt Nam (PPDVN) để lấy ISBN, NXB, tác giả, giá, số trang.
      2. Nếu có Gemini API Key -> tận dụng TOÀN BỘ thông tin nhìn thấy trên bìa sách (tên chính, phụ đề/bộ sách,
         tác giả, dịch giả, nhà xuất bản thật — kể cả NXB nước ngoài như Vintage/Penguin/O'Reilly, ngôn ngữ,
         điểm nổi bật/giải thưởng in trên bìa, tình trạng bìa) và tạo tóm tắt nội dung CỤ THỂ (4-6 câu nêu rõ
         nhân vật/tác phẩm/chương mục đặc trưng của riêng cuốn sách đó).
      3. Chỉ đối chiếu Danh mục chuẩn SGK THPT Việt Nam khi xác nhận đây là SGK Việt Nam.
    """
    q = (query or "").strip()
    base = lookup_book_metadata(q, google_books_api_key=google_books_api_key, timeout=6.0) if q else {
        "found": False, "sources": [], "ppdvn_verified": False
    }
    init_subj, init_grade = infer_subject_and_grade(base.get("title") or q)
    is_vn = _is_vietnamese_text(base.get("title") or q)

    dossier = {
        "title": base.get("title") or q or "",
        "subtitle": "",
        "edition_series": "",
        "authors": list(base.get("authors") or []),
        "publisher": base.get("publisher") or "",
        "published_date": base.get("published_date") or "",
        "publish_year": None,
        "page_count": base.get("page_count"),
        "isbn": base.get("isbn") or "",
        "registration_no": base.get("registration_no") or "",
        "partner": base.get("partner") or "",
        "translator": base.get("translator") or "",
        "categories": list(base.get("categories") or []),
        "subject": init_subj,
        "grade": init_grade,
        "price_vnd": None,
        "original_price": "",
        "price_source": "",
        "currency": base.get("currency") or ("VND" if is_vn else "USD"),
        "language": base.get("language") or ("vi" if is_vn else "en"),
        "summary": base.get("description") or "",
        "key_topics": [],
        "cover_highlights": [],
        "target_audience": "",
        "cover_condition": "",
        "ppdvn_verified": bool(base.get("ppdvn_verified")),
        "sources": list(base.get("sources") or []),
        "enriched_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }

    # Trích năm xuất bản & quy đổi giá tiền chuẩn (kể cả USD/GBP/EUR từ Google Books)
    m_yr = re.search(r"(19\d{2}|20\d{2})", str(dossier["published_date"] or ""))
    if m_yr:
        dossier["publish_year"] = int(m_yr.group(1))
    if base.get("price"):
        try:
            raw_p = float(base["price"])
            cur = str(base.get("currency") or "VND").upper()
            rate_map = {"USD": 25500, "EUR": 27500, "GBP": 32000, "VND": 1}
            if cur in rate_map and cur != "VND":
                dossier["original_price"] = f"{raw_p:g} {cur}"
                dossier["price_vnd"] = int(round(raw_p * rate_map[cur] / 1000.0) * 1000)
            else:
                dossier["price_vnd"] = int(round(raw_p))
            dossier["price_source"] = "google_books"
        except Exception as e:
            dbglog.log_debug_error("ERR_BOOK_PRICE_PARSE", "Không phân tích được giá bìa từ Google Books", level="WARNING", err=e)
    if dossier["price_vnd"] is None and q:
        extracted_p = extract_price_vnd(q)
        if extracted_p:
            dossier["price_vnd"] = extracted_p
            dossier["price_source"] = "cover_ocr"

    # Gọi Cloud Vision (OpenRouter hoặc Google Gemini theo cấu hình) để khai thác TOÀN BỘ thông tin trên bìa + tạo tóm tắt CỤ THỂ bằng tiếng Việt
    prov = str(cloud_provider or "gemini").strip().lower()
    or_key = str(openrouter_api_key or "").strip()
    gem_key = str(gemini_api_key or "").strip()
    has_any_cloud = bool(or_key or gem_key)
    if has_any_cloud and (q or (image_path and os.path.isfile(image_path))):
        try:
            import base64
            b64 = ""
            mime = "image/jpeg"
            has_img = bool(image_path and os.path.isfile(image_path))
            if has_img:
                with open(image_path, "rb") as f:
                    b64 = base64.b64encode(f.read()).decode("ascii")
                mime = "image/png" if image_path.lower().endswith(".png") else "image/jpeg"

            known_hint = json.dumps({
                "ocr_or_title": q,
                "api_publisher": dossier["publisher"],
                "isbn": dossier["isbn"],
                "authors": dossier["authors"],
                "language": dossier["language"],
            }, ensure_ascii=False)
            prompt = (
                "Bạn là chuyên gia biên mục thư viện am hiểu cả sách Việt Nam lẫn sách ngoại văn quốc tế. "
                f"Hãy phân tích kỹ ảnh bìa cuốn sách cùng dữ liệu OCR/API đã có: {known_hint}\n"
                "YÊU CẦU QUAN TRỌNG:\n"
                "1. KHAI THÁC TOÀN BỘ THÔNG TIN HỮU ÍCH TỪ BÌA SÁCH: tên chính, phụ đề/bộ sách (edition_series), "
                "tác giả, dịch giả (nếu có), nhà xuất bản CHÍNH XÁC (nếu là sách nước ngoài như Vintage International, "
                "Penguin, Bloomsbury, O'Reilly... thì ghi đúng NXB nước ngoài, TUYỆT ĐỐI KHÔNG gán nhầm NXB Giáo dục Việt Nam), "
                "ngôn ngữ gốc (VD: 'Tiếng Anh', 'Tiếng Việt'), các điểm nổi bật/lời giới thiệu/giải thưởng in trên bìa (cover_highlights).\n"
                "2. TÓM TẮT NỘI DUNG PHẢI CỤ THỂ, SÂU SẮC (4–6 câu tiếng Việt): Tuyệt đối KHÔNG viết câu chung chung kiểu "
                "'cuốn sách mang lại kiến thức bổ ích'. Phải nêu rõ cốt truyện/nhân vật/bối cảnh (nếu là tiểu thuyết như "
                "Master, Margarita, Woland ở Moskva thập niên 1930...) HOẶC các chương/tác phẩm/kiến thức cụ thể bên trong "
                "(nếu là SGK/chuyên khảo), và giá trị thực tế người đọc nhận được.\n"
                "3. Nếu bìa trước không in giá tiền/số trang/ISBN, hãy bổ sung giá trị chuẩn theo ấn phẩm thực tế của cuốn sách đó "
                "(nếu sách ngoại văn ghi thêm original_price như '16.95 USD' và quy đổi price_vnd tương ứng).\n"
                "CHỈ trả về 1 JSON hợp lệ (không markdown) theo đúng các khóa:\n"
                '{"is_book": true/false, "title": "tên đầy đủ cuốn sách", '
                '"subtitle": "phụ đề hoặc tên tập/bộ sách nếu có, không có để rỗng", '
                '"edition_series": "tên bộ sách / ấn bản (VD: Vintage International, Kết nối tri thức...)", '
                '"authors": ["tên tác giả thật hoặc Tổng chủ biên"], '
                '"translator": "tên dịch giả nếu nhìn thấy trên bìa hoặc biết, không có để rỗng", '
                '"publisher": "nhà xuất bản chính xác của ấn phẩm này", '
                '"language": "Tiếng Việt / Tiếng Anh / Song ngữ...", '
                '"publish_year": năm_xuất_bản_số_nguyên, '
                '"page_count": số_trang_chuẩn_số_nguyên, '
                '"isbn": "mã ISBN-13 của ấn phẩm", '
                '"price_vnd": giá_bìa_VNĐ_số_nguyên, '
                '"original_price": "giá ngoại tệ nếu là sách nước ngoài (VD: 17.00 USD), sách Việt để rỗng", '
                '"price_source": "cover" hoặc "catalog_ref", '
                '"subject": "1 trong: Toán, Ngữ Văn, Tiếng Anh, Vật Lí, Hóa Học, Sinh Học, Lịch Sử, Địa Lí, GDKT & PL, Tin Học, Công Nghệ, Khác & Truyện", '
                '"grade": "10, 11, 12 hoặc Khác", "category": "thể loại cụ thể (VD: Tiểu thuyết kinh điển Nga, Sách giáo khoa THPT...)", '
                '"target_audience": "đối tượng đọc phù hợp", '
                '"summary": "tóm tắt CỤ THỂ 4-6 câu tiếng Việt về nội dung, nhân vật/tác phẩm/chương mục thực tế của cuốn sách", '
                '"key_topics": ["chương / chủ đề / tuyến truyện cụ thể 1", "2", "3", "4"], '
                '"cover_highlights": ["chi tiết/dòng chữ nổi bật trích từ bìa sách 1", "chi tiết 2"], '
                '"cover_condition": "đánh giá ngắn tình trạng bìa sách (VD: Bìa nguyên vẹn, rõ chữ)"}'
            )

            def _call_openrouter_enrich():
                content_parts = [{"type": "text", "text": prompt}]
                if has_img and b64:
                    content_parts.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}})
                headers = {
                    "Authorization": f"Bearer {or_key}",
                    "Content-Type": "application/json",
                    "HTTP-Referer": "https://booksort.local",
                    "X-Title": "BookSort AI",
                }
                or_mod = str(openrouter_model or "google/gemini-2.5-flash-lite").strip()
                r = requests.post(
                    "https://openrouter.ai/api/v1/chat/completions",
                    headers=headers,
                    json={
                        "model": or_mod,
                        "temperature": 0.25,
                        "max_tokens": 1500,
                        "response_format": {"type": "json_object"},
                        "messages": [{"role": "user", "content": content_parts}],
                    },
                    timeout=max(18.0, float(timeout)),
                )
                if r.status_code != 200:
                    return None
                c0 = (r.json().get("choices") or [{}])[0]
                msg_c = (c0.get("message") or {}).get("content")
                if isinstance(msg_c, list):
                    raw_t = "\n".join(str(p.get("text", "")) for p in msg_c if isinstance(p, dict)).strip()
                else:
                    raw_t = str(msg_c or "").strip()
                return _extract_ai_json(raw_t)

            def _call_gemini_enrich():
                parts = []
                if has_img and b64:
                    parts.append({"inline_data": {"mime_type": mime, "data": b64}})
                parts.append({"text": prompt})
                model = (gemini_model or "gemini-flash-lite-latest").replace("models/", "")
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
                resp = None
                for _try in range(2):
                    resp = requests.post(
                        url,
                        params={"key": gem_key},
                        json={
                            "contents": [{"parts": parts}],
                            "generationConfig": {
                                "temperature": 0.25,
                                "maxOutputTokens": 1500,
                                "responseMimeType": "application/json",
                            },
                        },
                        timeout=max(18.0, float(timeout)),
                    )
                    if resp.status_code == 200:
                        break
                    time.sleep(1.0)
                if resp is None or resp.status_code != 200:
                    return None
                cand = (resp.json().get("candidates") or [{}])[0]
                raw_txt = "".join(
                    p.get("text", "") for p in (cand.get("content", {}).get("parts") or [])
                    if not p.get("thought")
                ).strip()
                return _extract_ai_json(raw_txt)

            ai = None
            used_src = ""
            if (prov == "openrouter" and or_key) or (or_key and not gem_key):
                ai = _call_openrouter_enrich()
                if isinstance(ai, dict):
                    used_src = "openrouter_vision"
                elif gem_key:
                    ai = _call_gemini_enrich()
                    if isinstance(ai, dict):
                        used_src = "gemini_vision"
            elif gem_key:
                ai = _call_gemini_enrich()
                if isinstance(ai, dict):
                    used_src = "gemini_vision"
                elif or_key:
                    ai = _call_openrouter_enrich()
                    if isinstance(ai, dict):
                        used_src = "openrouter_vision"

            if isinstance(ai, dict):
                if ai.get("title") and (has_img or not dossier["title"]):
                    dossier["title"] = str(ai["title"]).strip()
                if ai.get("subtitle"):
                    dossier["subtitle"] = str(ai["subtitle"]).strip()
                if ai.get("edition_series"):
                    dossier["edition_series"] = str(ai["edition_series"]).strip()
                if ai.get("authors") and (has_img or not dossier["authors"]):
                    ai_auth = [str(a).strip() for a in ai["authors"] if str(a).strip()]
                    if ai_auth:
                        dossier["authors"] = ai_auth
                if ai.get("translator"):
                    dossier["translator"] = str(ai["translator"]).strip()
                if ai.get("publisher") and (has_img or not dossier["publisher"]):
                    dossier["publisher"] = str(ai["publisher"]).strip()
                if ai.get("language"):
                    dossier["language"] = str(ai["language"]).strip()
                if ai.get("publish_year") and not dossier["publish_year"]:
                    try:
                        dossier["publish_year"] = int(ai["publish_year"])
                    except Exception:
                        _LOG.debug("Bỏ qua lỗi (%s:1857)", __name__, exc_info=True)
                if ai.get("page_count") and not dossier["page_count"]:
                    try:
                        dossier["page_count"] = int(ai["page_count"])
                    except Exception:
                        _LOG.debug("Bỏ qua lỗi (%s:1862)", __name__, exc_info=True)
                if ai.get("isbn") and not dossier["isbn"]:
                    dossier["isbn"] = str(ai["isbn"]).strip()
                if ai.get("original_price") and not dossier["original_price"]:
                    dossier["original_price"] = str(ai["original_price"]).strip()
                if ai.get("price_vnd") and not dossier["price_vnd"]:
                    try:
                        pv = int(float(ai["price_vnd"]))
                        if pv >= 1000:
                            dossier["price_vnd"] = pv
                            dossier["price_source"] = str(ai.get("price_source") or "catalog_ref")
                    except Exception:
                        _LOG.debug("Bỏ qua lỗi (%s:1874)", __name__, exc_info=True)
                if ai.get("subject"):
                    dossier["subject"] = str(ai["subject"]).strip()
                if ai.get("grade"):
                    dossier["grade"] = str(ai["grade"]).strip()
                if ai.get("category") and str(ai["category"]).strip() not in dossier["categories"]:
                    dossier["categories"].insert(0, str(ai["category"]).strip())
                if ai.get("summary"):
                    dossier["summary"] = str(ai["summary"]).strip()
                if isinstance(ai.get("key_topics"), list):
                    dossier["key_topics"] = [str(x).strip() for x in ai["key_topics"] if str(x).strip()][:6]
                if isinstance(ai.get("cover_highlights"), list):
                    dossier["cover_highlights"] = [str(x).strip() for x in ai["cover_highlights"] if str(x).strip()][:5]
                if ai.get("target_audience"):
                    dossier["target_audience"] = str(ai["target_audience"]).strip()
                if ai.get("cover_condition"):
                    dossier["cover_condition"] = str(ai["cover_condition"]).strip()
                dossier["is_book"] = bool(ai.get("is_book", True))
                if used_src and used_src not in dossier["sources"]:
                    dossier["sources"].append(used_src)
        except Exception as e:
            dbglog.log_debug_error("ERR_BOOK_ENRICH_GEMINI", "Không làm giàu được hồ sơ sách bằng Cloud AI", level="WARNING", err=e)

    # Bước 3: CHỈ bổ sung từ Danh mục chuẩn SGK THPT Việt Nam nếu thực sự là SGK Việt Nam
    if dossier.get("is_book", True) is not False and _is_vietnamese_text(dossier["title"] or q):
        cat_ref = match_vn_textbook_catalog(
            dossier["title"] or q,
            subject=dossier.get("subject", ""),
            grade=dossier.get("grade", ""),
        )
        if cat_ref:
            if not dossier["authors"] and cat_ref.get("authors"):
                dossier["authors"] = list(cat_ref["authors"])
            if not dossier["publisher"] and cat_ref.get("publisher"):
                dossier["publisher"] = cat_ref["publisher"]
            if not dossier["publish_year"] and cat_ref.get("publish_year"):
                dossier["publish_year"] = cat_ref["publish_year"]
            if not dossier["page_count"] and cat_ref.get("page_count"):
                dossier["page_count"] = cat_ref["page_count"]
            if not dossier["price_vnd"] and cat_ref.get("price_vnd"):
                dossier["price_vnd"] = cat_ref["price_vnd"]
                dossier["price_source"] = "catalog_ref"
            if not dossier["isbn"] and cat_ref.get("isbn"):
                dossier["isbn"] = cat_ref["isbn"]
            if not dossier["target_audience"] and cat_ref.get("target_audience"):
                dossier["target_audience"] = cat_ref["target_audience"]
            if not dossier["summary"] and cat_ref.get("summary"):
                dossier["summary"] = cat_ref["summary"]
            if not dossier["key_topics"] and cat_ref.get("key_topics"):
                dossier["key_topics"] = list(cat_ref["key_topics"])
            if not dossier["categories"]:
                dossier["categories"] = ["Sách giáo khoa THPT"]
            if not dossier["cover_condition"]:
                dossier["cover_condition"] = "Bìa rõ nét, đầy đủ tiêu đề"
            if "vn_sgk_catalog" not in dossier["sources"]:
                dossier["sources"].append("vn_sgk_catalog")

    return dossier


# ============================ PHÂN LOẠI MODE 3 (GIÁ TIỀN / NXB / THỂ LOẠI / NỘI DUNG) ============================
def extract_price_vnd(text: str):
    """Trích xuất giá tiền VNĐ từ chữ in trên bìa (vd: '86.000đ', '35.000 VNĐ', '120k')."""
    if not text:
        return None
    s = _norm(text)
    # Mẫu dạng 86.000 đ / 86,000 vnd / gia 86000
    m = re.search(r"(?:gia(?:\s*bia)?\s*[:=]?\s*)?(\d{1,3}(?:[.,]\d{3})+)\s*(?:d|đ|vnd|dong)?\b", s)
    if m:
        val = int(re.sub(r"[.,]", "", m.group(1)))
        if 1000 <= val <= 5000000:
            return val
    # Mẫu dạng 50k / 120k
    m2 = re.search(r"\b(\d{1,4})\s*k\b", s)
    if m2:
        val = int(m2.group(1)) * 1000
        if 1000 <= val <= 5000000:
            return val
    return None


def _parse_vnd_num(num_str: str, has_k: bool = False) -> int:
    clean = re.sub(r"[.,\s]", "", num_str)
    val = int(clean)
    if has_k or val < 1000:
        val *= 1000
    return val


def _match_price_rule(rule_desc: str, price_vnd: int) -> bool:
    """Kiểm tra giá tiền (VNĐ) có thỏa mãn điều kiện khoảng giá trong mô tả ngăn Mode 3 không."""
    if price_vnd is None or not rule_desc:
        return False
    s = _norm(rule_desc)

    # Khoảng "50.000 - 100.000" hoặc "tu 50k den 100k"
    m_range = re.search(
        r"(?:tu\s*)?(\d+(?:[.,]\d{3})*)\s*(k)?\s*(?:d|vnd|dong)?\s*(?:-|den|toi|~)\s*(\d+(?:[.,]\d{3})*)\s*(k)?",
        s,
    )
    if m_range:
        lo = _parse_vnd_num(m_range.group(1), bool(m_range.group(2)))
        hi = _parse_vnd_num(m_range.group(3), bool(m_range.group(4)))
        if lo <= hi:
            return lo <= price_vnd <= hi

    # Nhỏ hơn: "< 50.000", "duoi 50k", "<= 50000"
    m_lt = re.search(r"(<=|<|duoi|nho hon|it hon)\s*(\d+(?:[.,]\d{3})*)\s*(k)?", s)
    if m_lt:
        op, num, hk = m_lt.group(1), m_lt.group(2), bool(m_lt.group(3))
        thr = _parse_vnd_num(num, hk)
        return price_vnd <= thr if op == "<=" else price_vnd < thr

    # Lớn hơn / trở lên: "> 100.000", "tren 100k", ">= 100000", "tu 100k tro len"
    m_gt = re.search(r"(>=|>|tren|lon hon|cao hon)\s*(\d+(?:[.,]\d{3})*)\s*(k)?", s)
    if m_gt:
        op, num, hk = m_gt.group(1), m_gt.group(2), bool(m_gt.group(3))
        thr = _parse_vnd_num(num, hk)
        return price_vnd >= thr if op == ">=" else price_vnd > thr

    m_ge2 = re.search(r"(?:tu\s*)?(\d+(?:[.,]\d{3})*)\s*(k)?\s*(?:d|vnd|dong)?\s*tro\s*len\b", s)
    if m_ge2:
        thr = _parse_vnd_num(m_ge2.group(1), bool(m_ge2.group(2)))
        return price_vnd >= thr

    m_le2 = re.search(r"(\d+(?:[.,]\d{3})*)\s*(k)?\s*(?:d|vnd|dong)?\s*tro\s*xuong\b", s)
    if m_le2:
        thr = _parse_vnd_num(m_le2.group(1), bool(m_le2.group(2)))
        return price_vnd <= thr

    return False


def _kw_in_text(haystack_norm: str, haystack_comp: str, kw: str) -> bool:
    """Khớp từ khóa an toàn có ranh giới từ \\b cho từ ngắn <= 4 ký tự (tránh 'tre' khớp 'trên')."""
    if not kw:
        return False
    if " " not in kw and len(kw) <= 4:
        return bool(re.search(rf"\b{re.escape(kw)}\b", haystack_norm))
    return (kw in haystack_norm) or (_compact(kw) in haystack_comp)


def evaluate_mode3_with_metadata(ocr_text: str, metadata: dict, custom_rules: dict):
    """
    Đánh giá quy tắc Mode 3 kết hợp chữ OCR + metadata từ Google Books & PPDVN:
      - Ưu tiên 1: So sánh khoảng giá tiền (nếu quy tắc Mode 3 có điều kiện giá & đọc/tra được giá).
      - Ưu tiên 2: So khớp từ khóa NXB / Đối tác liên kết (PPDVN) / Thể loại / Ngôn ngữ (Google Books),
        có loại trừ mệnh đề phủ định và kiểm tra ranh giới từ an toàn.
    Trả về (bin_code, note) hoặc None nếu chưa khớp.
    """
    if not isinstance(custom_rules, dict):
        return None

    bins_spec = [
        ("1R", custom_rules.get("bin1_name", "Ngăn 1"), custom_rules.get("bin1_desc", "")),
        ("2R", custom_rules.get("bin2_name", "Ngăn 2"), custom_rules.get("bin2_desc", "")),
        ("PASS", custom_rules.get("bin3_name", "Ngăn 3"), custom_rules.get("bin3_desc", "")),
    ]

    # 1. Kiểm tra quy tắc theo giá tiền
    price_vnd = extract_price_vnd(ocr_text)
    if price_vnd is None and isinstance(metadata, dict) and metadata.get("price"):
        try:
            raw_p = float(metadata["price"])
            cur = str(metadata.get("currency") or "").upper()
            price_vnd = int(raw_p * 25000) if cur == "USD" else int(raw_p)
        except Exception:
            price_vnd = None

    if price_vnd is not None:
        for code, name, desc in bins_spec:
            if _match_price_rule(f"{name} {desc}", price_vnd):
                return code, f"Giá {price_vnd:,}đ → {name}"

    # 2. Hợp nhất toàn bộ văn bản siêu dữ liệu (Google Books + PPDVN) để so khớp NXB / Thể loại / Nội dung
    meta_parts = [ocr_text or ""]
    isbn_str = ""
    lang_str = ""
    if isinstance(metadata, dict) and metadata.get("found"):
        isbn_str = str(metadata.get("isbn") or "")
        lang_str = str(metadata.get("language") or "").lower()
        meta_parts.extend([
            metadata.get("title", ""),
            metadata.get("publisher", ""),
            metadata.get("partner", ""),
            " ".join(metadata.get("authors") or []),
            " ".join(metadata.get("categories") or []),
            metadata.get("description", ""),
            isbn_str,
        ])
    haystack_norm = _norm(" ".join(p for p in meta_parts if p))
    haystack_comp = _compact(haystack_norm)
    is_foreign = (lang_str.startswith("en")) or bool(re.search(r"\b978[- ]?[01]\d", isbn_str))
    is_vn = (lang_str.startswith("vi")) or bool(re.search(r"\b978[- ]?604\b", isbn_str)) or _is_vietnamese_text(ocr_text or "")

    stop_words = {"sach", "cac", "loai", "hoac", "cua", "nhom", "tat", "nhung", "ngan", "khac", "nxb"}
    best_code = None
    best_name = ""
    best_hits = 0

    for code, name, desc in bins_spec:
        rule_norm = _norm(f"{name}, {desc}")
        neg_kws = []
        m_neg = re.search(r"\b(?:khong phai|khong thuoc|ngoai tru|loai tru|tru)\b(.*)$", rule_norm)
        if m_neg:
            neg_tail = m_neg.group(1).strip()
            rule_norm = rule_norm[:m_neg.start()].strip()
            for np_part in re.split(r"[,;•\(\)\n/&+|–-]", neg_tail):
                nc = re.sub(r"^(?:sach|an pham|cac|loai|nhom)\s+(?:cua\s+)?", "", np_part.strip()).strip()
                if len(nc) >= 3 and nc not in stop_words:
                    neg_kws.append(nc)
                    if nc.startswith("nxb "):
                        neg_kws.append(nc[4:].strip())
        if any(_kw_in_text(haystack_norm, haystack_comp, nk) for nk in neg_kws if nk):
            continue

        raw_parts = re.split(r"[,;•\(\)\n/&+|–-]", rule_norm)
        hits = 0
        for p in raw_parts:
            c = _norm(p)
            c = re.sub(r"^(?:sach|an pham|cac|loai|nhom)\s+(?:cua\s+)?", "", c).strip()
            if len(c) < 3 or c in stop_words:
                continue
            candidates = [c]
            if c.startswith("nxb "):
                candidates.append(c[4:].strip())
            for kw in candidates:
                if len(kw) < 3 or kw in stop_words:
                    continue
                if _kw_in_text(haystack_norm, haystack_comp, kw):
                    hits += (2 if " " in kw or len(kw) >= 6 else 1)
                    break
        if is_foreign and any(tok in rule_norm for tok in ("ngoai van", "tieng anh", "nuoc ngoai", "english")):
            hits += 2
        if is_vn and any(tok in rule_norm for tok in ("tieng viet", "trong nuoc")):
            hits += 2
        if hits > best_hits:
            best_hits = hits
            best_code = code
            best_name = name

    if best_code and best_hits > 0:
        tag = "PPDVN" if (isinstance(metadata, dict) and metadata.get("ppdvn_verified")) else "Google Books"
        return best_code, f"{tag} → {best_name}"
    return None


def search_web_snippets_serper(
    query: str,
    api_key: str,
    num: int = 4,
    timeout: float = 3.0,
) -> list[dict]:
    """Tra cứu Google Search snippets qua Serper.dev API (thay thế plugin web OpenRouter)."""
    q = str(query or "").strip()
    key = str(api_key or "").strip()
    if not q or not key:
        return []
    try:
        r = requests.post(
            "https://google.serper.dev/search",
            headers={"X-API-KEY": key, "Content-Type": "application/json"},
            json={"q": q, "gl": "vn", "hl": "vi", "num": max(1, min(8, int(num or 4)))},
            timeout=float(timeout or 3.0),
        )
        if r.status_code != 200:
            return []
        data = r.json() or {}
        out: list[dict] = []
        ab = data.get("answerBox")
        if isinstance(ab, dict):
            ans = str(ab.get("answer") or ab.get("snippet") or "").strip()
            if ans:
                out.append({
                    "source": "Serper-Answer",
                    "title": str(ab.get("title") or q).strip(),
                    "snippet": ans,
                    "link": str(ab.get("link") or "").strip(),
                })
        kg = data.get("knowledgeGraph")
        if isinstance(kg, dict):
            desc = str(kg.get("description") or "").strip()
            attrs = kg.get("attributes") if isinstance(kg.get("attributes"), dict) else {}
            attr_s = "; ".join(f"{k}: {v}" for k, v in list(attrs.items())[:5] if v)
            comb = " | ".join(x for x in (desc, attr_s) if x)
            if comb:
                out.append({
                    "source": "Serper-KG",
                    "title": str(kg.get("title") or q).strip(),
                    "snippet": comb,
                    "link": "",
                })
        for it in (data.get("organic") or [])[: max(1, int(num or 4))]:
            if not isinstance(it, dict):
                continue
            t = str(it.get("title") or "").strip()
            sn = str(it.get("snippet") or "").strip()
            if t or sn:
                out.append({
                    "source": "Serper",
                    "title": t,
                    "snippet": sn,
                    "link": str(it.get("link") or "").strip(),
                })
        return out
    except Exception:
        return []


_VN_SEARCH_SESSION = requests.Session()
_VN_SEARCH_SESSION.mount("https://", HTTPAdapter(pool_connections=16, pool_maxsize=16))
_VN_SEARCH_SESSION.headers.update({"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"})
_VN_SEARCH_POOL = ThreadPoolExecutor(max_workers=12)


def _score_vn_snippet(
    sn: dict,
    q_title_norm: str,
    q_tokens: set[str],
    q_grade: str,
    pub_norm: str,
    auth_norm: str,
) -> float:
    t = _norm(sn.get("title") or "")
    body = _norm(sn.get("snippet") or "")
    comb = f"{t} {body}".strip()
    if not comb:
        return -10.0

    score = 0.0
    if q_title_norm and q_title_norm in t:
        score += 3.0
    t_tokens = set(re.findall(r"[a-z0-9]+", comb))
    score += 2.0 * len(q_tokens & t_tokens)
    if pub_norm and pub_norm in comb:
        score += 1.5
    if auth_norm and auth_norm in comb:
        score += 1.5
    if any(k in body for k in ("tac gia:", "nxb:", "gia:", "isbn:")):
        score += 1.0

    for noise in ("giai bai tap", "sach bai tap", "de kiem tra", "on thi", "van mau"):
        if noise in t and noise not in q_title_norm:
            score -= 2.5

    if q_grade:
        t_no_tap = re.sub(r"\btap\s+[123]\b", " ", t)
        grades_found = re.findall(r"\b(1[0-2]|[1-9])\b", t_no_tap)
        if grades_found and q_grade not in grades_found:
            score -= 2.0
    return score


def vietnam_book_search(
    title: str,
    publisher: str = "",
    author: str = "",
    curriculum: str = "",
    timeout: float = 1.25,
    max_results: int = 5,
    use_cache: bool = True,
) -> list[dict]:
    """
    Vietnam Book Search API nội bộ (0đ):
    Truy vấn song song Tiki Books + Google Books + OpenLibrary + Cục Xuất Bản (PPDVN),
    chấm điểm liên quan, loại trùng và thoát sớm theo ngân sách thời gian.
    """
    from concurrent.futures import FIRST_COMPLETED, wait

    t_clean = str(title or "").strip()
    if not t_clean:
        return []

    q_parts = [t_clean]
    if author:
        q_parts.append(str(author).strip())
    if publisher:
        q_parts.append(str(publisher).strip())
    if str(curriculum or "").strip().lower() == "ct2006":
        q_parts.append("NXB Giáo dục cũ")
    full_q = " ".join(q_parts).strip()

    cache_obj = None
    cache_key = ""
    if use_cache:
        try:
            cache_obj = get_default_cache()
            cache_key = f"vn_book_search::{_norm(full_q)}::{int(max_results or 5)}"
            cached = cache_obj.get(cache_key)
            if isinstance(cached, list) and cached:
                return cached
        except Exception:
            cache_obj = None

    budget = max(0.75, float(timeout or 1.25))
    req_to = min(0.95, budget)
    t0 = time.time()

    def _from_tiki() -> list[dict]:
        res: list[dict] = []
        try:
            r = _VN_SEARCH_SESSION.get(
                "https://tiki.vn/api/v2/products",
                params={"limit": 4, "q": full_q, "category": "8322"},
                timeout=req_to,
            )
            if r.status_code == 200:
                for it in (r.json().get("data") or [])[:4]:
                    name = str(it.get("name") or "").strip()
                    price = int(it.get("price") or it.get("original_price") or 0)
                    au = str(it.get("author_name") or "").strip()
                    short_d = re.sub(r"<[^>]+>", " ", str(it.get("short_description") or "")).strip()
                    parts = [
                        p
                        for p in (
                            f"Tác giả: {au}" if au else "",
                            f"Giá: {price}đ" if price > 0 else "",
                            short_d[:180],
                        )
                        if p
                    ]
                    if name:
                        res.append(
                            {
                                "source": "Tiki",
                                "product_id": it.get("id"),
                                "title": name,
                                "snippet": " | ".join(parts),
                                "link": f"https://tiki.vn/{it.get('url_path', '')}",
                            }
                        )
        except Exception:
            pass
        return res

    def _from_gbooks() -> list[dict]:
        res: list[dict] = []
        try:
            r = _VN_SEARCH_SESSION.get(
                "https://www.googleapis.com/books/v1/volumes",
                params={"q": full_q, "maxResults": 3},
                timeout=req_to,
            )
            if r.status_code == 200:
                for it in (r.json().get("items") or [])[:3]:
                    vi = it.get("volumeInfo") or {}
                    bt = str(vi.get("title") or "").strip()
                    aus = ", ".join(vi.get("authors") or [])
                    pub = str(vi.get("publisher") or "").strip()
                    pd = str(vi.get("publishedDate") or "").strip()
                    pg = str(vi.get("pageCount") or "").strip()
                    isbns = [
                        str(x.get("identifier") or "")
                        for x in (vi.get("industryIdentifiers") or [])
                        if x.get("identifier")
                    ]
                    dims = vi.get("dimensions") if isinstance(vi.get("dimensions"), dict) else {}
                    dim_s = " x ".join(str(dims.get(k) or "").strip() for k in ("width", "height") if dims.get(k))
                    si = it.get("saleInfo") or {}
                    lp = si.get("listPrice") or si.get("retailPrice") or {}
                    gb_price_s = ""
                    if isinstance(lp, dict) and lp.get("amount"):
                        try:
                            amt = float(lp["amount"])
                            cur = str(lp.get("currencyCode") or "").upper()
                            if cur == "VND" and amt >= 1000:
                                gb_price_s = f"Giá bìa: {int(round(amt))}đ"
                            elif cur == "USD" and amt > 0:
                                gb_price_s = f"Giá tham khảo: {int(round(amt * 25000))}đ"
                            elif cur == "EUR" and amt > 0:
                                gb_price_s = f"Giá tham khảo: {int(round(amt * 27000))}đ"
                            elif cur == "GBP" and amt > 0:
                                gb_price_s = f"Giá tham khảo: {int(round(amt * 32000))}đ"
                        except Exception:
                            pass
                    meta = " | ".join(
                        p
                        for p in (
                            f"Tác giả: {aus}" if aus else "",
                            f"NXB: {pub}" if pub else "",
                            f"Năm XB: {pd}" if pd else "",
                            f"Số trang: {pg}" if pg else "",
                            f"Khổ cỡ: {dim_s}" if dim_s else "",
                            f"ISBN: {isbns[0]}" if isbns else "",
                            gb_price_s,
                        )
                        if p
                    )
                    if bt:
                        res.append({"source": "GoogleBooks", "title": bt, "snippet": meta, "link": ""})
        except Exception:
            pass
        return res

    def _from_openlibrary() -> list[dict]:
        res: list[dict] = []
        try:
            r = _VN_SEARCH_SESSION.get(
                "https://openlibrary.org/search.json",
                params={
                    "q": t_clean,
                    "limit": 2,
                    "fields": "title,author_name,publisher,first_publish_year,isbn,number_of_pages_median,physical_dimensions",
                },
                timeout=req_to,
            )
            if r.status_code == 200:
                for doc in (r.json().get("docs") or [])[:2]:
                    bt = str(doc.get("title") or "").strip()
                    aus = ", ".join((doc.get("author_name") or [])[:2])
                    pubs = ", ".join((doc.get("publisher") or [])[:1])
                    yr = str(doc.get("first_publish_year") or "").strip()
                    pg = str(doc.get("number_of_pages_median") or "").strip()
                    pdim = str(doc.get("physical_dimensions") or "").strip()
                    isbns = [str(x) for x in (doc.get("isbn") or [])[:1] if x]
                    meta = " | ".join(
                        p
                        for p in (
                            f"Tác giả: {aus}" if aus else "",
                            f"NXB: {pubs}" if pubs else "",
                            f"Năm XB: {yr}" if yr else "",
                            f"Số trang: {pg}" if pg else "",
                            f"Khổ cỡ: {pdim}" if pdim else "",
                            f"ISBN: {isbns[0]}" if isbns else "",
                        )
                        if p
                    )
                    if bt:
                        res.append({"source": "OpenLibrary", "title": bt, "snippet": meta, "link": ""})
        except Exception:
            pass
        return res

    def _from_ppdvn() -> list[dict]:
        res: list[dict] = []
        try:
            pm = lookup_ppdvn(t_clean, timeout=min(1.5, budget))
            if isinstance(pm, dict) and pm.get("found"):
                bt = str(pm.get("title") or t_clean).strip()
                au = str(pm.get("author") or "").strip()
                pub = str(pm.get("publisher") or "").strip()
                yr = str(pm.get("publish_year") or "").strip()
                pg = str(pm.get("page_count") or "").strip()
                isbn_p = str(pm.get("isbn") or "").strip()
                meta = " | ".join(
                    p
                    for p in (
                        f"Tác giả: {au}" if au else "",
                        f"NXB: {pub}" if pub else "",
                        f"Năm XB: {yr}" if yr else "",
                        f"Số trang: {pg}" if pg else "",
                        f"ISBN: {isbn_p}" if isbn_p else "",
                    )
                    if p
                )
                res.append({"source": "PPDVN", "title": bt, "snippet": meta, "link": ""})
        except Exception:
            pass
        return res

    t_low = t_clean.lower()
    is_clearly_vn = any(ord(ch) > 127 for ch in t_clean) or any(
        kw in t_low for kw in ("lop ", "toan ", "ngu van", "vat li", "hoa hoc", "sinh hoc", "lich su", "dia li", "nxb")
    )
    raw_results: list[dict] = []
    pending = {
        _VN_SEARCH_POOL.submit(_from_tiki),
        _VN_SEARCH_POOL.submit(_from_gbooks),
        _VN_SEARCH_POOL.submit(_from_ppdvn),
    }
    if not is_clearly_vn:
        pending.add(_VN_SEARCH_POOL.submit(_from_openlibrary))
    try:
        while pending:
            elapsed = time.time() - t0
            rem = budget - elapsed
            if rem <= 0.02 or (elapsed >= 0.25 and len(raw_results) >= 2):
                break
            done, pending = wait(pending, timeout=rem, return_when=FIRST_COMPLETED)
            if not done:
                break
            for fut in done:
                try:
                    raw_results.extend(fut.result() or [])
                except Exception:
                    pass
    finally:
        for fut in pending:
            fut.cancel()

    q_title_norm = _norm(t_clean)
    q_no_tap = re.sub(r"\btap\s+[123]\b", " ", q_title_norm)
    q_tokens = {tok for tok in re.findall(r"[a-z0-9]+", q_no_tap) if len(tok) >= 2}
    g_m = re.findall(r"\b(1[0-2]|[1-9])\b", q_no_tap)
    q_grade = g_m[0] if g_m else ""
    pub_norm = _norm(publisher)
    auth_norm = _norm(author)

    scored: list[tuple[float, dict]] = []
    seen_titles: set[str] = set()
    for sn in raw_results:
        nt = _norm(sn.get("title") or "")
        if not nt:
            continue
        dedup_k = f"{sn.get('source')}::{nt[:60]}"
        if dedup_k in seen_titles:
            continue
        seen_titles.add(dedup_k)
        sc = _score_vn_snippet(sn, q_title_norm, q_tokens, q_grade, pub_norm, auth_norm)
        sn_copy = dict(sn)
        sn_copy["score"] = round(sc, 2)
        scored.append((sc, sn_copy))

    scored.sort(key=lambda x: x[0], reverse=True)
    top_n = [x[1] for x in scored[: max(1, int(max_results or 5))]]

    # Làm giàu chi tiết sản phẩm Tiki hàng đầu (tác giả, NXB, năm XB, số trang, khổ cỡ, ISBN, giá)
    if top_n and top_n[0].get("source") == "Tiki" and top_n[0].get("product_id"):
        try:
            td = _fetch_tiki_product_detail(
                top_n[0]["product_id"],
                timeout=0.85,
                get_fn=_VN_SEARCH_SESSION.get,
            )
            if isinstance(td, dict) and td:
                top_n[0]["detail"] = td
                extra_parts = [
                    p
                    for p in (
                        f"Tác giả: {td['author']}" if td.get("author") else "",
                        f"Đồng tác giả: {td['co_authors']}" if td.get("co_authors") else "",
                        f"Dịch giả: {td['translator']}" if td.get("translator") else "",
                        f"NXB: {td['publisher']}" if td.get("publisher") else "",
                        f"Năm XB: {td['publish_year']}" if td.get("publish_year") else "",
                        f"Số trang: {td['page_count']}" if td.get("page_count") else "",
                        f"Khổ cỡ: {td['size_cm']} cm" if td.get("size_cm") else "",
                        f"ISBN: {td['isbn']}" if td.get("isbn") else "",
                        f"Giá bìa: {td['price_vnd']}đ" if int(td.get("price_vnd") or 0) > 0 else "",
                    )
                    if p
                ]
                if extra_parts:
                    top_n[0]["snippet"] = " | ".join(extra_parts)
        except Exception:
            pass

    # Fallback DuckDuckGo HTML khi thiếu kết quả hoặc thiếu ISBN / giá bìa
    comb_sn = _norm(" ".join(f"{x.get('title', '')} {x.get('snippet', '')}" for x in top_n))
    has_isbn_sn = bool(re.search(r"\b(?:isbn|978\d{10}|979\d{10})\b", comb_sn))
    has_price_sn = bool(re.search(r"\b(?:gia bia|gia tham khao|gia:|\d{4,6}\s*d\b)", comb_sn))
    if len(top_n) < 2 or not has_isbn_sn or not has_price_sn:
        try:
            import html as _html
            ddg_q = (
                f"{t_clean} {publisher} ISBN 978 giá bìa".strip()
                if is_clearly_vn
                else f"{t_clean} {author} ISBN dimensions price".strip()
            )
            r_ddg = _VN_SEARCH_SESSION.get(
                "https://html.duckduckgo.com/html/",
                params={"q": ddg_q},
                timeout=0.95,
            )
            if r_ddg.status_code == 200 and r_ddg.text:
                titles = re.findall(r'<a[^>]*class="result__a"[^>]*>(.*?)</a>', r_ddg.text, flags=re.S | re.I)
                snips = re.findall(r'<a[^>]*class="result__snippet"[^>]*>(.*?)</a>', r_ddg.text, flags=re.S | re.I)
                for idx in range(min(3, len(titles))):
                    t_txt = re.sub(r"\s+", " ", _html.unescape(re.sub(r"<[^>]+>", " ", titles[idx]))).strip()
                    s_txt = re.sub(r"\s+", " ", _html.unescape(re.sub(r"<[^>]+>", " ", snips[idx]))).strip() if idx < len(snips) else ""
                    if t_txt or s_txt:
                        top_n.append({"source": "DuckDuckGo", "title": t_txt, "snippet": s_txt, "link": "", "score": 0.5})
        except Exception:
            pass

    if use_cache and cache_obj is not None and cache_key and top_n:
        try:
            cache_obj.put(cache_key, top_n, ttl=30.0 * 86400.0)
        except Exception:
            pass
    return top_n


def search_web_snippets_free(
    title: str,
    publisher: str = "",
    author: str = "",
    curriculum: str = "",
    timeout: float = 1.6,
) -> list[dict]:
    """Alias tương thích ngược gọi Vietnam Book Search API nội bộ."""
    return vietnam_book_search(
        title=title,
        publisher=publisher,
        author=author,
        curriculum=curriculum,
        timeout=timeout,
        use_cache=False,
    )


def format_web_snippets_for_prompt(snippets: list[dict], max_chars: int = 1800) -> str:
    """Định dạng danh sách snippet tìm kiếm thành văn bản gọn đưa vào prompt LLM."""
    if not snippets:
        return ""
    lines: list[str] = []
    total = 0
    for idx, sn in enumerate(snippets, 1):
        if not isinstance(sn, dict):
            continue
        src = str(sn.get("source") or "Web").strip()
        title = str(sn.get("title") or "").strip()
        body = str(sn.get("snippet") or "").strip()
        line = f"[{idx}] ({src}) {title}" + (f" — {body}" if body else "")
        line = re.sub(r"\s+", " ", line).strip()
        if not line:
            continue
        if total + len(line) + 1 > max_chars:
            rem = max_chars - total - 4
            if rem > 40:
                lines.append(line[:rem] + "...")
            break
        lines.append(line)
        total += len(line) + 1
    return "\n".join(lines)

