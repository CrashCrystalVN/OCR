#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
firebase_sync.py - Đồng bộ cơ sở dữ liệu Thư viện Số BookSort AI (SQLite WAL)
lên Firebase Cloud (Dự án: ocr-book-15529):
  1. Firebase Hosting (https://ocr-book-15529.web.app):
     - Xuất bản Cổng Thư Viện Công Khai cho Học sinh & Bạn đọc kèm ảnh bìa sách và dữ liệu catalog_snapshot.json.
     - Hỗ trợ tìm kiếm chịu lỗi chính tả (fuzzy search) hoàn toàn trên trình duyệt khi mở qua Internet.
  2. Cloud Firestore (khi đã bật Firestore trên Console):
     - Đồng bộ các collection: public_catalog, library_meta (summary + inventory), books, scans, loans, learned_patterns.
     - Kèm quy tắc bảo mật firestore.rules (công khai chỉ đọc cho public_catalog, khóa tuyệt đối dữ liệu cá nhân loans/scans).
"""

import base64
import json
import os
import re
import shutil
import sqlite3
import subprocess
import threading
import time
import urllib.parse

import requests

from booksort.library import db as ldb
import logging

_LOG = logging.getLogger(__name__)

from booksort.core.paths import project_root as _project_root
CODE_DIR = _project_root()
BASE_DIR = os.environ.get("BOOKSORT_DATA_DIR") or CODE_DIR
DEFAULT_PROJECT_ID = "ocr-book-15529"
JUDGE_SITE_ID = "sachai"
HOSTING_DIR = os.path.join(BASE_DIR, "firebase_hosting")
JUDGE_HOSTING_DIR = os.path.join(BASE_DIR, "firebase_hosting_judge")
HOSTING_URL = f"https://{DEFAULT_PROJECT_ID}.web.app"
JUDGE_HOSTING_URL = f"https://{JUDGE_SITE_ID}.web.app"

FIREBASE_WEB_CONFIG = {
    "projectId": "ocr-book-15529",
    "appId": "1:972156808204:web:b5d4cd469acc2664d65229",
    "storageBucket": "ocr-book-15529.firebasestorage.app",
    "authDomain": "ocr-book-15529.firebaseapp.com",
    "messagingSenderId": "972156808204",
}

CLOUD_SHIM_SCRIPT = r"""
<script>
// Cloud Mode Adapter cho Firebase Hosting (https://ocr-book-15529.web.app)
// Khi chạy trên Firebase Hosting (không có Flask local), tự chuyển /api/public/catalog và /api/public/suggest
// sang đọc dữ liệu đồng bộ từ catalog_snapshot.json với tìm kiếm mờ (chịu lỗi chính tả) trực tiếp trên trình duyệt.
(function() {
  const isLocalFlask = (location.hostname === '127.0.0.1' || location.hostname === 'localhost') && location.port === '8080';
  if (isLocalFlask) return;

  let SNAPSHOT = null;
  async function getSnapshot() {
    if (!SNAPSHOT) {
      const r = await fetch('./catalog_snapshot.json?t=' + Date.now(), {cache: 'no-store'});
      SNAPSHOT = await r.json();
    }
    return SNAPSHOT;
  }
  function norm(s) {
    return String(s || '').toLowerCase().replace(/đ/g, 'd')
      .normalize('NFD').replace(/[\u0300-\u036f]/g, '')
      .replace(/[^a-z0-9\s]/g, ' ').replace(/\s+/g, ' ').trim();
  }
  function sim(a, b) {
    if (!a || !b) return 0;
    if (a === b) return 1;
    if (b.includes(a)) return 0.95;
    const m = a.length, n = b.length;
    const dp = Array.from({length: m + 1}, () => new Array(n + 1).fill(0));
    for (let i = 0; i <= m; i++) dp[i][0] = i;
    for (let j = 0; j <= n; j++) dp[0][j] = j;
    for (let i = 1; i <= m; i++) {
      for (let j = 1; j <= n; j++) {
        dp[i][j] = Math.min(dp[i-1][j]+1, dp[i][j-1]+1, dp[i-1][j-1]+(a[i-1]===b[j-1]?0:1));
      }
    }
    return 1 - dp[m][n] / Math.max(m, n);
  }
  function fuzzyScore(q, target) {
    const qn = norm(q), tn = norm(target);
    if (!qn || !tn) return 0;
    if (tn.includes(qn)) return 0.95;
    const qts = qn.split(' ').filter(t => t.length >= 2);
    const tts = tn.split(' ').filter(t => t.length >= 2);
    if (!qts.length || !tts.length) return sim(qn, tn);
    let sum = 0;
    for (const qt of qts) {
      let best = 0;
      for (const tt of tts) {
        if (tt === qt) { best = 1; break; }
        if (tt.includes(qt) || qt.includes(tt)) best = Math.max(best, 0.88);
        else best = Math.max(best, sim(qt, tt));
      }
      sum += best;
    }
    return (sum / qts.length) * 0.92;
  }

  const origFetch = window.fetch.bind(window);
  window.fetch = async function(url, opts) {
    const u = String(url || '');
    if (u.startsWith('/api/public/catalog')) {
      const snap = await getSnapshot();
      const qs = new URLSearchParams(u.split('?')[1] || '');
      const q = (qs.get('q') || '').trim();
      const subj = qs.get('subject') || '';
      const grade = qs.get('grade') || '';
      const avail = qs.get('available') === '1';
      const qn = norm(q);
      const scored = [];
      const sugs = [];
      for (const it of (snap.items || [])) {
        if (subj && it.subject !== subj) continue;
        if (grade && String(it.grade) !== String(grade)) continue;
        if (avail && it.available_copies <= 0) continue;
        if (qn) {
          const core = `${it.title} ${it.subtitle||''} ${it.author} ${it.publisher} ${it.isbn||''} ${it.subject}`;
          const sc = qn.length <= 5 ? fuzzyScore(qn, core) : Math.max(fuzzyScore(qn, core), fuzzyScore(qn, core + ' ' + (it.summary||'')) * 0.9);
          const thr = qn.length <= 5 ? 0.62 : 0.56;
          if (sc >= thr) scored.push([sc, it]);
          else if (sc >= 0.44) sugs.push([sc, it.title]);
        } else {
          scored.push([1, it]);
        }
      }
      scored.sort((a, b) => b[0] - a[0]);
      const items = scored.map(x => x[1]);
      return new Response(JSON.stringify({
        updated_at: snap.updated_at,
        stats: snap.stats,
        items,
        suggestions: sugs.sort((a,b)=>b[0]-a[0]).map(x=>x[1]).slice(0,5),
        inventory: snap.inventory || [],
      }), {status: 200, headers: {'Content-Type': 'application/json'}});
    }
    if (u.startsWith('/api/public/suggest')) {
      const snap = await getSnapshot();
      const qs = new URLSearchParams(u.split('?')[1] || '');
      const q = (qs.get('q') || '').trim();
      const ranked = [];
      for (const it of (snap.items || [])) {
        const sc = fuzzyScore(q, `${it.title} ${it.author} ${it.publisher}`);
        if (sc >= 0.55) ranked.push([sc, {title: it.title, author: it.author, publisher: it.publisher, available_copies: it.available_copies}]);
      }
      ranked.sort((a, b) => b[0] - a[0]);
      return new Response(JSON.stringify({items: ranked.slice(0, 6).map(x => x[1])}), {status: 200, headers: {'Content-Type': 'application/json'}});
    }
    return origFetch(url, opts);
  };

  // Trên bản Firebase Public Cloud, Cổng Thủ thư chỉ hoạt động tại máy chủ nội bộ
  document.addEventListener('DOMContentLoaded', () => {
    const adminBtn = document.querySelector('a[href="/admin"]');
    if (adminBtn) {
      adminBtn.textContent = 'Cổng Thủ thư (Chỉ nội bộ)';
      adminBtn.href = '#';
      adminBtn.onclick = (ev) => {
        ev.preventDefault();
        alert('Cổng Thủ thư chỉ mở nội bộ tại http://127.0.0.1:8080/admin trên máy chủ băng tải.');
      };
    }
  });
})();
</script>
"""

ADMIN_CLOUD_SHIM_SCRIPT = r"""
<script>
// Cloud Mode Adapter cho Cổng Thủ Thư / Quản Trị trên Firebase Hosting (https://ocr-book-15529.web.app/admin)
// Hiển thị đầy đủ cả 7 mục (Tổng quan, Nhật ký quét + Hồ sơ sách, Đầu sách, Kiểm kê, Mượn–Trả, 100 Ảnh thật, Quản trị DB).
// Các thao tác ghi/điều khiển phần cứng (chụp camera băng tải, lưu DB, sao lưu .db) sẽ hướng dẫn thực hiện tại máy chủ băng tải nội bộ.
(function() {
  const isLocalFlask = (location.hostname === '127.0.0.1' || location.hostname === 'localhost') && location.port === '8080';
  if (isLocalFlask) return;

  let ADMIN_SNAP = null;
  async function getSnap() {
    if (!ADMIN_SNAP) {
      const r = await fetch('/admin_snapshot.json?t=' + Date.now(), {cache: 'no-store'});
      ADMIN_SNAP = await r.json();
    }
    return ADMIN_SNAP;
  }
  function jsonResp(obj, status = 200) {
    return new Response(JSON.stringify(obj), {status, headers: {'Content-Type': 'application/json'}});
  }
  function paginateList(list, qs) {
    const perPage = Math.max(1, Math.min(200, Number(qs.get('per_page')) || 200));
    const pages = Math.max(1, Math.ceil(list.length / perPage));
    const page = Math.max(1, Math.min(pages, Number(qs.get('page')) || 1));
    return {items: list.slice((page - 1) * perPage, page * perPage), total: list.length, page, per_page: perPage, pages};
  }

  const origFetch = window.fetch.bind(window);
  window.fetch = async function(url, opts = {}) {
    const u = String(url || '');
    const method = String((opts && opts.method) || 'GET').toUpperCase();
    if (!u.startsWith('/api/')) return origFetch(url, opts);

    if (method !== 'GET') {
      return jsonResp({
        ok: false,
        error: 'Bản Thủ thư trên Firebase Cloud đang ở chế độ Giám sát từ xa (Chỉ đọc). Để thêm/sửa/xóa sách, lập phiếu mượn hoặc chụp camera băng tải, hãy thao tác tại máy chủ băng tải nội bộ (http://127.0.0.1:8080/admin) rồi bấm "Đồng bộ Firebase".'
      }, 400);
    }

    const snap = await getSnap();
    if (u.startsWith('/api/health')) return jsonResp(snap.dashboard.health);
    if (u.startsWith('/api/dashboard')) return jsonResp(snap.dashboard);
    if (u.startsWith('/api/db/schema')) return jsonResp(snap.schema);
    if (u.startsWith('/api/learned')) return jsonResp({items: snap.learned || []});
    if (u.startsWith('/api/events')) return jsonResp({items: snap.events || []});
    if (u.startsWith('/api/inventory')) return jsonResp({items: snap.dashboard.inventory || []});
    if (u.startsWith('/api/loans/available-items')) return jsonResp({items: snap.lendable || []});
    if (u.startsWith('/api/loans')) return jsonResp({items: snap.loans || []});

    const scanMatch = u.match(/^\/api\/scans\/(\d+)/);
    if (scanMatch) {
      const id = Number(scanMatch[1]);
      const found = (snap.scans || []).find(s => s.id === id);
      return found ? jsonResp({ok: true, item: found}) : jsonResp({ok: false, error: 'Không tìm thấy lượt quét'}, 404);
    }
    if (u.startsWith('/api/scans')) {
      const qs = new URLSearchParams(u.split('?')[1] || '');
      const q = (qs.get('q') || '').toLowerCase().trim();
      const bin = qs.get('bin') || '';
      const list = (snap.scans || []).filter(s => {
        if (bin && s.bin !== bin) return false;
        if (q && !(String(s.ocr_text||'').toLowerCase().includes(q) || String((s.metadata&&s.metadata.title)||'').toLowerCase().includes(q))) return false;
        return true;
      });
      return jsonResp(paginateList(list, qs));
    }

    const bookMatch = u.match(/^\/api\/books\/(\d+)/);
    if (bookMatch) {
      const id = Number(bookMatch[1]);
      const found = (snap.books || []).find(b => b.id === id);
      return found ? jsonResp({ok: true, item: found}) : jsonResp({ok: false, error: 'Không tìm thấy đầu sách'}, 404);
    }
    if (u.startsWith('/api/books')) {
      const qs = new URLSearchParams(u.split('?')[1] || '');
      const q = (qs.get('q') || '').toLowerCase().trim();
      const grade = qs.get('grade') || '';
      const bin = qs.get('bin') || '';
      const list = (snap.books || []).filter(b => {
        if (grade && String(b.grade) !== grade) return false;
        if (bin && b.default_bin !== bin) return false;
        if (q && !(String(b.title||'').toLowerCase().includes(q) || String(b.author||'').toLowerCase().includes(q) || String(b.publisher||'').toLowerCase().includes(q))) return false;
        return true;
      });
      return jsonResp(paginateList(list, qs));
    }
    return origFetch(url, opts);
  };

  document.addEventListener('DOMContentLoaded', () => {
    const syncBtn = document.getElementById('btn-fb-sync');
    if (syncBtn) {
      syncBtn.textContent = 'Firebase Cloud (Chỉ xem)';
      syncBtn.className = 'btn btn-sm';
      syncBtn.onclick = () => alert('Bạn đang xem Bản Thủ thư đồng bộ trên Firebase Cloud (https://ocr-book-15529.web.app/admin).\n\nĐể thêm/sửa sách, lập phiếu mượn hoặc quét camera băng tải, hãy mở http://127.0.0.1:8080/admin trên máy tính kết nối băng tải rồi bấm "Đồng bộ Firebase".');
    }
  });
})();
</script>
"""

JUDGE_CLOUD_SHIM_SCRIPT = r"""
<script>
// Cloud Mode Adapter cho Màn hình Ban Giám Khảo trên Firebase Hosting (https://sachai.web.app)
// Đọc trực tiếp từ Cloud Firestore (library_meta/judge_live — chỉ đọc công khai), tự dự phòng judge_snapshot.json nếu cần.
(function() {
  const isLocalFlask = (location.hostname === '127.0.0.1' || location.hostname === 'localhost') && location.port === '8080';
  if (isLocalFlask) return;

  const FIRESTORE_DOC_URL = 'https://firestore.googleapis.com/v1/projects/ocr-book-15529/databases/(default)/documents/library_meta/judge_live';
  const SNAPSHOT_URL = './judge_snapshot.json';

  const origFetch = window.fetch.bind(window);
  window.fetch = async function(url, opts) {
    const u = String(url || '');
    if (u.startsWith('/api/judge/live')) {
      try {
        const rf = await origFetch(FIRESTORE_DOC_URL, { cache: 'no-store' });
        if (rf.ok) {
          const doc = await rf.json();
          const rawJson = doc && doc.fields && doc.fields.payload_json && doc.fields.payload_json.stringValue;
          if (rawJson) {
            JSON.parse(rawJson);
            return new Response(rawJson, { status: 200, headers: { 'Content-Type': 'application/json' } });
          }
        }
      } catch (_errFs) {
        // Bỏ qua để chuyển sang bản chụp tĩnh dự phòng
      }
      const rs = await origFetch(`${SNAPSHOT_URL}?t=${Date.now()}`, { cache: 'no-store' });
      if (!rs.ok) throw new Error(`HTTP ${rs.status}`);
      const snapTxt = await rs.text();
      return new Response(snapTxt, { status: 200, headers: { 'Content-Type': 'application/json' } });
    }
    return origFetch(url, opts);
  };
})();
</script>
"""


_CLI_REFRESH_LOCK = threading.Lock()
_LAST_CLI_REFRESH_MONO = 0.0
_LIVE_PUSH_LOCK = threading.Lock()
_LIVE_PUSH_PENDING = False
_LIVE_PUSH_ACTIVE = False
_LIVE_PUSH_LAST_MONO = 0.0
_LIVE_PUSH_TARGET_ARGS = None


def _mask_borrower_name(name: str) -> str:
    """Che tên người mượn theo dạng giữ chữ cái đầu các từ và che tên cuối bằng ***."""
    clean = str(name or "").strip()
    if not clean:
        return ""
    parts = clean.split()
    if len(parts) >= 2:
        mid = ". ".join(p[0] for p in parts[1:-1]) + ". " if len(parts) > 2 else ""
        return f"{parts[0]} {mid}{parts[-1][0]}***"
    return clean[0] + "***"


def _mask_loan_pii(loan: dict) -> dict:
    """Che/loại bỏ PII người mượn trước khi đưa lên Firestore hoặc admin snapshot.

    Dùng chung cho mọi đường xuất cloud để tránh hai helper che lệch nhau.
    """
    out = dict(loan or {})
    name = str(out.get("borrower_name") or "").strip()
    if name:
        out["borrower_name"] = _mask_borrower_name(name)
    for key in ("borrower_code", "borrower_class", "borrower_phone", "borrower_email", "borrower_rfid_uid"):
        if out.get(key):
            out[key] = "***"
    # Không đẩy ghi chú tự do / đường dẫn ảnh chân dung lên cloud.
    if "notes" in out:
        out["notes"] = ""
    for key in ("borrow_image", "return_image", "compare_image"):
        if key in out:
            out[key] = ""
    return out


_EVENT_PII_NAME_KEYS = {"borrower", "borrower_name", "student_name"}
_EVENT_PII_SECRET_KEYS = {
    "uid", "rfid_uid", "borrower_rfid_uid", "student_id",
    "phone", "borrower_phone", "borrower_code", "borrower_class", "borrower_email",
}


def _mask_details_obj(obj, sensitive_vals: list[str]):
    if isinstance(obj, dict):
        masked = {}
        for k, v in obj.items():
            kl = str(k).strip().lower()
            if kl in _EVENT_PII_NAME_KEYS:
                sval = str(v or "").strip()
                if sval:
                    sensitive_vals.append(sval)
                masked[k] = _mask_borrower_name(sval) if sval else ""
            elif kl in _EVENT_PII_SECRET_KEYS:
                sval = str(v or "").strip()
                if sval:
                    sensitive_vals.append(sval)
                masked[k] = "***" if sval else ""
            else:
                masked[k] = _mask_details_obj(v, sensitive_vals)
        return masked
    if isinstance(obj, list):
        return [_mask_details_obj(x, sensitive_vals) for x in obj]
    return obj


def _mask_event_pii(ev: dict) -> dict:
    """Che PII/UID trong message và details_json của nhật ký sự kiện khi xuất admin_snapshot."""
    out = dict(ev or {})
    code = str(out.get("code") or "").strip().upper()
    msg = str(out.get("message") or "")
    sensitive_vals: list[str] = []

    raw_dj = out.get("details_json")
    if isinstance(raw_dj, dict):
        out["details_json"] = json.dumps(_mask_details_obj(raw_dj, sensitive_vals), ensure_ascii=False)
    elif isinstance(raw_dj, str) and raw_dj.strip():
        try:
            parsed_dj = json.loads(raw_dj)
            out["details_json"] = json.dumps(_mask_details_obj(parsed_dj, sensitive_vals), ensure_ascii=False)
        except (json.JSONDecodeError, TypeError, ValueError):
            out["details_json"] = "{}"

    if isinstance(out.get("details"), dict):
        out["details"] = _mask_details_obj(out["details"], sensitive_vals)

    if code == "LOAN_CREATED" or "Cho mượn " in msg:
        for sep in ("→", "->"):
            if sep in msg:
                prefix, borrower = msg.rsplit(sep, 1)
                masked = _mask_borrower_name(borrower)
                msg = f"{prefix}{sep} {masked}" if masked else f"{prefix}{sep} ***"
                break

    msg = re.sub(r"(?i)\b(UID\s*[:=]\s*)[A-Za-z0-9:_-]+", r"\1***", msg)
    msg = re.sub(r"(?i)\b(RFID(?:\s+UID)?\s*[:=]\s*)[A-Za-z0-9:_-]+", r"\1***", msg)
    for sval in sorted({v for v in sensitive_vals if len(v) >= 3}, key=len, reverse=True):
        msg = re.sub(re.escape(sval), "***", msg, flags=re.IGNORECASE)
    if code in ("RFID_TAP", "RFID_SCAN"):
        msg = re.sub(r"\b(?:[0-9A-Fa-f]{2}[:-]){3,}[0-9A-Fa-f]{2}\b", "***", msg)
        msg = re.sub(r"\b[0-9A-Fa-f]{6,24}\b", "***", msg)

    out["message"] = msg
    return out


def _list_all_pages(fetch_page, page_size: int = 200, max_pages: int = 1000) -> list:
    """Gom toàn bộ các trang kết quả phân trang từ LibraryDB."""
    items = []
    page = 1
    while page <= max_pages:
        res = fetch_page(page) or {}
        chunk = res.get("items") or []
        items.extend(chunk)
        if not chunk:
            break
        raw_pages = res.get("pages")
        if raw_pages is not None:
            try:
                if page >= int(raw_pages):
                    break
                page += 1
                continue
            except (TypeError, ValueError):
                pass
        raw_per_page = res.get("per_page")
        try:
            eff_per_page = int(raw_per_page) if raw_per_page is not None else int(page_size)
        except (TypeError, ValueError):
            eff_per_page = int(page_size)
        if eff_per_page > 0 and len(chunk) < eff_per_page:
            break
        page += 1
    return items


def _to_firestore_value(v):
    """Chuyển đổi giá trị Python sang định dạng Value của Cloud Firestore REST API v1."""
    if v is None:
        return {"nullValue": None}
    if isinstance(v, bool):
        return {"booleanValue": v}
    if isinstance(v, int):
        return {"integerValue": str(v)}
    if isinstance(v, float):
        return {"doubleValue": v}
    if isinstance(v, str):
        return {"stringValue": v}
    if isinstance(v, list):
        return {"arrayValue": {"values": [_to_firestore_value(x) for x in v]}}
    if isinstance(v, dict):
        return {"mapValue": {"fields": {str(k): _to_firestore_value(val) for k, val in v.items()}}}
    return {"stringValue": str(v)}


def _read_cached_cli_token() -> str:
    cfg_path = os.path.join(os.path.expanduser("~"), ".config", "configstore", "firebase-tools.json")
    if not os.path.isfile(cfg_path):
        return ""
    try:
        with open(cfg_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        tokens = data.get("tokens") or {}
        if tokens.get("access_token") and float(tokens.get("expires_at", 0)) > (time.time() * 1000 + 60000):
            return str(tokens["access_token"])
        # Thử tìm token còn hạn trong additionalAccounts (tài khoản phụ Firebase CLI)
        for acc in data.get("additionalAccounts") or []:
            t = acc.get("tokens") or {}
            if t.get("access_token") and float(t.get("expires_at", 0)) > (time.time() * 1000 + 60000):
                return str(t["access_token"])
    except (OSError, json.JSONDecodeError, ValueError, TypeError, AttributeError):
        _LOG.debug("Bỏ qua lỗi (%s:349)", __name__, exc_info=True)
    return ""


def _get_firebase_cli_access_token(
    project_id: str = DEFAULT_PROJECT_ID,
    allow_cli_refresh: bool = False,
    force_refresh: bool = False,
) -> str:
    """Đọc OAuth access token từ Firebase CLI configstore; tự làm mới qua CLI nếu được phép."""
    global _LAST_CLI_REFRESH_MONO
    if not force_refresh:
        tok = _read_cached_cli_token()
        if tok:
            return tok
    if not allow_cli_refresh or os.environ.get("BOOKSORT_DISABLE_CLOUD_LIVE_PUSH") == "1":
        return ""
    pid = str(project_id or DEFAULT_PROJECT_ID).strip()
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{4,30}", pid):
        return ""
    with _CLI_REFRESH_LOCK:
        if not force_refresh:
            tok = _read_cached_cli_token()
            if tok:
                return tok
        now_m = time.monotonic()
        if (now_m - _LAST_CLI_REFRESH_MONO) < 120.0:
            return _read_cached_cli_token()
        _LAST_CLI_REFRESH_MONO = now_m
        npx_bin = shutil.which("npx.cmd") or shutil.which("npx") or "npx"
        try:
            subprocess.run(
                [npx_bin, "-y", "firebase-tools@latest", "hosting:sites:list", "--project", pid],
                cwd=BASE_DIR,
                capture_output=True,
                text=True,
                timeout=25,
                shell=False,
            )
        except (OSError, subprocess.SubprocessError):
            _LOG.debug("Bỏ qua lỗi (%s:389)", __name__, exc_info=True)
    return _read_cached_cli_token()


def _encode_jpeg_data_url(abs_path: str, max_dim: int = 360, quality: int = 66) -> str:
    """Nén ảnh bìa sách thành chuỗi JPEG base64 gọn nhẹ để đồng bộ trực tiếp lên Cloud Firestore."""
    if not abs_path or not os.path.isfile(abs_path):
        return ""
    try:
        import cv2
        import numpy as np
    except ImportError:
        return ""
    try:
        with open(abs_path, "rb") as f:
            raw = np.frombuffer(f.read(), dtype=np.uint8)
        img = cv2.imdecode(raw, cv2.IMREAD_COLOR)
        if img is None or img.size == 0:
            return ""
        h, w = img.shape[:2]
        m_dim = max(h, w)
        if m_dim > max_dim:
            scale = float(max_dim) / float(m_dim)
            img = cv2.resize(
                img,
                (max(1, int(round(w * scale))), max(1, int(round(h * scale)))),
                interpolation=cv2.INTER_AREA,
            )
        ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
        if not ok:
            return ""
        return "data:image/jpeg;base64," + base64.b64encode(buf.tobytes()).decode("ascii")
    except (cv2.error, OSError, ValueError, TypeError):
        return ""


def _resolve_local_scan_file(db: ldb.LibraryDB, img_url: str) -> str:
    u = str(img_url or "").strip()
    if not u.startswith("/scans/"):
        return ""
    fname = urllib.parse.unquote(os.path.basename(u))
    if not fname:
        return ""
    return db._resolve_scan_image_abs(os.path.join("scans", fname)) or ""


def build_cloud_judge_payload(db: ldb.LibraryDB = None, embed_images: bool = True) -> dict:
    """Tạo payload chỉ đọc cho Màn hình Ban Giám Khảo trên Cloud (kèm thumbnail gọn nhẹ, 0 PII/key)."""
    from booksort.web import server_app as dash

    db = db or ldb.get_db()
    payload = dash.build_judge_live_payload(db)
    raw_scans = list(payload.get("recent_scans") or [])[:15]

    latest_raw = payload.get("latest_scan")
    latest_out = dict(latest_raw) if isinstance(latest_raw, dict) else None
    if latest_out is not None:
        lu = str(latest_out.get("image_url") or "")
        if lu.startswith("/scans/"):
            if embed_images:
                abs_p = _resolve_local_scan_file(db, lu)
                latest_out["image_url"] = _encode_jpeg_data_url(abs_p, max_dim=360, quality=66)
            else:
                latest_out["image_url"] = ""

    scans_out = []
    for idx, raw_it in enumerate(raw_scans):
        it = dict(raw_it)
        iu = str(it.get("image_url") or "")
        if iu.startswith("/scans/"):
            if embed_images and idx < 6:
                abs_p = _resolve_local_scan_file(db, iu)
                it["image_url"] = _encode_jpeg_data_url(abs_p, max_dim=110, quality=52)
            else:
                it["image_url"] = ""
        scans_out.append(it)

    payload["latest_scan"] = latest_out
    payload["recent_scans"] = scans_out
    payload["cloud_mode"] = True
    payload["hosting_url"] = JUDGE_HOSTING_URL
    return payload


_TEMPLATE_INCLUDE_RE = re.compile(r'\{%\s*include\s+["\']([^"\']+)["\']\s*%\}')


def _inline_template_includes(html_txt: str) -> str:
    """Nhúng include tĩnh cho bản xuất Firebase Hosting (chỉ nạp file trực tiếp trong web_templates/)."""
    if not html_txt or "{%" not in html_txt:
        return html_txt
    tmpl_dir = os.path.realpath(os.path.join(CODE_DIR, "web_templates"))

    def _repl(match: re.Match) -> str:
        raw_name = (match.group(1) or "").strip()
        if not raw_name or "/" in raw_name or "\\" in raw_name or ".." in raw_name:
            return match.group(0)
        if os.path.basename(raw_name) != raw_name:
            return match.group(0)
        p_inc = os.path.realpath(os.path.join(tmpl_dir, raw_name))
        if os.path.dirname(p_inc) != tmpl_dir or not os.path.isfile(p_inc):
            return match.group(0)
        try:
            with open(p_inc, "r", encoding="utf-8") as fh:
                return fh.read().strip()
        except OSError:
            return match.group(0)

    return _TEMPLATE_INCLUDE_RE.sub(_repl, html_txt)


def export_hosting_bundle(db: ldb.LibraryDB = None, out_dir: str = HOSTING_DIR, include_admin: bool = False) -> dict:
    """Xuất bản gói Web Public + catalog_snapshot.json + ảnh bìa sách để đẩy lên Firebase Hosting (mặc định không xuất admin_snapshot công khai)."""
    db = db or ldb.get_db()
    os.makedirs(out_dir, exist_ok=True)
    scans_out = os.path.join(out_dir, "scans")
    os.makedirs(scans_out, exist_ok=True)

    cat = db.get_public_catalog()
    copied_images = 0
    for it in cat["items"]:
        img_rel = it.get("cover_image") or ""
        img_name = os.path.basename(img_rel)
        src_abs = db._resolve_scan_image_abs(img_rel) if img_rel else ""
        if src_abs and img_name:
            dst_abs = os.path.join(scans_out, img_name)
            try:
                shutil.copy2(src_abs, dst_abs)
                it["image_url"] = f"./scans/{urllib.parse.quote(img_name)}"
                copied_images += 1
            except (OSError, shutil.Error):
                it["image_url"] = ""
        else:
            it["image_url"] = ""

    cat["firebase_project"] = DEFAULT_PROJECT_ID
    cat["synced_at"] = ldb.now_str()

    snap_path = os.path.join(out_dir, "catalog_snapshot.json")
    with open(snap_path, "w", encoding="utf-8") as f:
        json.dump(cat, f, ensure_ascii=False, indent=2)

    # Tạo index.html từ web_templates/public.html kèm Cloud Mode Adapter
    src_html_path = os.path.join(CODE_DIR, "web_templates", "public.html")
    with open(src_html_path, "r", encoding="utf-8") as f:
        html_txt = f.read()
    if "<head>" in html_txt:
        html_txt = html_txt.replace("<head>", "<head>\n" + CLOUD_SHIM_SCRIPT, 1)
    else:
        html_txt = CLOUD_SHIM_SCRIPT + html_txt

    html_txt = _inline_template_includes(html_txt)
    with open(os.path.join(out_dir, "index.html"), "w", encoding="utf-8") as f:
        f.write(html_txt)

    admin_snap_path = os.path.join(out_dir, "admin_snapshot.json")
    admin_dir = os.path.join(out_dir, "admin")
    scans_exported = 0
    if not include_admin:
        if os.path.isfile(admin_snap_path):
            try:
                os.remove(admin_snap_path)
            except OSError:
                _LOG.debug("Bỏ qua lỗi (%s:522)", __name__, exc_info=True)
        if os.path.isdir(admin_dir):
            shutil.rmtree(admin_dir, ignore_errors=True)
    else:
        # Chỉ xuất Bản Thủ thư (/admin) + admin_snapshot.json khi được yêu cầu tường minh
        from booksort.web import server_app as dash
        os.makedirs(admin_dir, exist_ok=True)

        dash_payload = dash.build_dashboard_payload(db)
        if isinstance(dash_payload, dict) and isinstance(dash_payload.get("events"), list):
            dash_payload["events"] = [_mask_event_pii(ev) for ev in dash_payload["events"]]
        scans_all = _list_all_pages(lambda p: db.list_scans(page=p, per_page=200))
        scans_exported = len(scans_all)
        for s in scans_all:
            try:
                s["metadata"] = json.loads(s.get("metadata_json") or "{}")
            except (json.JSONDecodeError, TypeError, ValueError):
                s["metadata"] = {}
            c = float(s.get("ocr_conf") or 0.0)
            s["ocr_conf_pct"] = round(c * 100, 1) if c <= 1.0 else round(c, 1)
            img_name = os.path.basename(s.get("image_path") or "")
            src_abs = db._resolve_scan_image_abs(s.get("image_path") or "") if img_name else ""
            if src_abs and img_name:
                try:
                    shutil.copy2(src_abs, os.path.join(scans_out, img_name))
                    s["image_url"] = f"/scans/{urllib.parse.quote(img_name)}"
                except (OSError, shutil.Error):
                    s["image_url"] = ""
            else:
                s["image_url"] = ""

        books_all = _list_all_pages(lambda p: db.list_books(per_page=200, page=p))
        for b in books_all:
            img_name = os.path.basename(b.get("cover_image") or "")
            src_abs = db._resolve_scan_image_abs(b.get("cover_image") or "") if img_name else ""
            if src_abs and img_name:
                try:
                    shutil.copy2(src_abs, os.path.join(scans_out, img_name))
                    b["image_url"] = f"/scans/{urllib.parse.quote(img_name)}"
                except (OSError, shutil.Error):
                    b["image_url"] = ""
            else:
                b["image_url"] = ""

        loans_all = [_mask_loan_pii(l) for l in db.list_loans(limit=None)]
        for l in loans_all:
            for col, url_k in (("borrow_image", "borrow_image_url"), ("return_image", "return_image_url"), ("compare_image", "compare_image_url")):
                img_name = os.path.basename(l.get(col) or "")
                src_abs = db._resolve_scan_image_abs(l.get(col) or "") if img_name else ""
                if src_abs and img_name:
                    try:
                        shutil.copy2(src_abs, os.path.join(scans_out, img_name))
                        l[url_k] = f"/scans/{urllib.parse.quote(img_name)}"
                    except (OSError, shutil.Error):
                        l[url_k] = ""
                else:
                    l[url_k] = ""

        admin_snap = {
            "firebase_project": DEFAULT_PROJECT_ID,
            "synced_at": cat["synced_at"],
            "dashboard": dash_payload,
            "scans": scans_all,
            "books": books_all,
            "loans": loans_all,
            "lendable": db.list_lendable_items(),
            "learned": db.list_learned(),
            "events": [_mask_event_pii(ev) for ev in db.list_events(limit=120)],
            "schema": db.get_schema_info(),
        }
        with open(admin_snap_path, "w", encoding="utf-8") as f:
            json.dump(admin_snap, f, ensure_ascii=False, indent=2)

        src_admin_path = os.path.join(CODE_DIR, "web_templates", "index.html")
        with open(src_admin_path, "r", encoding="utf-8") as f:
            admin_html = f.read()
        if "<head>" in admin_html:
            admin_html = admin_html.replace("<head>", "<head>\n" + ADMIN_CLOUD_SHIM_SCRIPT, 1)
        else:
            admin_html = ADMIN_CLOUD_SHIM_SCRIPT + admin_html
        admin_html = _inline_template_includes(admin_html)
        admin_html = admin_html.replace(
            "{% if ui_mode is defined and ui_mode == 'classic' %}classic{% else %}refined{% endif %}",
            "refined",
        )
        with open(os.path.join(admin_dir, "index.html"), "w", encoding="utf-8") as f:
            f.write(admin_html)

    return {
        "ok": True,
        "out_dir": out_dir,
        "titles_exported": len(cat["items"]),
        "scans_exported": scans_exported,
        "images_copied": copied_images,
        "synced_at": cat["synced_at"],
    }


def sync_to_firestore(db: ldb.LibraryDB = None, project_id: str = DEFAULT_PROJECT_ID) -> dict:
    """
    Đồng bộ dữ liệu lên Cloud Firestore (REST API v1):
      - public_catalog/{uid}
      - library_meta/summary, library_meta/inventory
      - books/book_{id}, scans/scan_{id}, loans/loan_{id}
    """
    db = db or ldb.get_db()
    pid = str(project_id or "").strip()
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{4,30}", pid):
        return {"ok": False, "firestore_enabled": False, "error": "project_id Firebase không hợp lệ"}
    project_id = pid
    token = _get_firebase_cli_access_token(project_id)
    if not token:
        return {
            "ok": False,
            "firestore_enabled": False,
            "error": "Chưa có OAuth token hợp lệ từ Firebase CLI. Hãy chạy `npx -y firebase-tools@latest login`.",
        }

    base_url = f"https://firestore.googleapis.com/v1/projects/{project_id}/databases/(default)/documents"
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    cat = db.get_public_catalog()
    synced_docs = 0
    sync_stats = {"sent": 0, "succeeded": 0, "failed": 0, "failed_ids": []}
    _BATCH_LIMIT = 200
    _pending_writes = []

    def _fields(payload: dict) -> dict:
        return {str(k): _to_firestore_value(v) for k, v in payload.items()}

    def _doc_name(col: str, doc_id: str) -> str:
        return f"projects/{project_id}/databases/(default)/documents/{col}/{urllib.parse.quote(str(doc_id))}"

    def _put_doc(col: str, doc_id: str, payload: dict):
        url = f"{base_url}/{col}/{urllib.parse.quote(str(doc_id))}"
        body = {"fields": _fields(payload)}
        return requests.patch(url, headers=headers, json=body, timeout=12)

    def _flush_pending_writes():
        nonlocal synced_docs
        if not _pending_writes:
            return
        chunk = _pending_writes[:]
        _pending_writes.clear()
        writes = []
        for col, doc_id, payload in chunk:
            fields = _fields(payload)
            write = {"update": {"name": _doc_name(col, doc_id), "fields": fields}}
            if fields:
                write["updateMask"] = {"fieldPaths": list(fields.keys())}
            writes.append(write)
        sync_stats["sent"] += len(chunk)
        confirmed = [False] * len(chunk)
        try:
            resp = requests.post(f"{base_url}:batchWrite", headers=headers, json={"writes": writes}, timeout=30)
        except (requests.RequestException, ValueError, TypeError, KeyError):
            _LOG.debug("Firestore batchWrite failed; falling back to sequential patch", exc_info=True)
            resp = None
        if resp is not None and getattr(resp, "status_code", 0) < 400:
            statuses = None
            try:
                data = resp.json() if hasattr(resp, "json") else {}
                statuses = data.get("status") if isinstance(data, dict) else None
            except (ValueError, TypeError, AttributeError):
                statuses = None
            if isinstance(statuses, list) and len(statuses) == len(chunk):
                for i, st in enumerate(statuses):
                    if isinstance(st, dict) and int(st.get("code") or 0) == 0:
                        confirmed[i] = True
        # Chỉ xác nhận tài liệu khi có bằng chứng thành công; tài liệu lỗi/chưa rõ thử lại tuần tự
        auth_failed = resp is not None and int(getattr(resp, "status_code", 0) or 0) == 401
        for i, (col, doc_id, payload) in enumerate(chunk):
            if confirmed[i]:
                synced_docs += 1
                sync_stats["succeeded"] += 1
                continue
            if auth_failed:
                sync_stats["failed"] += 1
                sync_stats["failed_ids"].append(_doc_name(col, doc_id))
                continue
            try:
                r = _put_doc(col, doc_id, payload)
                st_code = int(getattr(r, "status_code", 0) or 0)
                ok_one = st_code < 400
                if st_code == 401:
                    auth_failed = True
            except (requests.RequestException, OSError, ValueError, TypeError):
                ok_one = False
            if ok_one:
                synced_docs += 1
                sync_stats["succeeded"] += 1
            else:
                sync_stats["failed"] += 1
                sync_stats["failed_ids"].append(_doc_name(col, doc_id))

    def _queue_doc(col: str, doc_id: str, payload: dict):
        _pending_writes.append((col, doc_id, payload))
        if len(_pending_writes) >= _BATCH_LIMIT:
            _flush_pending_writes()

    # Thử ghi library_meta/summary trước để kiểm tra Firestore đã bật chưa
    r0 = _put_doc("library_meta", "summary", {
        "updated_at": ldb.now_str(),
        "total_titles": cat["stats"]["total_titles"],
        "total_copies": cat["stats"]["total_copies"],
        "available_copies": cat["stats"]["available_copies"],
        "subjects_count": cat["stats"]["subjects_count"],
        "hosting_url": f"https://{project_id}.web.app",
    })
    if r0.status_code == 403 or r0.status_code == 404:
        return {
            "ok": False,
            "firestore_enabled": False,
            "status_code": r0.status_code,
            "console_url": f"https://console.firebase.google.com/project/{project_id}/firestore",
            "error": "Cloud Firestore chưa được tạo/bật trên dự án ocr-book-15529. Hãy mở Firebase Console → Firestore Database → Create database (chọn asia-southeast1) rồi bấm Đồng bộ lại.",
        }
    if r0.status_code >= 400:
        return {"ok": False, "firestore_enabled": False, "status_code": r0.status_code, "error": r0.text[:300]}
    synced_docs += 1
    sync_stats["sent"] = 1
    sync_stats["succeeded"] = 1

    # Ghi bảng kiểm kê môn x khối
    _queue_doc("library_meta", "inventory", {"updated_at": ldb.now_str(), "rows": cat["inventory"]})

    # Ghi từng cuốn sách trong public_catalog
    for it in cat["items"]:
        doc_payload = dict(it)
        if it.get("cover_image"):
            img_name = os.path.basename(it["cover_image"])
            doc_payload["image_url"] = f"https://{project_id}.web.app/scans/{urllib.parse.quote(img_name)}"
        _queue_doc("public_catalog", it["uid"], doc_payload)

    # Ghi các bảng nội bộ (books, loans) — phân trang đủ sách và che PII trước khi lên cloud
    for b in _list_all_pages(lambda p: db.list_books(per_page=200, page=p)):
        _queue_doc("books", f"book_{b['id']}", b)
    for l in db.list_loans(limit=None):
        _queue_doc("loans", f"loan_{l['id']}", _mask_loan_pii(l))
    _flush_pending_writes()

    partial_failed = int(sync_stats["failed"])
    if partial_failed:
        _LOG.warning("Firestore sync reported %d failed documents", partial_failed)
    return {
        "ok": partial_failed == 0,
        "firestore_enabled": True,
        "synced_docs": synced_docs,
        "total_docs": int(sync_stats["sent"]),
        "failed_docs": partial_failed,
        "failed_ids": sync_stats["failed_ids"][:50],
        "project_id": project_id,
        "synced_at": ldb.now_str(),
    }


def export_judge_hosting_bundle(db: ldb.LibraryDB = None, out_dir: str = JUDGE_HOSTING_DIR) -> dict:
    """Xuất bản gói Màn hình Ban Giám Khảo (chỉ xem trực tiếp, 0 PII/key) lên Firebase Hosting."""
    from booksort.web import server_app as dash

    db = db or ldb.get_db()
    os.makedirs(out_dir, exist_ok=True)
    scans_out = os.path.join(out_dir, "scans")
    os.makedirs(scans_out, exist_ok=True)

    payload = dash.build_judge_live_payload(db)
    copied_images = 0
    seen_imgs: dict[str, str] = {}

    def _rewrite_scan_img(item: dict):
        nonlocal copied_images
        if not isinstance(item, dict):
            return
        u = str(item.get("image_url") or "")
        if not u.startswith("/scans/"):
            return
        img_name = urllib.parse.unquote(os.path.basename(u))
        if img_name in seen_imgs:
            item["image_url"] = seen_imgs[img_name]
            return
        src_abs = _resolve_local_scan_file(db, u)
        if src_abs and img_name:
            dst_abs = os.path.join(scans_out, img_name)
            try:
                shutil.copy2(src_abs, dst_abs)
                rel_u = f"./scans/{urllib.parse.quote(img_name)}"
                seen_imgs[img_name] = rel_u
                item["image_url"] = rel_u
                copied_images += 1
                return
            except (OSError, shutil.Error):
                _LOG.debug("Bỏ qua lỗi (%s:742)", __name__, exc_info=True)
        item["image_url"] = ""

    if isinstance(payload.get("latest_scan"), dict):
        _rewrite_scan_img(payload["latest_scan"])
    for sc in payload.get("recent_scans") or []:
        _rewrite_scan_img(sc)

    payload["cloud_mode"] = True
    payload["hosting_url"] = JUDGE_HOSTING_URL
    payload["synced_at"] = ldb.now_str()

    snap_path = os.path.join(out_dir, "judge_snapshot.json")
    with open(snap_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    src_html_path = os.path.join(CODE_DIR, "web_templates", "judge.html")
    with open(src_html_path, "r", encoding="utf-8") as f:
        judge_html = f.read()
    if "<head>" in judge_html:
        judge_html = judge_html.replace("<head>", "<head>\n" + JUDGE_CLOUD_SHIM_SCRIPT, 1)
    else:
        judge_html = JUDGE_CLOUD_SHIM_SCRIPT + judge_html
    judge_html = _inline_template_includes(judge_html)
    with open(os.path.join(out_dir, "index.html"), "w", encoding="utf-8") as f:
        f.write(judge_html)

    return {
        "ok": True,
        "out_dir": out_dir,
        "scans_exported": len(payload.get("recent_scans") or []),
        "images_copied": copied_images,
        "url": JUDGE_HOSTING_URL,
        "synced_at": payload["synced_at"],
    }


def push_judge_live_to_firestore(
    db: ldb.LibraryDB = None,
    project_id: str = DEFAULT_PROJECT_ID,
    allow_cli_refresh: bool = True,
) -> dict:
    """Đẩy trạng thái trực tiếp của Màn hình Ban Giám Khảo lên Firestore document library_meta/judge_live."""
    db = db or ldb.get_db()
    pid = str(project_id or "").strip()
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{4,30}", pid):
        return {"ok": False, "url": JUDGE_HOSTING_URL, "error": "project_id Firebase không hợp lệ"}
    project_id = pid
    token = _get_firebase_cli_access_token(project_id, allow_cli_refresh=allow_cli_refresh)
    if not token:
        return {
            "ok": False,
            "url": JUDGE_HOSTING_URL,
            "error": "Chưa có OAuth token hợp lệ từ Firebase CLI.",
        }

    payload = build_cloud_judge_payload(db, embed_images=True)
    payload_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    if len(payload_json.encode("utf-8")) > 700_000:
        payload = build_cloud_judge_payload(db, embed_images=False)
        payload_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))

    url = (
        f"https://firestore.googleapis.com/v1/projects/{project_id}"
        "/databases/(default)/documents/library_meta/judge_live"
    )
    body = {
        "fields": {
            "updated_at": _to_firestore_value(ldb.now_str()),
            "active_mode": _to_firestore_value(str(payload.get("active_mode") or "mode1")),
            "ai_engine": _to_firestore_value(str(payload.get("ai_engine") or "hybrid")),
            "total_scans": _to_firestore_value(int((payload.get("kpi") or {}).get("total_scans", 0) or 0)),
            "latest_scan_id": _to_firestore_value(int(((payload.get("latest_scan") or {}).get("id")) or 0)),
            "hosting_url": _to_firestore_value(JUDGE_HOSTING_URL),
            "payload_json": _to_firestore_value(payload_json),
        }
    }

    def _send_patch(tok: str):
        return requests.patch(
            url,
            headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
            json=body,
            timeout=12,
        )

    try:
        resp = _send_patch(token)
        if resp.status_code == 401 and allow_cli_refresh:
            new_tok = _get_firebase_cli_access_token(project_id, allow_cli_refresh=True, force_refresh=True)
            if new_tok:
                resp = _send_patch(new_tok)
        if resp.status_code >= 400:
            return {
                "ok": False,
                "url": JUDGE_HOSTING_URL,
                "status_code": resp.status_code,
                "error": resp.text[:300],
            }
        return {
            "ok": True,
            "url": JUDGE_HOSTING_URL,
            "bytes": len(payload_json.encode("utf-8")),
            "updated_at": payload.get("updated_at", ""),
        }
    except (requests.RequestException, OSError, ValueError, TypeError) as e:
        return {"ok": False, "url": JUDGE_HOSTING_URL, "error": str(e)}


def schedule_judge_live_push(db: ldb.LibraryDB = None, min_interval_sec: float = 0.8):
    """Lên lịch đẩy dữ liệu Ban Giám Khảo lên Cloud ở luồng nền, tự gộp dồn sự kiện nhanh."""
    global _LIVE_PUSH_PENDING, _LIVE_PUSH_ACTIVE, _LIVE_PUSH_TARGET_ARGS
    if os.environ.get("BOOKSORT_DISABLE_CLOUD_LIVE_PUSH") == "1":
        return
    import sys
    if "unittest" in sys.modules and os.environ.get("BOOKSORT_ALLOW_TEST_CLOUD_PUSH") != "1":
        return

    target_args = (db.db_path, db.base_dir) if (db is not None and getattr(db, "db_path", None)) else None

    with _LIVE_PUSH_LOCK:
        _LIVE_PUSH_PENDING = True
        _LIVE_PUSH_TARGET_ARGS = target_args
        if _LIVE_PUSH_ACTIVE:
            return
        _LIVE_PUSH_ACTIVE = True

    def _worker():
        global _LIVE_PUSH_PENDING, _LIVE_PUSH_ACTIVE, _LIVE_PUSH_LAST_MONO
        cleared_active = False
        try:
            while True:
                with _LIVE_PUSH_LOCK:
                    if not _LIVE_PUSH_PENDING:
                        _LIVE_PUSH_ACTIVE = False
                        cleared_active = True
                        return
                    _LIVE_PUSH_PENDING = False
                    t_args = _LIVE_PUSH_TARGET_ARGS
                    elapsed = time.monotonic() - _LIVE_PUSH_LAST_MONO
                wait_s = max(0.0, float(min_interval_sec) - elapsed)
                if wait_s > 0.0:
                    time.sleep(wait_s)
                local_db = None
                opened_custom = False
                try:
                    default_db = ldb.get_db()
                    if t_args and t_args[0] != default_db.db_path:
                        local_db = ldb.LibraryDB(t_args[0], base_dir=t_args[1])
                        opened_custom = True
                    else:
                        local_db = default_db
                    push_judge_live_to_firestore(local_db, allow_cli_refresh=True)
                except (sqlite3.Error, requests.RequestException, OSError, ValueError, TypeError, RuntimeError):
                    _LOG.debug("Bỏ qua lỗi (%s:889)", __name__, exc_info=True)
                finally:
                    if opened_custom and local_db is not None:
                        try:
                            local_db.close()
                        except (sqlite3.Error, OSError, ValueError, RuntimeError, AttributeError):
                            _LOG.debug("Bỏ qua lỗi (%s:895)", __name__, exc_info=True)
                    with _LIVE_PUSH_LOCK:
                        _LIVE_PUSH_LAST_MONO = time.monotonic()
        finally:
            if not cleared_active:
                with _LIVE_PUSH_LOCK:
                    _LIVE_PUSH_ACTIVE = False

    threading.Thread(target=_worker, daemon=True).start()


def deploy_hosting(project_id: str = DEFAULT_PROJECT_ID, site_target: str = None) -> dict:
    """Chạy `npx -y firebase-tools@latest deploy --only hosting` đẩy Web lên Firebase Hosting."""
    pid = str(project_id or "").strip()
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{4,30}", pid):
        return {"ok": False, "url": "", "error": "project_id Firebase không hợp lệ"}
    only_arg = "hosting"
    ret_url = f"https://{pid}.web.app"
    if site_target is not None:
        st = str(site_target).strip()
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{2,30}", st):
            return {"ok": False, "url": "", "error": "site_target Firebase không hợp lệ"}
        only_arg = f"hosting:{st}"
        ret_url = f"https://{st}.web.app"
    npx_bin = shutil.which("npx.cmd") or shutil.which("npx") or "npx"
    cmd = [npx_bin, "-y", "firebase-tools@latest", "deploy", "--only", only_arg, "--project", pid]
    try:
        proc = subprocess.run(
            cmd,
            cwd=BASE_DIR,
            capture_output=True,
            text=True,
            timeout=120,
            shell=False,
        )
        ok = proc.returncode == 0
        out = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
        return {
            "ok": ok,
            "url": ret_url,
            "judge_url": JUDGE_HOSTING_URL,
            "returncode": proc.returncode,
            "output": out[-1500:],
        }
    except (OSError, subprocess.SubprocessError) as e:
        return {"ok": False, "url": ret_url, "judge_url": JUDGE_HOSTING_URL, "error": str(e)}


def sync_all_to_firebase(db: ldb.LibraryDB = None, project_id: str = DEFAULT_PROJECT_ID, deploy_web: bool = True) -> dict:
    """Chạy trọn gói đồng bộ: Xuất Hosting Thư viện + BGK -> Đồng bộ Firestore -> Deploy Firebase Hosting."""
    db = db or ldb.get_db()
    bundle = export_hosting_bundle(db)
    judge_bundle = export_judge_hosting_bundle(db)
    fs = sync_to_firestore(db, project_id=project_id)
    judge_live = push_judge_live_to_firestore(db, project_id=project_id)
    hosting = deploy_hosting(project_id=project_id) if deploy_web else {"ok": False, "skipped": True}
    db.log_event(
        "INFO" if hosting.get("ok") or fs.get("ok") or judge_live.get("ok") else "WARNING",
        "DB",
        "FIREBASE_SYNC",
        f"Đồng bộ Firebase ({project_id}): Hosting={'OK' if hosting.get('ok') else 'ERR'}, Firestore={'OK' if fs.get('ok') else 'CHƯA BẬT'}, JudgeLive={'OK' if judge_live.get('ok') else 'ERR'}",
        {"titles": bundle["titles_exported"], "firestore_docs": fs.get("synced_docs", 0), "judge_url": JUDGE_HOSTING_URL},
    )
    return {
        "ok": bool(hosting.get("ok") or fs.get("ok") or judge_live.get("ok")),
        "project_id": project_id,
        "hosting_url": f"https://{project_id}.web.app",
        "judge_url": JUDGE_HOSTING_URL,
        "bundle": bundle,
        "judge_bundle": judge_bundle,
        "firestore": fs,
        "judge_live": judge_live,
        "hosting": hosting,
        "synced_at": ldb.now_str(),
    }


if __name__ == "__main__":
    res = sync_all_to_firebase(deploy_web=True)
    print(json.dumps(res, ensure_ascii=False, indent=2))
