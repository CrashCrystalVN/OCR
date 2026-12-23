# -*- coding: utf-8 -*-
"""
book_lookup.py - Tra cứu & kiểm chứng dữ liệu sách:
  1. Nguồn chính: Google Books API (thể loại, nội dung tóm tắt, tác giả, NXB, giá tham khảo).
  2. Nguồn kiểm chứng sách Việt Nam: PPDVN (Cục Xuất bản, In và Phát hành — ppdvn.gov.vn)
     để xác thực ISBN, tên NXB chính thống từ mã ĐKXB, đơn vị liên kết xuất bản.
  3. Bộ nhớ đệm cục bộ (`book_metadata_cache.json`) giúp lần tra thứ 2 đạt < 2ms (offline).
  4. Hỗ trợ chấm quy tắc Mode 3 theo Thể loại, Tên NXB/NSX, Nội dung và Khoảng giá tiền.
"""

import atexit
from concurrent.futures import ThreadPoolExecutor
import copy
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

from booksort.core import debug_logger as dbglog
from booksort.core.io_utils import atomic_write_json
import logging

_LOG = logging.getLogger(__name__)

_HTTP_SESSION = requests.Session()
_HTTP_ADAPTER = HTTPAdapter(pool_connections=8, pool_maxsize=16)
_HTTP_SESSION.mount("https://", _HTTP_ADAPTER)
_HTTP_SESSION.mount("http://", _HTTP_ADAPTER)

from booksort.core.paths import project_root as _project_root
BASE_DIR = os.environ.get("BOOKSORT_DATA_DIR") or _project_root()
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


def _normalize_vn_author(name: str, hint_author: str = "") -> str:
    s = " ".join(str(name or "").split()).strip()
    if not s:
        return ""
    try:
        from booksort.library.standards import normalize_vn_author_name
    except ImportError:
        return s
    return normalize_vn_author_name(s, hint_author=hint_author)


def _normalize_co_authors_str(co_str: str, primary_author: str = "") -> str:
    raw = " ".join(str(co_str or "").split()).strip()
    if not raw:
        return ""
    if ";" in raw or "\n" in raw:
        parts = [p.strip() for p in re.split(r"[;\n]+", raw) if p.strip()]
    elif "," in raw:
        left = raw.split(",", 1)[0].strip()
        if raw.count(",") == 1 and len(left.split()) == 1:
            parts = [raw]
        else:
            parts = [p.strip() for p in raw.split(",") if p.strip()]
    else:
        parts = [raw]
    prim_norm = _norm(primary_author)
    normed: list[str] = []
    for p in parts:
        np = _normalize_vn_author(p)
        if not np:
            continue
        if prim_norm and _norm(np) == prim_norm:
            continue
        if np not in normed:
            normed.append(np)
    return ", ".join(normed)


def _is_vietnamese_text(text: str) -> bool:
    if not text:
        return False
    if any(ord(ch) > 127 for ch in text):
        return True
    low = _norm(text)
    vn_markers = (
        "toan", "ngu van", "hoa hoc", "vat li", "vat ly", "sinh hoc", "lich su",
        "dia li", "dia ly", "tin hoc", "cong nghe", "tieng viet", "tieng anh",
        "gdcd", "giao duc", "sach", "tap", "lop", "nxb", "truyen",
        "dac nhan tam", "ket noi", "canh dieu", "chan troi",
    )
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


def _cache_key_for(query: str) -> str:
    """Giữ lại dấu phân tách cấu trúc (::) và dấu trừ (-) để tránh đụng khóa giữa các provider/tham số."""
    q = str(query or "")
    if "::" in q:
        parts = q.split("::")
        cleaned_parts = []
        for p in parts:
            np_txt = _strip_accents(str(p or "").lower().replace("đ", "d"))
            cleaned_parts.append(re.sub(r"[^a-z0-9\-]", "", np_txt))
        return "::".join(cleaned_parts)
    return _compact(q)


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
        self._io_lock = threading.Lock()
        self._dirty = False
        self._save_timer = None
        self._write_failures = 0
        self._max_auto_retries = 3
        parent_dir = os.path.dirname(os.path.abspath(str(self.path)))
        self._parent_existed_at_init = bool(parent_dir and os.path.isdir(parent_dir))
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
            except (OSError, json.JSONDecodeError, ValueError, TypeError):
                self.data = {}

    def _write_disk_io(self, from_timer: bool = False) -> bool:
        """Ghi cache bẩn ra đĩa tuần tự theo `_io_lock` nhưng KHÔNG giữ `_lock` trong lúc I/O."""
        with self._io_lock:
            with self._lock:
                self._save_timer = None
                if not self._dirty:
                    return True
                parent_dir = os.path.dirname(os.path.abspath(str(self.path)))
                # Chỉ bỏ qua tạo thư mục cha khi timer chạy sau lúc thư mục tồn tại ban đầu đã bị xóa (vd dọn temp test).
                allow_create = (not from_timer) or (not self._parent_existed_at_init) or os.path.isdir(parent_dir)
                snapshot = copy.deepcopy(self.data)
                self._dirty = False

            ok = False
            err = None
            try:
                ok = bool(atomic_write_json(
                    self.path,
                    snapshot,
                    separators=(",", ":"),
                    ensure_ascii=False,
                    create_parent=allow_create,
                ))
            except (OSError, ValueError, TypeError) as e:
                err = e
                ok = False

            with self._lock:
                if ok:
                    if not self._dirty:
                        self._write_failures = 0
                    return True

                # Giữ nguyên _dirty = True để retry hoặc flush() lúc đóng app ghi lại, tránh mất cache.
                self._dirty = True
                self._write_failures += 1
                _LOG.warning(
                    "Không ghi được tệp cache sách %s (lần %d)%s",
                    self.path,
                    self._write_failures,
                    f": {err}" if err else "",
                )
                if err is not None:
                    dbglog.log_debug_error("ERR_BOOK_CACHE_WRITE", "Không ghi được tệp cache sách", level="WARNING", err=err)
                else:
                    dbglog.log_debug_error("ERR_BOOK_CACHE_WRITE", "Không ghi được tệp cache sách", level="WARNING")
                if from_timer and allow_create and self._write_failures <= self._max_auto_retries:
                    delay = min(10.0, 0.5 * (2 ** (self._write_failures - 1)))
                    self._schedule_retry_locked(delay)
                return False

    def _write_disk_locked(self, from_timer: bool = False) -> bool:
        """Alias tương thích ngược (an toàn khi gọi trực tiếp khi đã hoặc chưa giữ `_lock`)."""
        locked = self._lock.locked()
        if locked:
            self._lock.release()
        try:
            return self._write_disk_io(from_timer=from_timer)
        finally:
            if locked:
                self._lock.acquire()

    def _save(self):
        self._write_disk_io(from_timer=False)

    def _schedule_retry_locked(self, delay: float = 0.25):
        if self._save_timer is not None:
            return

        def _bg():
            self._write_disk_io(from_timer=True)

        tm = threading.Timer(max(0.05, float(delay)), _bg)
        tm.daemon = True
        self._save_timer = tm
        tm.start()

    def _schedule_save(self):
        self._dirty = True
        self._write_failures = 0
        self._schedule_retry_locked(0.25)

    def flush(self):
        """Ghi ngay cache bẩn ra đĩa (dùng khi tắt app hoặc kiểm thử)."""
        while True:
            with self._lock:
                if self._save_timer is not None:
                    try:
                        self._save_timer.cancel()
                    except (AttributeError, RuntimeError):
                        _LOG.debug("Bỏ qua lỗi (%s:218)", __name__, exc_info=True)
                    self._save_timer = None
                if not self._dirty:
                    return
            if not self._write_disk_io(from_timer=False):
                return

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
        key = _cache_key_for(query)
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
            out = copy.deepcopy(entry)
            out.pop("_cached_at", None)
            out.pop("_ttl", None)
            if set(out.keys()) == {"__bs_list_payload__"}:
                payload = out.get("__bs_list_payload__")
                return list(payload) if isinstance(payload, list) else []
            return out

    def put(self, query: str, record, ttl: float = None):
        """Lưu cache cho dict (metadata) hoặc list (kết quả tìm kiếm nhiều snippet)."""
        key = _cache_key_for(query)
        if not key:
            return
        now = time.time()
        if isinstance(record, list):
            stored = {"__bs_list_payload__": copy.deepcopy(record)}
            is_found = bool(record)
        elif isinstance(record, dict):
            stored = copy.deepcopy(record)
            is_found = bool(record.get("found"))
        else:
            return
        use_ttl = float(ttl) if ttl is not None else (
            self.positive_ttl_sec if is_found else self.negative_ttl_sec
        )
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
    key = (api_key or os.environ.get("GOOGLE_BOOKS_API_KEY") or "").strip()
    if key:
        params["key"] = key

    if not _provider_circuit_allows("google_books", get_fn):
        return {
            "ok": False, "found": False, "status": 429, "latency_ms": 0,
            "error": "circuit_open: Google Books tạm tắt sau lỗi 429/5xx", "circuit_open": True,
        }
    req_get = get_fn or _HTTP_SESSION.get
    t0 = time.time()
    try:
        resp = req_get(GOOGLE_BOOKS_URL, params=params, timeout=timeout)
        elapsed_ms = int((time.time() - t0) * 1000)
        status = int(getattr(resp, "status_code", 500) or 500)
        if status >= 400:
            _provider_circuit_note("google_books", False, status, _retry_after_seconds(resp), get_fn)
            err = dbglog.log_debug_error(
                f"ERR_GBOOKS_HTTP_{status}",
                f"Google Books API trả về HTTP {status}",
                level="WARNING",
                query=q[:50],
                has_key=bool(key),
                hint="Cần Google Books API Key (Google Cloud) nếu gặp 429/401" if status in (401, 403, 429) else "",
            )
            return {"ok": False, "found": False, "status": status, "latency_ms": elapsed_ms, "error": err}

        _provider_circuit_note("google_books", True, status, 0.0, get_fn)
        data = resp.json() if hasattr(resp, "json") else {}
        items = data.get("items") or []
        if not items:
            return {"ok": True, "found": False, "status": 200, "latency_ms": elapsed_ms, "error": ""}

        # Chọn kết quả có tiêu đề gần khớp nhất với query
        q_norm = _norm(q)
        is_isbn_gb = bool(re.sub(r"[\s\-Xx]", "", q).isdigit())
        generic_gb = _is_generic_short_title_query(q)
        _gb_ref_prefixes = (
            "hoc tot", "giai bai tap", "huong dan giai", "de kiem tra", "on tap",
            "boi duong", "phuong phap giai", "luyen thi", "vo bai tap", "vo thuc hanh",
            "de hoc tot", "tai lieu huong dan", "bai tap on luyen", "tai lieu ",
            "trong tam", "vietjack", "tong hop", "chinh phuc", "so tay",
            "cam nang", "trac nghiem", "tom tat", "but pha", "bai giang", "giai chi tiet",
            "danh gia", "bam sat sgk", "bam sat",
        )
        best_item = None
        best_sim = -1.0
        for it in items:
            vi = it.get("volumeInfo") or {}
            raw_title_c = str(vi.get("title") or "").strip()
            title_c = _norm(raw_title_c)
            if not is_isbn_gb:
                if generic_gb and not (title_c == q_norm or title_c.startswith(q_norm + " ")):
                    continue
                if any(rp in title_c and rp not in q_norm for rp in _gb_ref_prefixes):
                    continue
                if _has_book_match_conflict(q_norm, title_c):
                    continue
            sim = difflib.SequenceMatcher(None, q_norm, title_c).ratio()
            if q_norm in title_c or title_c in q_norm:
                sim += 0.3
            if sim > best_sim:
                best_sim = sim
                best_item = it

        if best_item is None:
            return {"ok": True, "found": False, "status": 200, "latency_ms": elapsed_ms, "error": ""}
        vi = best_item.get("volumeInfo") or {}
        best_title = str(vi.get("title") or "").strip()
        if not is_isbn_gb:
            q_toks_gb = [t for t in q_norm.split() if len(t) >= 2 or t.isdigit()]
            t_toks_gb = set(_norm(best_title).split())
            tok_cov_gb = (sum(1 for t in q_toks_gb if t in t_toks_gb) / len(q_toks_gb)) if q_toks_gb else 0.0
            if best_sim < 0.45 or tok_cov_gb < 0.60:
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
            "authors": [
                na
                for na in (_normalize_vn_author(str(a or "")) for a in (vi.get("authors") or []))
                if na
            ],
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
        _provider_circuit_note("google_books", False, 0, 0.0, get_fn)
        err = dbglog.log_debug_error("ERR_GBOOKS_TIMEOUT", f"Google Books API quá thời gian ({timeout}s)", level="WARNING", query=q[:50])
        return {"ok": False, "found": False, "status": 408, "latency_ms": int((time.time() - t0) * 1000), "error": err}
    except (requests.RequestException, OSError, RuntimeError, ValueError, TypeError, KeyError) as e:
        _provider_circuit_note("google_books", False, 0, 0.0, get_fn)
        err = dbglog.log_debug_error("ERR_GBOOKS_NET", "Lỗi tra cứu Google Books API", level="WARNING", query=q[:50], err=e)
        return {"ok": False, "found": False, "status": 0, "latency_ms": int((time.time() - t0) * 1000), "error": err}


_PPDVN_PUBLISHER_IDS: tuple[tuple[str, str], ...] = (
    ("giao duc viet nam", "26"),
    ("giao duc", "26"),
    ("kim dong", "8"),
    ("hoi nha van", "16"),
    ("van hoc", "5"),
    ("tre", "37"),
    ("dai hoc su pham thanh pho ho chi minh", "62"),
    ("dai hoc su pham", "47"),
    ("dai hoc quoc gia ha noi", "27"),
    ("dai hoc quoc gia thanh pho ho chi minh", "45"),
    ("dai hoc hue", "54"),
    ("dai hoc kinh te quoc dan", "52"),
    ("dai hoc can tho", "61"),
    ("dai hoc vinh", "68"),
    ("dai hoc thai nguyen", "57"),
    ("chinh tri quoc gia", "1"),
    ("the gioi", "4"),
    ("dan tri", "59"),
    ("tri thuc", "51"),
    ("tong hop thanh pho ho chi minh", "35"),
    ("phu nu", "12"),
    ("thanh nien", "11"),
    ("lao dong - xa hoi", "42"),
    ("lao dong", "14"),
    ("khoa hoc va ky thuat", "17"),
    ("khoa hoc tu nhien", "55"),
    ("thong tin va truyen thong", "41"),
    ("bach khoa ha noi", "53"),
    ("hong duc", "56"),
    ("ha noi", "28"),
    ("da nang", "33"),
    ("dong nai", "34"),
    ("nghe an", "31"),
    ("thanh hoa", "30"),
    ("hai phong", "29"),
    ("thuan hoa", "32"),
    ("y hoc", "19"),
    ("nong nghiep", "18"),
    ("tai chinh", "24"),
    ("xay dung", "21"),
    ("giao thong van tai", "23"),
    ("cong thuong", "60"),
    ("quan doi nhan dan", "2"),
    ("cong an nhan dan", "13"),
    ("my thuat", "10"),
    ("am nhac", "9"),
    ("san khau", "15"),
    ("ton giao", "43"),
    ("tu phap", "48"),
)


def _resolve_ppdvn_publisher_id(publisher: str) -> str:
    pn = _norm(publisher)
    if not pn:
        return "-1"
    for kw, pid in _PPDVN_PUBLISHER_IDS:
        if kw in pn:
            return pid
    return "-1"


def lookup_ppdvn(
    query: str,
    timeout: float = 8.0,
    get_fn=None,
    publisher: str = "",
    author: str = "",
    use_cache: bool = True,
    max_records: int = 3,
) -> dict:
    """
    Kiểm chứng sách Việt Nam trên cổng Cục Xuất bản, In và Phát hành (ppdvn.gov.vn).
    Hỗ trợ lọc theo mã NXB (`id_nxb`), chấm điểm theo nhan đề/tác giả/tập, trích năm XB từ ĐKXB và cache 30 ngày.
    """
    q = (query or "").strip()
    if not q:
        return {"ok": False, "found": False, "error": "Truy vấn rỗng"}

    id_nxb = _resolve_ppdvn_publisher_id(publisher)
    cache_obj = None
    cache_key = ""
    if get_fn is None and use_cache:
        try:
            cache_obj = get_default_cache()
            cache_key = f"ppdvn_v2::{_norm(q)}::{id_nxb}::{_norm(author)}"
            cached = cache_obj.get(cache_key)
            if isinstance(cached, dict) and cached.get("ok"):
                return dict(cached, from_cache=True)
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            cache_obj = None

    if not _provider_circuit_allows("ppdvn", get_fn):
        return {
            "ok": False, "found": False, "status": 429, "latency_ms": 0,
            "error": "circuit_open: PPDVN tạm tắt sau lỗi 429/5xx", "circuit_open": True,
        }
    req_get = get_fn or _HTTP_SESSION.get
    t0 = time.time()

    def _fetch_ppdvn_rows(nxb_id: str, to_sec: float) -> tuple[int, list[dict], str]:
        try:
            resp = req_get(
                PPDVN_SEARCH_URL,
                params={"query": q, "id_nxb": nxb_id},
                headers={"User-Agent": "BookSortAI/1.0"},
                timeout=to_sec,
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
            return 0, [], err
        except TypeError as _te:
            if "verify" not in str(_te):
                raise
            resp = req_get(
                PPDVN_SEARCH_URL,
                params={"query": q, "id_nxb": nxb_id},
                headers={"User-Agent": "BookSortAI/1.0"},
                timeout=to_sec,
            )
        st = int(getattr(resp, "status_code", 500) or 500)
        if st >= 400:
            _provider_circuit_note("ppdvn", False, st, _retry_after_seconds(resp), get_fn)
            err = dbglog.log_debug_error(f"ERR_PPDVN_HTTP_{st}", f"Cổng PPDVN trả về HTTP {st}", level="WARNING", query=q[:50])
            return st, [], err
        _provider_circuit_note("ppdvn", True, st, 0.0, get_fn)

        html_text = getattr(resp, "text", "") or ""
        tables = re.findall(r"<table[^>]*>.*?</table>", html_text, flags=re.S | re.I)
        if not tables:
            return 200, [], ""

        rows = re.findall(r"<tr[^>]*>(.*?)</tr>", tables[0], flags=re.S | re.I)
        recs = []
        for row_html in rows[1:]:
            cells = [
                html_lib.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", c)).strip())
                for c in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", row_html, flags=re.S | re.I)
            ]
            if len(cells) < 9:
                continue
            isbn = cells[1]
            title = cells[2]
            au_cell = cells[3]
            translator = cells[4]
            self_pub = cells[6]
            partner = cells[7]
            reg_no = cells[8]
            pub_decoded = decode_ppdvn_publisher(reg_no)
            m_yr = re.search(r"-(20\d{2})/", reg_no)
            if title:
                recs.append({
                    "isbn": isbn,
                    "title": title,
                    "authors": [au_cell] if au_cell else [],
                    "translator": translator,
                    "publisher": pub_decoded,
                    "publish_year": m_yr.group(1) if m_yr else "",
                    "partner": partner,
                    "self_published": bool(self_pub),
                    "registration_no": reg_no,
                })
        return 200, recs, ""

    try:
        status, records, err = _fetch_ppdvn_rows(id_nxb, timeout)
        if err:
            return {"ok": False, "found": False, "status": status, "latency_ms": int((time.time() - t0) * 1000), "error": err}
        if not records and id_nxb != "-1" and get_fn is None:
            rem_to = float(timeout) - (time.time() - t0)
            if rem_to >= 1.5:
                status, records, err = _fetch_ppdvn_rows("-1", rem_to)
                if err:
                    return {"ok": False, "found": False, "status": status, "latency_ms": int((time.time() - t0) * 1000), "error": err}

        elapsed_ms = int((time.time() - t0) * 1000)
        if not records:
            return {"ok": True, "found": False, "status": 200, "latency_ms": elapsed_ms, "error": ""}

        q_norm = _norm(q)
        au_norm = _norm(author)
        pub_q_norm = _norm(publisher)
        ref_prefixes = (
            "hoc tot", "giai bai tap", "de kiem tra", "on tap", "boi duong",
            "phuong phap giai", "luyen thi", "dot pha", "bi quyet", "cam nang",
            "so tay", "vo bai tap", "vo thuc hanh", "bai tap thuc hanh",
            "trong tam kien thuc", "chinh phuc",
            "trong tam", "vietjack", "tong hop", "tom tat", "trac nghiem",
            "but pha", "bai giang", "giai chi tiet",
            "danh gia", "bam sat sgk", "bam sat",
        )
        scored: list[tuple[float, dict]] = []
        generic_q = _is_generic_short_title_query(q)
        for rec in records:
            t_norm = _norm(rec["title"])
            if generic_q and not (t_norm == q_norm or t_norm.startswith(q_norm + " ")):
                continue
            if any(rp in t_norm and rp not in q_norm for rp in ref_prefixes):
                continue
            if ("bai tap " in t_norm or t_norm.startswith("bai tap")) and "bai tap" not in q_norm:
                continue
            if ("chuyen de " in t_norm) and "chuyen de" not in q_norm:
                continue
            if _has_book_match_conflict(q_norm, t_norm):
                continue

            sim = difflib.SequenceMatcher(None, q_norm, t_norm).ratio()
            if t_norm == q_norm:
                sim += 0.65
            elif t_norm.startswith(q_norm):
                sim += 0.35
            elif q_norm in t_norm and not generic_q:
                sim += 0.20

            if "tap mot" in q_norm or "tap 1" in q_norm:
                if "tap mot" in t_norm or "tap 1" in t_norm:
                    sim += 0.25
                elif "tap hai" in t_norm or "tap 2" in t_norm:
                    sim -= 0.25
            elif "tap hai" in q_norm or "tap 2" in q_norm:
                if "tap hai" in t_norm or "tap 2" in t_norm:
                    sim += 0.25
                elif "tap mot" in t_norm or "tap 1" in t_norm:
                    sim -= 0.25

            pub_norm = _norm(rec.get("publisher", ""))
            if pub_q_norm and pub_norm and (pub_q_norm in pub_norm or pub_norm in pub_q_norm):
                sim += 0.30
            elif any(k in pub_norm for k in ("giao duc", "dai hoc su pham", "dai hoc hue")):
                sim += 0.22

            if au_norm:
                rec_au_norm = _norm(" ".join(rec.get("authors") or []))
                au_tokens = [tok for tok in au_norm.split() if len(tok) >= 2]
                if au_norm in rec_au_norm or (au_tokens and all(tok in rec_au_norm for tok in au_tokens[-2:])):
                    sim += 0.45

            if rec["self_published"]:
                sim += 0.08
            scored.append((sim, rec))

        scored.sort(key=lambda x: x[0], reverse=True)
        if not scored or scored[0][0] < 0.45:
            return {"ok": True, "found": False, "status": 200, "latency_ms": elapsed_ms, "error": ""}

        best_rec = dict(scored[0][1])
        best_rec.update({
            "ok": True,
            "found": True,
            "status": 200,
            "latency_ms": elapsed_ms,
            "verified_vn": True,
            "matches_count": len(records),
            "candidates": [dict(x[1]) for x in scored[: max(1, int(max_records or 3))]],
            "error": "",
        })
        if cache_obj is not None and cache_key:
            try:
                cache_obj.put(cache_key, best_rec, ttl=30.0 * 86400.0)
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                pass
        return best_rec
    except requests.exceptions.Timeout:
        _provider_circuit_note("ppdvn", False, 0, 0.0, get_fn)
        err = dbglog.log_debug_error("ERR_PPDVN_TIMEOUT", f"Cổng PPDVN quá thời gian ({timeout}s)", level="WARNING", query=q[:50])
        return {"ok": False, "found": False, "status": 408, "latency_ms": int((time.time() - t0) * 1000), "error": err}
    except (requests.RequestException, OSError, RuntimeError, ValueError, TypeError, KeyError) as e:
        _provider_circuit_note("ppdvn", False, 0, 0.0, get_fn)
        err = dbglog.log_debug_error("ERR_PPDVN_NET", "Lỗi kết nối cổng PPDVN", level="WARNING", query=q[:50], err=e)
        return {"ok": False, "found": False, "status": 0, "latency_ms": int((time.time() - t0) * 1000), "error": err}


def _lookup_openlibrary_simple(query: str, timeout: float = 2.0) -> dict:
    """Fallback metadata sạch cho sách ngoại ngữ khi Google Books bị 429/quota."""
    q = (query or "").strip()
    if not q or not _provider_circuit_allows("openlibrary"):
        return {"found": False}
    try:
        resp = _HTTP_SESSION.get(
            "https://openlibrary.org/search.json",
            params={
                "q": q, "limit": 3,
                "fields": "title,author_name,publisher,first_publish_year,number_of_pages_median,isbn,cover_i,language",
            },
            headers={"User-Agent": "BookSortAI/1.0"},
            timeout=max(0.8, min(float(timeout or 2.0), 2.5)),
        )
        st = int(getattr(resp, "status_code", 0) or 0)
        if st >= 400:
            _provider_circuit_note("openlibrary", False, st, _retry_after_seconds(resp))
            return {"found": False}
        _provider_circuit_note("openlibrary", True, st)
        docs = ((resp.json() if hasattr(resp, "json") else {}) or {}).get("docs") or []
        best = None
        best_sc = 0.0
        for d in docs:
            title = str(d.get("title") or "").strip()
            if not title or not _title_matches_short_query(q, title):
                continue
            sc = _score_book_match(q, title)
            if sc > best_sc:
                best_sc = sc
                best = d
        if not best or best_sc < 0.45:
            return {"found": False}
        isbns = [re.sub(r"[^0-9Xx]", "", str(x)) for x in (best.get("isbn") or [])]
        isbn13 = next((x for x in isbns if len(x) == 13 and x.startswith(("978", "979"))), "")
        isbn10 = next((x for x in isbns if len(x) == 10), "")
        cover_i = best.get("cover_i")
        title = str(best.get("title") or "").strip()
        return {
            "found": True,
            "title": title,
            "authors": [str(a).strip() for a in (best.get("author_name") or []) if str(a).strip()],
            "publisher": str(((best.get("publisher") or []) or [""])[0]).strip(),
            "publish_year": str(best.get("first_publish_year") or "").strip(),
            "page_count": best.get("number_of_pages_median"),
            "isbn": isbn13 or isbn10,
            "thumbnail": f"https://covers.openlibrary.org/b/id/{cover_i}-M.jpg" if cover_i else "",
            "language": str(((best.get("language") or []) or [""])[0]).strip(),
            "score": round(best_sc, 3),
        }
    except (requests.RequestException, OSError, ValueError, TypeError, KeyError, AttributeError):
        _provider_circuit_note("openlibrary", False, 0)
        return {"found": False}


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
        # PPDVN là cổng sách Việt Nam: không gọi cho truy vấn ngoại ngữ
        pp = {"ok": False, "found": False}

    ol = {}
    if not gb.get("found") and not pp.get("found") and not _is_vietnamese_text(q):
        ol = _lookup_openlibrary_simple(q, timeout=min(float(timeout or 2.0), 2.0))

    sources = []
    if gb.get("found"):
        sources.append("google_books")
    if pp.get("found"):
        sources.append("ppdvn")
    if ol.get("found"):
        sources.append("openlibrary")

    found = bool(sources)
    title = (pp.get("title") if pp.get("found") and _is_vietnamese_text(q) else "") or gb.get("title") or pp.get("title") or ol.get("title") or ""
    publisher = (pp.get("publisher") if pp.get("found") else "") or gb.get("publisher") or ol.get("publisher") or ""
    authors = (gb.get("authors") or []) or (pp.get("authors") or []) or (ol.get("authors") or [])
    isbn = (pp.get("isbn") if pp.get("found") else "") or gb.get("isbn") or ol.get("isbn") or ""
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
        "published_date": gb.get("published_date", "") if gb.get("found") else ol.get("publish_year", ""),
        "page_count": gb.get("page_count") if gb.get("found") else ol.get("page_count"),
        "partner": pp.get("partner", "") if pp.get("found") else "",
        "translator": pp.get("translator", "") if pp.get("found") else "",
        "registration_no": pp.get("registration_no", "") if pp.get("found") else "",
        "isbn": isbn,
        "categories": categories,
        "description": gb.get("description", "") if gb.get("found") else "",
        "price": gb.get("price") if gb.get("found") else None,
        "currency": gb.get("currency", "") if gb.get("found") else "",
        "language": language or (ol.get("language", "") if ol.get("found") else ""),
        "thumbnail": gb.get("thumbnail", "") if gb.get("found") else ol.get("thumbnail", ""),
        "ppdvn_verified": bool(pp.get("found")),
        "sources": sources,
        "from_cache": False,
        "error": " | ".join(errors) if (not found and errors) else "",
    }

    if cache is not None:
        ttl_s = getattr(cache, "positive_ttl_sec", 30.0 * 86400.0) if found else getattr(cache, "negative_ttl_sec", 900.0)
        cache.put(q, merged, ttl=ttl_s)
    return merged


# Đã gỡ bỏ danh mục SGK điền giả (ISBN/giá/số trang/năm XB ước lượng) — chỉ dùng dữ liệu tra cứu thực tế.
VN_TEXTBOOK_CATALOG: dict = {}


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
    """Đã tắt tra cứu danh mục SGK điền giả để tránh gán sai ISBN/giá/tác giả."""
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


_REF_BRAND_KWS = ("vietjack", "loigiaihay", "tkbooks", "megabook", "moonbook", "mcbooks", "qbooks")
_VOL_WORD_MAP = {"mot": "1", "hai": "2", "ba": "3", "bon": "4", "i": "1", "ii": "2", "iii": "3", "iv": "4"}
_BOOK_TYPE_FLAGS = (
    ("sbt", "sach bai tap", "bai tap"),
    ("chuyen de",),
    (
        "tham khao", "on thi", "luyen thi", "de thi", "nang cao", "boi duong",
        "hoc tot", "de hoc tot", "giai bai tap", "giai toan", "huong dan",
        "phuong phap", "cam nang", "tu hoc", "trong tam", "tuyen tap",
        "bo de", "bi quyet", "phan loai", "so tay", "chinh phuc",
        "tong hop", "tom tat", "he thong", "so do", "trac nghiem", "tu luan",
        "vietjack", "loigiaihay", "hocmai", "moonbook", "megabook", "tkbooks",
        "mcbooks", "qbooks", "stk", "sach tham khao", "but pha", "bai giang",
        "luyen giai", "giai chi tiet", "de kiem tra", "danh gia", "bam sat sgk", "bam sat",
    ),
)
_BOOK_SERIES_FLAGS = (
    ("ket noi tri thuc",),
    ("chan troi sang tao",),
    ("canh dieu",),
)

_SUBJECT_EXTRACT_RULES: tuple[tuple[str, str], ...] = (
    ("tieng anh", r"\b(?:tieng anh|global success)\b"),
    ("ngu van", r"\bngu van\b"),
    ("vat li", r"\b(?:vat li|vat ly)\b"),
    ("hoa hoc", r"\bhoa hoc\b"),
    ("sinh hoc", r"\bsinh hoc\b"),
    ("lich su", r"\blich su\b"),
    ("dia li", r"\b(?:dia li|dia ly)\b"),
    ("gdkt", r"\b(?:kinh te|phap luat|gdkt)\b"),
    ("tin hoc", r"\btin hoc\b"),
    ("cong nghe", r"\bcong nghe\b"),
    ("the chat", r"\b(?:the chat|bong ro|cau long)\b"),
    ("gdqp", r"\b(?:quoc phong|an ninh|gdqp)\b"),
    ("hdtn", r"\b(?:trai nghiem|huong nghiep|hdtn)\b"),
)


def _extract_subject_set(norm_txt: str) -> set[str]:
    t = _norm(norm_txt)
    if not t:
        return set()
    out: set[str] = set()
    toan_txt = re.sub(r"\b(?:an toan|hoan toan|ke toan|toan dien|toan bo|toan quoc)\b", " ", t)
    if re.search(r"\b(?:(?<!ke )toan|dai so|hinh hoc|giai tich)\b", toan_txt):
        out.add("toan")
    for subj, pat in _SUBJECT_EXTRACT_RULES:
        if re.search(pat, t):
            out.add(subj)
    return out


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
    qs = _extract_subject_set(qn)
    cs = _extract_subject_set(cn)
    if qs and cs and (cs - qs):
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


_TIKI_CIRCUIT_LOCK = threading.Lock()
_TIKI_CIRCUIT = {"open_until": 0.0, "failures": 0}


def _reset_tiki_circuit() -> None:
    with _TIKI_CIRCUIT_LOCK:
        _TIKI_CIRCUIT["open_until"] = 0.0
        _TIKI_CIRCUIT["failures"] = 0


def _tiki_circuit_allows() -> bool:
    with _TIKI_CIRCUIT_LOCK:
        return time.time() >= float(_TIKI_CIRCUIT.get("open_until") or 0.0)


def _tiki_circuit_note(ok: bool, status: int = 0) -> None:
    """Ngắt tạm Tiki 60s sau 2 lỗi liên tiếp (403/429/5xx/timeout) để nhanh & tránh bị chặn hơn."""
    with _TIKI_CIRCUIT_LOCK:
        if ok:
            _TIKI_CIRCUIT["failures"] = 0
            _TIKI_CIRCUIT["open_until"] = 0.0
            return
        if status not in (0, 403, 429) and status < 500:
            return
        _TIKI_CIRCUIT["failures"] = int(_TIKI_CIRCUIT.get("failures") or 0) + 1
        if _TIKI_CIRCUIT["failures"] >= 2:
            _TIKI_CIRCUIT["open_until"] = time.time() + 60.0
            _TIKI_CIRCUIT["failures"] = 0


_PROVIDER_CIRCUIT_LOCK = threading.Lock()
_PROVIDER_CIRCUITS: dict[str, dict] = {}


def _reset_provider_circuits(provider: str = "") -> None:
    with _PROVIDER_CIRCUIT_LOCK:
        if provider:
            _PROVIDER_CIRCUITS.pop(provider, None)
        else:
            _PROVIDER_CIRCUITS.clear()


def _provider_circuit_allows(provider: str, get_fn=None) -> bool:
    # Mock/injected get_fn luôn chạy để unit test xác định; chỉ ngắt mạng thật
    if get_fn is not None:
        return True
    with _PROVIDER_CIRCUIT_LOCK:
        st = _PROVIDER_CIRCUITS.get(provider) or {}
        return time.time() >= float(st.get("open_until") or 0.0)


def _provider_circuit_note(provider: str, ok: bool, status: int = 0, retry_after: float = 0.0, get_fn=None) -> None:
    if get_fn is not None:
        return
    with _PROVIDER_CIRCUIT_LOCK:
        st = _PROVIDER_CIRCUITS.setdefault(provider, {"failures": 0, "open_until": 0.0})
        if ok:
            st["failures"] = 0
            st["open_until"] = 0.0
            return
        if status not in (0, 403, 429) and status < 500:
            return
        st["failures"] = int(st.get("failures") or 0) + 1
        threshold = 1 if status == 429 else 2
        if st["failures"] >= threshold:
            cooldown = float(retry_after or (300.0 if status == 429 else 60.0))
            st["open_until"] = time.time() + min(3600.0, max(15.0, cooldown))
            st["failures"] = 0


def _retry_after_seconds(resp) -> float:
    try:
        headers = getattr(resp, "headers", None) or {}
        val = headers.get("Retry-After") if hasattr(headers, "get") else ""
        if val is None:
            val = headers.get("retry-after", "") if hasattr(headers, "get") else ""
        return max(0.0, float(str(val).strip())) if str(val).strip() else 0.0
    except (ValueError, TypeError):
        return 0.0


def _is_generic_short_title_query(q: str) -> bool:
    toks = [x for x in _norm(q).split() if len(x) >= 2 or x.isdigit()]
    return 0 < len(toks) <= 2


def _title_matches_short_query(q: str, cand_title: str) -> bool:
    if not _is_generic_short_title_query(q):
        return True
    qn = _norm(q)
    cn = _norm(cand_title)
    return cn == qn or cn.startswith(qn + " ")


def _is_public_ip(ip) -> bool:
    """Chỉ cho phép IP công khai hợp lệ (chặn loopback, private, link-local, CGNAT 100.64.0.0/10, multicast...)."""
    import ipaddress
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
        return False
    return bool(getattr(ip, "is_global", False))


def _validate_url_base(url: str) -> tuple[bool, str, int, str | None]:
    """Kiểm tra cú pháp URL ngoài (scheme, host, literal IP) không phân giải DNS."""
    import ipaddress
    import socket
    import urllib.parse
    try:
        u = urllib.parse.urlsplit(str(url or "").strip())
        scheme = (u.scheme or "").lower()
        if scheme not in ("http", "https") or not u.hostname:
            return False, "", 0, None
        if u.username or u.password or "\\" in (u.netloc or ""):
            return False, "", 0, None
        host = u.hostname.strip().lower().rstrip(".")
        if not host or "%" in host:
            return False, "", 0, None
        if host in ("localhost", "nip.io", "sslip.io", "xip.io", "localtest.me", "lvh.me") or host.endswith(
            (".localhost", ".local", ".localdomain", ".internal", ".nip.io", ".sslip.io", ".xip.io", ".localtest.me", ".lvh.me")
        ):
            return False, "", 0, None
        try:
            port = u.port
        except ValueError:
            return False, "", 0, None
        eff_port = int(port) if port is not None else (443 if scheme == "https" else 80)
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            try:
                # Chặn dạng IP rút gọn/thập phân/hex mà trình duyệt vẫn phân giải (vd 2130706433, 127.1)
                ip = ipaddress.IPv4Address(socket.inet_aton(host))
            except (OSError, ValueError):
                ip = None
        if ip is not None:
            if not _is_public_ip(ip):
                return False, "", 0, None
            norm_ip = ip.ipv4_mapped if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped else ip
            return True, host, eff_port, str(norm_ip)
        return True, host, eff_port, None
    except (ValueError, TypeError, OSError):
        return False, "", 0, None


def _resolve_and_validate_url(url: str) -> tuple[bool, list[str]]:
    """Kiểm tra SSRF fail-closed và trả về danh sách IP công khai đã phân giải cho host."""
    import ipaddress
    import socket
    ok, host, eff_port, literal_ip = _validate_url_base(url)
    if not ok:
        return False, []
    if literal_ip is not None:
        return True, [literal_ip]
    try:
        infos = socket.getaddrinfo(host, eff_port, type=socket.SOCK_STREAM)
    except (socket.gaierror, OSError):
        return False, []
    if not infos:
        return False, []
    resolved_ips: list[str] = []
    for info in infos:
        sockaddr = info[4] if len(info) > 4 else ()
        addr = str(sockaddr[0]).split("%", 1)[0] if sockaddr else ""
        if not addr:
            continue
        try:
            resolved_ip = ipaddress.ip_address(addr)
        except ValueError:
            return False, []
        if not _is_public_ip(resolved_ip):
            return False, []
        norm_ip = (
            resolved_ip.ipv4_mapped
            if isinstance(resolved_ip, ipaddress.IPv6Address) and resolved_ip.ipv4_mapped
            else resolved_ip
        )
        ip_str = str(norm_ip)
        if ip_str not in resolved_ips:
            resolved_ips.append(ip_str)
    if not resolved_ips:
        return False, []
    return True, resolved_ips


def _is_safe_external_url(url: str, *, resolve_dns: bool = True) -> bool:
    """Chặn SSRF khi tải ảnh/URL bên ngoài: chỉ http(s), host công khai, fail-closed khi lỗi DNS."""
    if resolve_dns:
        ok, _ = _resolve_and_validate_url(url)
        return ok
    ok, _, _, _ = _validate_url_base(url)
    return ok


class _PinnedIPHTTPAdapter(HTTPAdapter):
    """HTTPAdapter ghim kết nối TCP tới IP đã kiểm chứng để chống DNS Rebinding TOCTOU."""

    def __init__(self, pinned_ip: str, orig_host: str, **kwargs):
        self.pinned_ip = pinned_ip
        self.orig_host = orig_host
        super().__init__(**kwargs)

    def build_connection_pool_key_attributes(self, request, verify, cert=None):
        host_params, pool_kwargs = super().build_connection_pool_key_attributes(request, verify, cert)
        host_params["host"] = self.pinned_ip
        if host_params.get("scheme") == "https":
            pool_kwargs["assert_hostname"] = self.orig_host
            pool_kwargs["server_hostname"] = self.orig_host
        return host_params, pool_kwargs


def _is_real_requests_getter(getter) -> bool:
    if getter is requests.get:
        return True
    return getattr(getter, "__self__", None) is _HTTP_SESSION and getattr(getter, "__func__", None) is requests.Session.get


def _pinned_requests_get(url: str, ips: list[str], headers=None, timeout: float = 0.7):
    import urllib.parse
    orig_host = (urllib.parse.urlsplit(url).hostname or "").strip().lower().rstrip(".")
    req_headers = dict(headers) if headers else {}
    if orig_host and not any(k.lower() == "host" for k in req_headers):
        req_headers["Host"] = orig_host
    ordered_ips = [ip for ip in ips if ":" not in ip] + [ip for ip in ips if ":" in ip]
    last_exc = None
    for idx, pinned_ip in enumerate(ordered_ips):
        with requests.Session() as sess:
            sess.trust_env = False
            adapter = _PinnedIPHTTPAdapter(pinned_ip, orig_host)
            sess.mount("https://", adapter)
            sess.mount("http://", adapter)
            try:
                return sess.get(url, headers=req_headers, timeout=timeout, allow_redirects=False)
            except requests.exceptions.ConnectionError as exc:
                last_exc = exc
                if idx + 1 < len(ordered_ips):
                    continue
                raise
    if last_exc is not None:
        raise last_exc
    return None


def _safe_http_get(getter, url: str, headers=None, timeout: float = 0.7, max_redirects: int = 3):
    """Tải HTTP GET an toàn chống SSRF & DNS rebinding TOCTOU: tắt auto-redirect, ghim IP đã kiểm chứng."""
    import urllib.parse
    cur = str(url or "").strip()
    use_pinned = _is_real_requests_getter(getter)
    for _ in range(max(0, int(max_redirects)) + 1):
        ok, ips = _resolve_and_validate_url(cur)
        if not ok or not ips:
            return None
        if use_pinned:
            resp = _pinned_requests_get(cur, ips, headers=headers, timeout=timeout)
        else:
            try:
                resp = getter(cur, headers=headers, timeout=timeout, allow_redirects=False)
            except TypeError:
                resp = getter(cur, headers=headers, timeout=timeout)
        if resp is None:
            return None
        code = int(getattr(resp, "status_code", 0) or 0)
        if code in (301, 302, 303, 307, 308):
            hdr_map = getattr(resp, "headers", None) or {}
            loc = hdr_map.get("Location") or hdr_map.get("location") or ""
            close_fn = getattr(resp, "close", None)
            if callable(close_fn):
                close_fn()
            if not loc:
                return None
            cur = urllib.parse.urljoin(cur, str(loc).strip())
            continue
        return resp
    return None


_TIKI_SEARCH_LOCKS: dict[str, threading.Lock] = {}
_TIKI_SEARCH_LOCKS_GUARD = threading.Lock()
_TIKI_SEARCH_MEM: dict[str, tuple[float, int, list]] = {}
_TIKI_SEARCH_MEM_TTL_S = 5.0


def _get_tiki_search_lock(norm_q: str) -> threading.Lock:
    with _TIKI_SEARCH_LOCKS_GUARD:
        lk = _TIKI_SEARCH_LOCKS.get(norm_q)
        if lk is None:
            if len(_TIKI_SEARCH_LOCKS) >= 128:
                _TIKI_SEARCH_LOCKS.pop(next(iter(_TIKI_SEARCH_LOCKS)), None)
            lk = threading.Lock()
            _TIKI_SEARCH_LOCKS[norm_q] = lk
        return lk


def _tiki_api_search_raw(
    query: str,
    limit: int = 6,
    timeout: float = 1.3,
    get_fn=None,
    cache: BookMetadataCache | None = None,
    default_getter=None,
) -> list:
    """Gọi Tiki Product Search 1 lần với single-flight + cache ngắn 5s để tránh gọi trùng khi chạy song song."""
    q = " ".join(str(query or "").split()).strip()
    if not q:
        return []
    lim = max(1, int(limit or 6))
    fetch_lim = max(6, lim) if get_fn is None else lim
    norm_q = _norm(q)
    cache_key = f"tiki_api::v1::{lim}::{norm_q}"
    if cache is not None:
        try:
            cached = cache.get(cache_key)
            if isinstance(cached, list):
                return list(cached)
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            pass
    use_breaker = get_fn is None
    if use_breaker and not _tiki_circuit_allows():
        return []

    def _do_fetch() -> tuple[list, bool]:
        getter = get_fn or default_getter or _HTTP_SESSION.get
        hdrs = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
        out_items: list = []
        ok_200 = False
        try:
            import urllib.parse
            url = f"https://tiki.vn/api/v2/products?limit={fetch_lim}&category=8322&q={urllib.parse.quote(q)}"
            resp = getter(url, headers=hdrs, timeout=float(timeout or 1.3))
            status = int(getattr(resp, "status_code", 0) or 0)
            if status == 200:
                ok_200 = True
                data = resp.json() if hasattr(resp, "json") else {}
                out_items = list((data or {}).get("data") or [])[:fetch_lim]
                if use_breaker:
                    _tiki_circuit_note(True)
            elif use_breaker:
                _tiki_circuit_note(False, status)
        except (requests.RequestException, OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
            _LOG.debug("Bỏ qua lỗi Tiki search (%s:search_raw)", __name__, exc_info=True)
            if use_breaker:
                _tiki_circuit_note(False, 0)
        return out_items, ok_200

    if get_fn is not None:
        items, _ = _do_fetch()
    else:
        now = time.monotonic()
        with _TIKI_SEARCH_LOCKS_GUARD:
            mem_hit = _TIKI_SEARCH_MEM.get(norm_q)
            if mem_hit is not None and (now - mem_hit[0]) <= _TIKI_SEARCH_MEM_TTL_S and mem_hit[1] >= lim:
                return list(mem_hit[2][:lim])
        lk = _get_tiki_search_lock(norm_q)
        with lk:
            now2 = time.monotonic()
            with _TIKI_SEARCH_LOCKS_GUARD:
                mem_hit2 = _TIKI_SEARCH_MEM.get(norm_q)
                if mem_hit2 is not None and (now2 - mem_hit2[0]) <= _TIKI_SEARCH_MEM_TTL_S and mem_hit2[1] >= lim:
                    return list(mem_hit2[2][:lim])
            if not _tiki_circuit_allows():
                return []
            fetched, ok_200 = _do_fetch()
            if ok_200 and fetched:
                with _TIKI_SEARCH_LOCKS_GUARD:
                    if len(_TIKI_SEARCH_MEM) >= 128:
                        _TIKI_SEARCH_MEM.pop(next(iter(_TIKI_SEARCH_MEM)), None)
                    _TIKI_SEARCH_MEM[norm_q] = (time.monotonic(), fetch_lim, list(fetched))
            items = fetched[:lim]

    if cache is not None:
        try:
            cache.put(cache_key, items, ttl=(86400.0 if items else 600.0))
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            pass
    return items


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

    cache_key = f"vn_price::{_norm(q)}::{_norm(publisher)}::{_norm(isbn)}"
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
        except (requests.RequestException, OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
            _LOG.debug("Bỏ qua lỗi (%s:1116)", __name__, exc_info=True)
        return cands

    def _fetch_tiki():
        cands = []
        items = _tiki_api_search_raw(
            q, limit=6, timeout=eff_to,
            get_fn=get_fn, cache=(cache if get_fn is None else None),
        )
        for item in items[:6]:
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
        return cands

    sapo_sites = [("nxbkimdong.com.vn", "NXB Kim Đồng"), ("nhanam.vn", "Nhã Nam")]
    if pub_norm:
        # Nhà XB đã xác định: chỉ gọi đúng sàn Sapo khớp NXB thay vì gọi cả 2 sàn vô ích
        sapo_sites = [
            (d, lbl) for d, lbl in sapo_sites
            if ("kim dong" in pub_norm and "kimdong" in d) or ("nha nam" in pub_norm and "nhanam" in d)
        ]

    all_cands = []
    with ThreadPoolExecutor(max_workers=max(1, len(sapo_sites) + 1)) as pool:
        futs = [pool.submit(_fetch_tiki)]
        for d, lbl in sapo_sites:
            futs.append(pool.submit(_fetch_sapo, d, lbl))
        for f in futs:
            try:
                all_cands.extend(f.result())
            except (requests.RequestException, RuntimeError, ValueError, TypeError, KeyError, OSError):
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
    except ImportError:
        return 0.0
    try:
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
    except (cv2.error, ValueError, TypeError, AttributeError):
        return 0.0


def _fetch_tiki_product_detail(
    product_id: int | str,
    timeout: float = 2.5,
    get_fn=None,
) -> dict:
    """Lấy chi tiết Tiki có cache bền vững + single-flight; bỏ qua cache khi test inject get_fn."""
    if get_fn is not None:
        return _fetch_tiki_product_detail_uncached(product_id, timeout, get_fn)
    pid = str(product_id or "").strip()
    if not pid:
        return {}
    cache_obj = None
    cache_key = f"tiki_detail::{pid}"
    try:
        cache_obj = get_default_cache()
        cached = cache_obj.get(cache_key)
        if isinstance(cached, dict) and cached:
            return dict(cached)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        cache_obj = None
    lk = _get_tiki_detail_lock(pid)
    with lk:
        if cache_obj is not None:
            try:
                cached = cache_obj.get(cache_key)
                if isinstance(cached, dict) and cached:
                    return dict(cached)
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                pass
        data = _fetch_tiki_product_detail_uncached(product_id, timeout, None)
        if isinstance(data, dict) and data and cache_obj is not None:
            try:
                cache_obj.put(cache_key, data, ttl=7.0 * 86400.0)
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                pass
        return data


_TIKI_DETAIL_LOCKS = {}
_TIKI_DETAIL_LOCKS_GUARD = threading.Lock()


def _get_tiki_detail_lock(pid: str):
    with _TIKI_DETAIL_LOCKS_GUARD:
        lk = _TIKI_DETAIL_LOCKS.get(pid)
        if lk is None:
            if len(_TIKI_DETAIL_LOCKS) >= 256:
                _TIKI_DETAIL_LOCKS.pop(next(iter(_TIKI_DETAIL_LOCKS)), None)
            lk = threading.Lock()
            _TIKI_DETAIL_LOCKS[pid] = lk
        return lk


def _fetch_tiki_product_detail_uncached(
    product_id: int | str,
    timeout: float = 2.5,
    get_fn=None,
) -> dict:
    """Lấy chi tiết tác giả, đồng tác giả, NXB, năm XB, số trang, khổ cỡ, ISBN, giá bìa từ Tiki Product API."""
    pid = str(product_id or "").strip()
    if not pid:
        return {}
    use_breaker = get_fn is None
    if use_breaker and not _tiki_circuit_allows():
        return {}
    getter = get_fn or _HTTP_SESSION.get
    hdrs = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    try:
        resp = getter(f"https://tiki.vn/api/v2/products/{pid}", headers=hdrs, timeout=float(timeout or 2.5))
        st = int(getattr(resp, "status_code", 0) or 0)
        if st != 200:
            if use_breaker:
                _tiki_circuit_note(False, st)
            return {}
        if use_breaker:
            _tiki_circuit_note(True)
        data = resp.json() if hasattr(resp, "json") else {}
        if not isinstance(data, dict):
            return {}

        authors_list = []
        for au in (data.get("authors") or []):
            raw_nm = str(au.get("name") or "").strip() if isinstance(au, dict) else str(au or "").strip()
            nm = _normalize_vn_author(raw_nm)
            if nm and nm not in authors_list:
                authors_list.append(nm)
        author = authors_list[0] if authors_list else _normalize_vn_author(str(data.get("author_name") or "").strip())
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
    except (requests.RequestException, OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
        if get_fn is None:
            _tiki_circuit_note(False, 0)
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

    web_cache_key = ""
    if cache is not None and get_fn is None and img_bgr is None:
        web_cache_key = "slims_web_match::v1::" + "::".join(
            (_norm(eff_title), _norm(q_author), _norm(publisher), q_isbn, q_curr)
        )
        try:
            cached_web = cache.get(web_cache_key)
            if isinstance(cached_web, dict):
                out_cw = dict(cached_web)
                out_cw["from_cache"] = True
                return out_cw
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            web_cache_key = ""

    eff_to = min(max(1.0, float(timeout or 2.2)), 5.0)
    getter = get_fn or _HTTP_SESSION.get
    hdrs = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    pub_norm = _norm(publisher)
    eff_norm = _norm(eff_title)
    is_vn_q = _is_vietnamese_text(eff_title) if eff_title else True
    has_non_tb_kw = any(re.search(rf"\b{re.escape(k)}\b", eff_norm) for k in _NON_TEXTBOOK_KW) if eff_norm else False
    has_ct18_kw = any(
        k in eff_norm for k in ("ket noi tri thuc", "chan troi sang tao", "canh dieu", "global success")
    )
    is_sgk_q = (q_curr in ("ct2006", "ct2018")) or ("giao duc" in pub_norm) or (has_ct18_kw and not has_non_tb_kw)
    q_has_ref_brand = any(bk in eff_norm for bk in _REF_BRAND_KWS) if eff_norm else False

    def _search_tiki():
        if not eff_title and not q_isbn:
            return []
        out = []
        items = _tiki_api_search_raw(
            eff_title or q_isbn, limit=6, timeout=min(eff_to, 1.3),
            get_fn=get_fn, cache=(cache if get_fn is None else None),
        )
        for item in items[:6]:
            ctitle = str(item.get("name") or "").strip()
            if not ctitle:
                continue
            u_path = str(item.get("url_path") or "").strip().lstrip("/")
            if is_sgk_q or not q_has_ref_brand:
                c_check = f"{_norm(ctitle)} {_norm(u_path)}"
                if any(bk in c_check for bk in _REF_BRAND_KWS):
                    continue
            if q_curr == "ct2006" and _is_ct2018_title(ctitle):
                continue
            sc = _score_book_match(eff_title, ctitle) if eff_title else 0.72
            if eff_title and sc < 0.58:
                continue
            if eff_title and not _title_matches_short_query(eff_title, ctitle):
                continue
            price_v = _parse_vnd_int(item.get("original_price")) or _parse_vnd_int(item.get("price"))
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
        return out

    def _search_sapo(domain: str, label: str):
        if not eff_title:
            return []
        sapo_cache_key = f"sapo_search::v1::{domain}::{_norm(eff_title)}"
        if cache is not None and get_fn is None:
            try:
                cached_sp = cache.get(sapo_cache_key)
                if isinstance(cached_sp, list):
                    return list(cached_sp)
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                pass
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
                if eff_title and not _title_matches_short_query(eff_title, ctitle):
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
        except (requests.RequestException, OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
            _LOG.debug("Bỏ qua lỗi (%s:1422)", __name__, exc_info=True)
        if cache is not None and get_fn is None:
            try:
                cache.put(sapo_cache_key, out, ttl=(86400.0 if out else 600.0))
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                pass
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
        except (requests.RequestException, OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
            _LOG.debug("Bỏ qua lỗi (%s:1458)", __name__, exc_info=True)
        return {}

    with ThreadPoolExecutor(max_workers=5) as pool:
        f_tiki = pool.submit(_search_tiki)
        f_kd = (
            pool.submit(_search_sapo, "nxbkimdong.com.vn", "NXB Kim Đồng")
            if (is_vn_q and not is_sgk_q and (not pub_norm or "kim dong" in pub_norm))
            else None
        )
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
            except (requests.RequestException, RuntimeError, ValueError, TypeError, KeyError, OSError):
                _LOG.debug("Bỏ qua lỗi (%s:1483)", __name__, exc_info=True)
        try:
            meta_res = f_meta.result() or {}
            if meta_res.get("found"):
                if q_curr == "ct2006" and _is_ct2018_title(meta_res.get("title") or ""):
                    meta_res = {}
                else:
                    _mpd = str(meta_res.get("published_date") or "")
                    _my = re.search(r"\b(19\d{2}|20\d{2})\b", _mpd)
                    if _my:
                        _yi = int(_my.group(1))
                        if (
                            (q_curr == "ct2006" and _yi < 2006)
                            or (q_curr == "ct2018" and _yi < 2020)
                            or ((not q_curr) and _yi < 2006 and ("giao duc" in pub_norm or "giao duc" in _norm(str(meta_res.get("publisher") or ""))))
                        ):
                            meta_res["published_date"] = ""
        except (requests.RequestException, RuntimeError, ValueError, TypeError, KeyError, OSError):
            meta_res = {}
        try:
            ol_res = (f_ol.result() or {}) if f_ol is not None else {}
        except (requests.RequestException, RuntimeError, ValueError, TypeError, KeyError, OSError):
            ol_res = {}

    # So khớp trực quan ảnh bìa với tối đa 3 ứng viên hàng đầu
    if img_bgr is not None and cands:
        top_cands = sorted(cands, key=lambda c: c["title_score"], reverse=True)[:3]
        thumb_urls = [c["thumbnail_url"] for c in top_cands if c.get("thumbnail_url")]
        if thumb_urls:
            def _dl_thumb(u: str) -> tuple[str, bytes]:
                try:
                    r = _safe_http_get(getter, u, headers=hdrs, timeout=0.7, max_redirects=3)
                    if r is not None and int(getattr(r, "status_code", 0) or 0) == 200:
                        content = getattr(r, "content", b"") or b""
                        # Giới hạn kích thước thumbnail tránh tốn RAM/DoS từ URL lạ
                        return u, content[:2_500_000]
                except (requests.RequestException, OSError, ValueError, TypeError, AttributeError, RuntimeError):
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

    _UNRELATED_SGK_PUB_KWS = (
        "vietjack", "loigiaihay", "tkbooks", "megabook", "moonbook",
        "mcbooks", "qbooks", "dan tri", "dai hoc quoc gia", "hong duc",
        "thanh nien", "the gioi", "phu nu", "van hoc", "lao dong",
        "ha noi", "tong hop", "tri thuc",
    )
    _SGK_PUB_WHITELIST = ("giao duc", "nxbgd", "gdvn", "deidco", "su pham", "dai hoc hue")

    sorted_cands = sorted(cands, key=lambda c: c["total_score"], reverse=True)
    best_cand = None
    tiki_detail = {}
    if is_sgk_q:
        for cand in sorted_cands[:3]:
            if cand.get("source") == "tiki.vn" and cand.get("product_id"):
                det = _fetch_tiki_product_detail(cand["product_id"], timeout=1.2, get_fn=get_fn)
                tp_norm = _norm((det or {}).get("publisher") or "")
                if (
                    tp_norm
                    and any(k in tp_norm for k in _UNRELATED_SGK_PUB_KWS)
                    and not any(w in tp_norm for w in _SGK_PUB_WHITELIST)
                ):
                    continue
                best_cand = cand
                tiki_detail = det or {}
                break
            else:
                best_cand = cand
                tiki_detail = {}
                break
    elif sorted_cands:
        best_cand = sorted_cands[0]
        if best_cand.get("source") == "tiki.vn" and best_cand.get("product_id"):
            tiki_detail = _fetch_tiki_product_detail(best_cand["product_id"], timeout=1.2, get_fn=get_fn) or {}

    out: dict = {
        "found": bool(best_cand or (meta_res and meta_res.get("found")) or ol_res),
        "sources": [],
    }
    if not out["found"]:
        if cache is not None and web_cache_key:
            try:
                cache.put(web_cache_key, out, ttl=getattr(cache, "negative_ttl_sec", 900.0))
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                pass
        return out

    # Hợp nhất thông tin từ Tiki Detail -> Meta (PPDVN / Google Books) -> OpenLibrary -> Candidate
    authors_meta = [
        na
        for na in (_normalize_vn_author(str(a or "")) for a in (meta_res.get("authors") or []))
        if na
    ] if meta_res.get("found") else []
    meta_author = authors_meta[0] if authors_meta else ""
    meta_co = ", ".join(authors_meta[1:]) if len(authors_meta) > 1 else ""

    out["title"] = (best_cand.get("matched_title") if best_cand else "") or (meta_res.get("title") if meta_res.get("found") else "") or ol_res.get("title") or eff_title
    out["matched_title"] = best_cand.get("matched_title", "") if best_cand else out["title"]
    raw_author = tiki_detail.get("author") or meta_author or (best_cand.get("author") if best_cand else "") or ol_res.get("author") or ""
    out["author"] = _normalize_vn_author(raw_author, hint_author=q_author)
    raw_co = tiki_detail.get("co_authors") or meta_co or ""
    out["co_authors"] = _normalize_co_authors_str(raw_co, primary_author=out["author"])
    if out["author"] or out["co_authors"]:
        all_aus: list[str] = []
        for x in [out["author"], *out["co_authors"].split(",")]:
            xs = x.strip()
            if xs and xs not in all_aus:
                all_aus.append(xs)
        out["authors"] = all_aus
    out["translator"] = tiki_detail.get("translator") or (meta_res.get("translator") if meta_res.get("found") else "") or ""
    tiki_pub = tiki_detail.get("publisher") or ""
    meta_pub = (meta_res.get("publisher") if meta_res.get("found") else "") or ""
    if best_cand and best_cand.get("source") == "tiki.vn" and best_cand.get("cover_similarity", 0.0) < 0.35 and not _is_vietnamese_text(eff_title) and (meta_pub or ol_res.get("publisher")):
        out["publisher"] = meta_pub or ol_res.get("publisher") or ""
    else:
        out["publisher"] = tiki_pub or meta_pub or ol_res.get("publisher") or ""

    pdate = str((meta_res.get("published_date") if meta_res.get("found") else "") or "")
    m_yr = re.search(r"\b(19\d{2}|20\d{2})\b", pdate)
    cand_yr = tiki_detail.get("publish_year") or (m_yr.group(1) if m_yr else "") or ol_res.get("publish_year") or ""
    if cand_yr and str(cand_yr).isdigit():
        _cy = int(cand_yr)
        if (q_curr == "ct2006" and (_cy < 2006 or _cy >= 2022)) or (q_curr == "ct2018" and _cy < 2020):
            cand_yr = ""
    out["publish_year"] = cand_yr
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
    if cache is not None and web_cache_key:
        try:
            cache.put(web_cache_key, out, ttl=getattr(cache, "positive_ttl_sec", 30.0 * 86400.0))
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            pass
    return out


def _extract_ai_json(raw_txt: str):
    """Phân tích JSON trả về từ Cloud Vision (Gemini/OpenRouter) an toàn."""
    cleaned = re.sub(r"<think>.*?</think>", "", str(raw_txt or ""), flags=re.S).strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.I)
    cleaned = re.sub(r"\s*```$", "", cleaned).strip()
    try:
        parsed = json.loads(cleaned)
        return parsed[0] if isinstance(parsed, list) and parsed else parsed
    except (json.JSONDecodeError, ValueError, TypeError):
        m_js = re.search(r"\{.*\}", cleaned, flags=re.S)
        if m_js:
            try:
                return json.loads(m_js.group(0))
            except (json.JSONDecodeError, ValueError, TypeError):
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
        except (ValueError, TypeError) as e:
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
                "3. Chỉ ghi giá tiền/số trang/ISBN khi nhìn thấy RÕ trên bìa hoặc có từ dữ liệu tra cứu được cung cấp; nếu không có bằng chứng, ĐỂ RỖNG/null (tuyệt đối KHÔNG tự bịa từ trí nhớ). "
                "Nếu bìa ghi ngoại tệ (như '16.95 USD'), ghi vào original_price và quy đổi price_vnd tương ứng.\n"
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
                    resp = _HTTP_SESSION.post(
                        url,
                        headers={"x-goog-api-key": gem_key, "Content-Type": "application/json"},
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
                    if resp.status_code == 200 or resp.status_code not in (429, 500, 502, 503, 504):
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
                    except (ValueError, TypeError):
                        _LOG.debug("Bỏ qua lỗi (%s:1857)", __name__, exc_info=True)
                if ai.get("page_count") and not dossier["page_count"]:
                    try:
                        dossier["page_count"] = int(ai["page_count"])
                    except (ValueError, TypeError):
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
                    except (ValueError, TypeError):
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
        except (requests.RequestException, OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError) as e:
            dbglog.log_debug_error("ERR_BOOK_ENRICH_GEMINI", "Không làm giàu được hồ sơ sách bằng Cloud AI", level="WARNING", err=e)

    return dossier


# ============================ PHÂN LOẠI MODE 3 (GIÁ TIỀN / NXB / THỂ LOẠI / NỘI DUNG) ============================
def extract_price_vnd(text: str):
    """Trích xuất giá tiền VNĐ từ chữ in trên bìa (vd: '86.000đ', '35.000 VNĐ', 'giá 86.000', '120k')."""
    if not text:
        return None
    s = _norm(text)
    # Bắt buộc có hậu tố tiền tệ hoặc từ khóa 'gia' để tránh bắt nhầm số lượng như '10.000 dặm dưới biển'.
    m = re.search(r"gia(?:\s*bia)?\s*[:=]?\s*(\d{1,3}(?:[.,]\d{3})+)\b", s)
    if not m:
        m = re.search(r"(\d{1,3}(?:[.,]\d{3})+)\s*(?:d|đ|vnd|dong)\b", s)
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
            _fx = {"USD": 25500, "EUR": 27500, "GBP": 32000}
            price_vnd = int(raw_p * _fx[cur]) if cur in _fx else int(raw_p)
        except (ValueError, TypeError):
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
        raw_rule_low = f"{name}, {desc}".lower()
        neg_kws = []
        m_neg = re.search(r"\b(?:không phải|không thuộc|ngoại trừ|loại trừ|trừ)\b(.*)$", raw_rule_low)
        if m_neg:
            neg_tail = _norm(m_neg.group(1).strip())
            rule_norm = _norm(raw_rule_low[:m_neg.start()].strip())
            for np_part in re.split(r"[,;•\(\)\n/&+|–-]", neg_tail):
                nc = re.sub(r"^(?:sach|an pham|cac|loai|nhom)\s+(?:cua\s+)?", "", np_part.strip()).strip()
                if len(nc) >= 3 and nc not in stop_words:
                    neg_kws.append(nc)
                    if nc.startswith("nxb "):
                        neg_kws.append(nc[4:].strip())
        else:
            rule_norm = _norm(raw_rule_low)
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
    except (requests.RequestException, OSError, ValueError, TypeError, KeyError, AttributeError):
        return []


_VN_SEARCH_SESSION = requests.Session()
_VN_SEARCH_SESSION.mount("https://", HTTPAdapter(pool_connections=16, pool_maxsize=16))
_VN_SEARCH_SESSION.headers.update({"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"})
_VN_SEARCH_POOL = ThreadPoolExecutor(max_workers=12)


def _shutdown_book_lookup_resources():
    cache = globals().get("_DEFAULT_CACHE")
    if cache is not None:
        try:
            cache.flush()
        except (OSError, RuntimeError, ValueError, TypeError):
            _LOG.debug("Bỏ qua lỗi flush cache khi thoát", exc_info=True)
    try:
        _VN_SEARCH_POOL.shutdown(wait=False, cancel_futures=True)
    except (RuntimeError, OSError):
        _LOG.debug("Bỏ qua lỗi đóng _VN_SEARCH_POOL", exc_info=True)


atexit.register(_shutdown_book_lookup_resources)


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

    for noise in ("giai bai tap", "sach bai tap", "de kiem tra", "danh gia", "bam sat sgk", "on thi", "van mau", "trong tam", "tong hop"):
        if noise in t and noise not in q_title_norm:
            score -= 3.5

    link_n = _norm(sn.get("link") or "")
    brand_txt = f"{comb} {link_n}".strip()
    for brand_kw in _REF_BRAND_KWS:
        if brand_kw in brand_txt and brand_kw not in q_title_norm:
            score -= 5.0

    qs = _extract_subject_set(q_title_norm)
    cs = _extract_subject_set(t)
    if qs and cs and (cs - qs):
        score -= 6.0 * len(cs - qs)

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
    include_ppdvn: bool = True,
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
            cache_key = (
                f"vn_book_search::{_norm(full_q)}::{int(max_results or 5)}"
                f"{'' if include_ppdvn else '::noppdvn'}"
            )
            cached = cache_obj.get(cache_key)
            if isinstance(cached, list):
                return cached
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            cache_obj = None

    budget = max(0.75, float(timeout or 1.25))
    req_to = min(0.95, budget)
    t0 = time.time()

    def _from_tiki() -> list[dict]:
        res: list[dict] = []
        tk_key = f"vn_tiki_snippets::v1::{_norm(full_q)}"
        if cache_obj is not None:
            try:
                cached_tk = cache_obj.get(tk_key)
                if isinstance(cached_tk, list):
                    return list(cached_tk)
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                pass
        try:
            items = _tiki_api_search_raw(
                full_q,
                limit=4,
                timeout=req_to,
                cache=cache_obj,
                default_getter=_VN_SEARCH_SESSION.get,
            )
            for it in items[:4]:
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
        except (requests.RequestException, ValueError, TypeError, KeyError, AttributeError, OSError):
            pass
        if cache_obj is not None:
            try:
                cache_obj.put(tk_key, res, ttl=(86400.0 if res else 600.0))
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                pass
        return res

    def _from_gbooks() -> list[dict]:
        res: list[dict] = []
        gb_key = f"vn_gbooks_snippets::v1::{_norm(full_q)}"
        if cache_obj is not None:
            try:
                cached_gb = cache_obj.get(gb_key)
                if isinstance(cached_gb, list):
                    return list(cached_gb)
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                pass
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
                        except (ValueError, TypeError):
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
        except (requests.RequestException, ValueError, TypeError, KeyError, AttributeError, OSError):
            pass
        if cache_obj is not None:
            try:
                cache_obj.put(gb_key, res, ttl=(7.0 * 86400.0 if res else 600.0))
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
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
        except (requests.RequestException, ValueError, TypeError, KeyError, AttributeError, OSError):
            pass
        return res

    def _from_ppdvn() -> list[dict]:
        res: list[dict] = []
        try:
            pm = lookup_ppdvn(
                t_clean,
                timeout=min(1.5, budget),
                publisher=publisher,
                author=author,
                use_cache=use_cache,
            )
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
        except (requests.RequestException, ValueError, TypeError, KeyError, AttributeError, OSError):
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
    }
    pp_fut = None
    if (is_clearly_vn or publisher) and include_ppdvn:
        pp_fut = _VN_SEARCH_POOL.submit(_from_ppdvn)
        pending.add(pp_fut)
    if not is_clearly_vn:
        pending.add(_VN_SEARCH_POOL.submit(_from_openlibrary))
    pp_deadline = min(budget - 0.05, 1.15)
    try:
        while pending:
            elapsed = time.time() - t0
            rem = budget - elapsed
            wait_for_ppdvn = (
                pp_fut is not None
                and pp_fut in pending
                and elapsed < pp_deadline
            )
            if rem <= 0.02 or (elapsed >= 0.25 and len(raw_results) >= 2 and not wait_for_ppdvn):
                break
            wait_to = (
                min(rem, max(0.01, pp_deadline - elapsed))
                if (len(raw_results) >= 2 and wait_for_ppdvn)
                else rem
            )
            done, pending = wait(pending, timeout=wait_to, return_when=FIRST_COMPLETED)
            if not done:
                break
            for fut in done:
                try:
                    raw_results.extend(fut.result() or [])
                except (requests.RequestException, RuntimeError, ValueError, TypeError, KeyError, AttributeError, OSError):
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
        except (requests.RequestException, ValueError, TypeError, KeyError, AttributeError, IndexError):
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
        except (requests.RequestException, ValueError, TypeError, KeyError, AttributeError, OSError):
            pass

    if use_cache and cache_obj is not None and cache_key:
        try:
            # Cache cả kết quả rỗng (negative cache) để tránh gọi lại mạng liên tục khi không tìm thấy
            cache_obj.put(cache_key, top_n, ttl=(30.0 * 86400.0 if top_n else 300.0))
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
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

