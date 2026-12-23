#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
drive_cache_sync.py - Bộ đệm cục bộ (Local Cache) & đẩy dữ liệu huấn luyện lên Google Drive khi băng tải rảnh.

Cơ chế tiết kiệm băng thông & an toàn dữ liệu:
  1. Khi đang quét sách liên tục, ảnh chỉ ghi vào thư mục cache cục bộ `scans/`, tuyệt đối KHÔNG tranh băng thông mạng.
  2. Mỗi lượt quét gọi `notify_scan_activity()`, đặt lại đồng hồ đếm ngược nhàn rỗi (`idle_delay_sec`, mặc định 10 giây).
  3. Chỉ khi không có lượt quét mới nào sau đủ 10 giây, luồng nền mới tải tuần tự từng ảnh + nhãn JSON lên Google Drive
     qua Google Apps Script Web App (`google_apps_script_drive_upload.gs`).
  4. Nếu đang xả cache mà băng tải lại có sách mới, luồng upload tự tạm dừng ngay sau file hiện tại để nhường mạng.
  5. CHỈ xóa file `.jpg` cục bộ khi Drive xác nhận thành công (`ok=True`, có `file_id`, khớp kích thước) VÀ ảnh đó
     không bị khóa làm ảnh bìa kho sách (`books.cover_image` / `loans`). Nếu mất mạng, giữ nguyên cache để thử lại sau.
"""

import base64
import os
import sqlite3
import sys
import threading
import time
import urllib.parse

import requests
import logging

_LOG = logging.getLogger(__name__)

from booksort.core.paths import project_root as _project_root
BASE_DIR = os.environ.get("BOOKSORT_DATA_DIR") or _project_root()
_BUNDLE_DIR = getattr(sys, "_MEIPASS", BASE_DIR)

DEFAULT_IDLE_DELAY_SEC = 10.0
MIN_IDLE_DELAY_SEC = 3.0
MAX_IDLE_DELAY_SEC = 300.0
APPS_SCRIPT_PATH = (
    os.path.join(BASE_DIR, "google_apps_script_drive_upload.gs")
    if os.path.isfile(os.path.join(BASE_DIR, "google_apps_script_drive_upload.gs"))
    else os.path.join(_BUNDLE_DIR, "google_apps_script_drive_upload.gs")
)


def clamp_idle_delay(val, default: float = DEFAULT_IDLE_DELAY_SEC) -> float:
    try:
        v = float(val)
    except (ValueError, TypeError):
        return default
    return max(MIN_IDLE_DELAY_SEC, min(MAX_IDLE_DELAY_SEC, v))


def _is_public_ip_local(ip) -> bool:
    import ipaddress
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
        return False
    return bool(getattr(ip, "is_global", False))


def _fallback_is_safe_external_url(url: str) -> bool:
    """Kiểm tra SSRF fail-closed độc lập khi không import được book_lookup."""
    import ipaddress
    import socket
    try:
        u = urllib.parse.urlsplit(str(url or "").strip())
        scheme = (u.scheme or "").lower()
        if scheme not in ("http", "https") or not u.hostname:
            return False
        if u.username or u.password or "\\" in (u.netloc or ""):
            return False
        host = u.hostname.strip().lower().rstrip(".")
        if not host or "%" in host:
            return False
        if host in ("localhost", "nip.io", "sslip.io", "xip.io", "localtest.me", "lvh.me") or host.endswith(
            (".localhost", ".local", ".localdomain", ".internal", ".nip.io", ".sslip.io", ".xip.io", ".localtest.me", ".lvh.me")
        ):
            return False
        try:
            port = u.port
        except ValueError:
            return False
        eff_port = int(port) if port is not None else (443 if scheme == "https" else 80)
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            try:
                ip = ipaddress.IPv4Address(socket.inet_aton(host))
            except (OSError, ValueError):
                ip = None
        if ip is not None:
            return _is_public_ip_local(ip)
        try:
            infos = socket.getaddrinfo(host, eff_port, type=socket.SOCK_STREAM)
        except (socket.gaierror, OSError):
            return False
        if not infos:
            return False
        has_ip = False
        for info in infos:
            sockaddr = info[4] if len(info) > 4 else ()
            addr = str(sockaddr[0]).split("%", 1)[0] if sockaddr else ""
            if not addr:
                continue
            try:
                resolved_ip = ipaddress.ip_address(addr)
            except ValueError:
                return False
            if not _is_public_ip_local(resolved_ip):
                return False
            has_ip = True
        return has_ip
    except (ValueError, TypeError, OSError):
        return False


def _is_safe_external_url(url: str) -> bool:
    try:
        from booksort.data.book_lookup import _is_safe_external_url as _bl_safe
    except ImportError:
        return _fallback_is_safe_external_url(url)
    return bool(_bl_safe(url))


def _validate_drive_webhook_url(webhook_url: str) -> tuple[bool, str]:
    url = str(webhook_url or "").strip()
    if not url:
        return False, "Chưa cấu hình Drive Webhook URL"
    if not url.lower().startswith("https://"):
        return False, "URL Webhook phải bắt đầu bằng https://"
    if not _is_safe_external_url(url):
        return False, "URL Webhook không an toàn hoặc trỏ tới địa chỉ nội bộ"
    return True, url


def _is_allowed_drive_redirect_host(orig_host: str, next_host: str) -> bool:
    nh = (next_host or "").strip().lower().rstrip(".")
    oh = (orig_host or "").strip().lower().rstrip(".")
    if not nh:
        return False
    if nh == oh:
        return True
    return nh in ("script.google.com", "script.googleusercontent.com") or nh.endswith(".googleusercontent.com")


def _pinned_webhook_request(method: str, url: str, ips: list[str], *, json_body=None, timeout: float = 12.0):
    orig_host = (urllib.parse.urlsplit(url).hostname or "").strip().lower().rstrip(".")
    ordered_ips = [ip for ip in ips if ":" not in ip] + [ip for ip in ips if ":" in ip]
    try:
        from booksort.data.book_lookup import _PinnedIPHTTPAdapter
    except ImportError:
        _PinnedIPHTTPAdapter = None
    last_exc = None
    for idx, pinned_ip in enumerate(ordered_ips):
        with requests.Session() as sess:
            sess.trust_env = False
            if _PinnedIPHTTPAdapter is not None:
                adapter = _PinnedIPHTTPAdapter(pinned_ip, orig_host)
                sess.mount("https://", adapter)
                sess.mount("http://", adapter)
            try:
                if method == "POST":
                    return sess.post(
                        url,
                        json=json_body,
                        headers={"Host": orig_host},
                        timeout=timeout,
                        allow_redirects=False,
                    )
                return sess.get(
                    url,
                    headers={"Host": orig_host},
                    timeout=timeout,
                    allow_redirects=False,
                )
            except requests.exceptions.ConnectionError as exc:
                last_exc = exc
                if idx + 1 < len(ordered_ips):
                    continue
                raise
    if last_exc is not None:
        raise last_exc
    return None


def _resolve_safe_https_ips(url: str) -> tuple[bool, list[str]]:
    if not str(url or "").lower().startswith("https://"):
        return False, []
    try:
        from booksort.data.book_lookup import _resolve_and_validate_url
        ok, ips = _resolve_and_validate_url(url)
        return bool(ok and ips), list(ips or [])
    except ImportError:
        return (_fallback_is_safe_external_url(url), [])


def _post_drive_webhook(url: str, payload: dict, timeout: float, post_fn=None):
    """Gửi POST tới Drive Webhook có kiểm tra SSRF, ghim IP chống DNS rebinding & chặn redirect bất thường."""
    ok_url, val_or_err = _validate_drive_webhook_url(url)
    if not ok_url:
        return None, val_or_err

    clean_url = val_or_err
    orig_host = (urllib.parse.urlsplit(clean_url).hostname or "").strip().lower().rstrip(".")
    eff_timeout = max(3.0, float(timeout or 12.0))

    cur_url = clean_url
    cur_method = "POST"
    cur_payload = dict(payload or {})
    for _ in range(6):
        if post_fn is not None and cur_method == "POST":
            try:
                resp = post_fn(cur_url, json=cur_payload, timeout=eff_timeout, allow_redirects=False)
            except TypeError:
                resp = post_fn(cur_url, json=cur_payload, timeout=eff_timeout)
        else:
            ok_ips, ips = _resolve_safe_https_ips(cur_url)
            if not ok_ips:
                return None, "URL Webhook không an toàn hoặc không phân giải được IP công khai"
            if ips:
                resp = _pinned_webhook_request(
                    cur_method, cur_url, ips,
                    json_body=cur_payload if cur_method == "POST" else None,
                    timeout=eff_timeout,
                )
            else:
                with requests.Session() as sess:
                    sess.trust_env = False
                    if cur_method == "POST":
                        resp = sess.post(cur_url, json=cur_payload, timeout=eff_timeout, allow_redirects=False)
                    else:
                        resp = sess.get(cur_url, timeout=eff_timeout, allow_redirects=False)
        code = int(getattr(resp, "status_code", 0) or 0)
        if code not in (301, 302, 303, 307, 308):
            return resp, ""
        hdr_map = getattr(resp, "headers", None) or {}
        loc = hdr_map.get("Location") or hdr_map.get("location") or ""
        close_fn = getattr(resp, "close", None)
        if callable(close_fn):
            close_fn()
        if not loc:
            return None, "Drive Webhook trả về redirect thiếu Location"
        next_url = urllib.parse.urljoin(cur_url, str(loc).strip())
        if not next_url.lower().startswith("https://") or not _is_safe_external_url(next_url):
            return None, "Drive Webhook chuyển hướng tới URL không an toàn"
        next_host = (urllib.parse.urlsplit(next_url).hostname or "").strip().lower().rstrip(".")
        if not _is_allowed_drive_redirect_host(orig_host, next_host):
            return None, f"Drive Webhook chuyển hướng tới host lạ: {next_host}"
        cur_url = next_url
        if code in (301, 302, 303):
            cur_method = "GET"
            cur_payload = {}
        elif next_host != orig_host:
            cur_payload = {k: v for k, v in cur_payload.items() if k != "token"}
    return None, "Drive Webhook chuyển hướng quá nhiều lần"


def test_drive_webhook(webhook_url: str, token: str = "", timeout: float = 12.0, post_fn=None) -> dict:
    """Kiểm tra kết nối tới Google Apps Script Web App bằng action=ping."""
    url = str(webhook_url or "").strip()
    if not url:
        return {"ok": False, "error": "Chưa nhập đường dẫn Drive Webhook (/exec)."}
    ok_url, err_or_url = _validate_drive_webhook_url(url)
    if not ok_url:
        return {"ok": False, "error": err_or_url}

    try:
        resp, post_err = _post_drive_webhook(
            err_or_url,
            {"action": "ping", "token": str(token or "").strip()},
            timeout=max(3.0, float(timeout or 12.0)),
            post_fn=post_fn,
        )
    except (requests.RequestException, OSError, ValueError, TypeError, RuntimeError) as e:
        return {"ok": False, "error": f"Lỗi kết nối Drive Webhook: {e}"}
    if post_err or resp is None:
        return {"ok": False, "error": post_err or "Không nhận được phản hồi từ Drive Webhook"}

    status = int(getattr(resp, "status_code", 0) or 0)
    if status != 200:
        return {"ok": False, "error": f"HTTP {status} từ Drive Webhook"}
    try:
        data = resp.json()
    except (ValueError, TypeError, AttributeError):
        txt = str(getattr(resp, "text", "") or "")[:120]
        return {"ok": False, "error": f"Phản hồi không phải JSON hợp lệ: {txt}"}

    if not isinstance(data, dict) or not data.get("ok"):
        return {"ok": False, "error": str((data or {}).get("error") or "Webhook trả về lỗi")}
    return {
        "ok": True,
        "folder_id": str(data.get("folder_id") or ""),
        "folder_name": str(data.get("folder_name") or ""),
    }


def upload_scan_to_drive(
    webhook_url: str,
    img_abs: str,
    metadata: dict,
    subfolder: str = "",
    token: str = "",
    timeout: float = 25.0,
    post_fn=None,
) -> dict:
    """Đọc ảnh JPEG từ cache, tải kèm metadata JSON lên Google Drive và xác minh toàn vẹn phản hồi."""
    ok_url, err_or_url = _validate_drive_webhook_url(webhook_url)
    if not ok_url:
        return {"ok": False, "error": err_or_url}
    if not img_abs or not os.path.isfile(img_abs):
        return {"ok": False, "error": f"Không tìm thấy file cache: {img_abs}"}

    try:
        with open(img_abs, "rb") as f:
            raw_bytes = f.read()
    except (OSError, UnicodeError, ValueError) as e:
        return {"ok": False, "error": f"Không đọc được file ảnh: {e}"}

    if not raw_bytes:
        return {"ok": False, "error": "File ảnh cache rỗng (0 bytes)"}

    payload = {
        "action": "upload",
        "token": str(token or "").strip(),
        "filename": os.path.basename(img_abs),
        "subfolder": str(subfolder or "").strip(),
        "mime_type": "image/jpeg",
        "size_bytes": len(raw_bytes),
        "image_b64": base64.b64encode(raw_bytes).decode("ascii"),
        "metadata": dict(metadata or {}),
    }

    try:
        resp, post_err = _post_drive_webhook(
            err_or_url,
            payload,
            timeout=max(5.0, float(timeout or 25.0)),
            post_fn=post_fn,
        )
    except (requests.RequestException, OSError, ValueError, TypeError, RuntimeError) as e:
        return {"ok": False, "error": f"Lỗi mạng khi tải lên Drive: {e}"}
    if post_err or resp is None:
        return {"ok": False, "error": post_err or "Không nhận được phản hồi khi tải lên Drive"}

    status = int(getattr(resp, "status_code", 0) or 0)
    if status != 200:
        return {"ok": False, "error": f"HTTP {status} khi tải lên Drive"}

    try:
        data = resp.json()
    except (ValueError, TypeError, AttributeError):
        return {"ok": False, "error": "Phản hồi Drive Webhook không phải JSON hợp lệ"}

    if not isinstance(data, dict) or not data.get("ok"):
        return {"ok": False, "error": str((data or {}).get("error") or "Drive từ chối lưu file")}

    file_id = str(data.get("file_id") or "").strip()
    if not file_id:
        return {"ok": False, "error": "Drive không trả về file_id xác nhận"}

    if "size_bytes" in data and data["size_bytes"] is not None:
        try:
            remote_size = int(data["size_bytes"])
        except (ValueError, TypeError):
            remote_size = -1
        if remote_size != len(raw_bytes):
            return {
                "ok": False,
                "error": f"Kích thước trên Drive không khớp ({remote_size} != {len(raw_bytes)} bytes)",
            }

    return {
        "ok": True,
        "file_id": file_id,
        "url": str(data.get("url") or f"https://drive.google.com/file/d/{file_id}/view"),
        "meta_file_id": str(data.get("meta_file_id") or ""),
        "size_bytes": len(raw_bytes),
    }


def _build_training_metadata(row: dict, img_abs: str) -> dict:
    return {
        "scan_id": row.get("id"),
        "scan_uid": row.get("scan_uid") or "",
        "scanned_at": row.get("scanned_at") or "",
        "mode_key": row.get("mode_key") or "mode1",
        "engine": row.get("engine") or "hybrid",
        "bin": row.get("bin") or "PASS",
        "expected_bin": row.get("expected_bin") or "",
        "verified": bool(row.get("verified")),
        "ocr_text": row.get("ocr_text") or "",
        "ocr_conf": float(row.get("ocr_conf") or 0.0),
        "via": row.get("via") or "",
        "ai_note": row.get("ai_note") or "",
        "cover_phash": row.get("cover_phash") or "",
        "filename": os.path.basename(img_abs),
    }


class DriveCacheUploader:
    """
    Bộ đồng bộ cache -> Google Drive chạy nền:
      - Đợi đủ `idle_delay_sec` (mặc định 10s) không có quét mới rồi mới bắt đầu tải.
      - Nếu có sách mới đang quét trong lúc tải, tạm dừng ngay sau file đang dở để nhường băng thông.
      - Xóa file cục bộ an toàn sau khi Drive xác nhận + trừ các ảnh đã ghim vào kho sách.
    """

    def __init__(
        self,
        db_getter,
        scans_dir: str,
        enabled: bool = False,
        webhook_url: str = "",
        token: str = "",
        idle_delay_sec: float = DEFAULT_IDLE_DELAY_SEC,
        delete_local: bool = True,
        log_fn=None,
        clock_fn=time.monotonic,
        post_fn=None,
    ):
        self._db_getter = db_getter
        self.scans_dir = scans_dir
        self._lock = threading.Lock()
        self.enabled = bool(enabled)
        self.webhook_url = str(webhook_url or "").strip()
        self.token = str(token or "").strip()
        self.idle_delay_sec = clamp_idle_delay(idle_delay_sec)
        self.delete_local = bool(delete_local)
        self._log_fn = log_fn
        self._clock = clock_fn
        self._post_fn = post_fn

        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread = None

        self._last_scan_mono = 0.0
        self._backoff_until = 0.0
        self._fail_streak = 0

        self.uploaded_count = 0
        self.deleted_count = 0
        self.protected_count = 0
        self.failed_count = 0
        self.last_error = ""

    def _log(self, msg: str):
        if self._log_fn:
            try:
                self._log_fn(msg)
            except (OSError, ValueError, TypeError, RuntimeError, AttributeError):
                _LOG.debug("Bỏ qua lỗi (%s:236)", __name__, exc_info=True)

    def configure(
        self,
        enabled: bool,
        webhook_url: str,
        token: str = "",
        idle_delay_sec: float = DEFAULT_IDLE_DELAY_SEC,
        delete_local: bool = True,
    ):
        with self._lock:
            self.enabled = bool(enabled)
            self.webhook_url = str(webhook_url or "").strip()
            self.token = str(token or "").strip()
            self.idle_delay_sec = clamp_idle_delay(idle_delay_sec)
            self.delete_local = bool(delete_local)
            self._backoff_until = 0.0
            self._fail_streak = 0
        self._wake.set()

    def notify_scan_activity(self):
        """Ghi nhận vừa có hoạt động quét: tạm hoãn upload & đặt lại bộ đếm 10 giây rảnh."""
        with self._lock:
            self._last_scan_mono = self._clock()
        self._wake.set()

    def is_idle_ready(self) -> bool:
        with self._lock:
            if self._last_scan_mono <= 0.0:
                return True
            return (self._clock() - self._last_scan_mono) >= self.idle_delay_sec

    def idle_remaining_sec(self) -> float:
        with self._lock:
            if self._last_scan_mono <= 0.0:
                return 0.0
            rem = self.idle_delay_sec - (self._clock() - self._last_scan_mono)
            return max(0.0, round(rem, 2))

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run_loop, name="BookSortDriveCache", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        self._wake.set()

    def _resolve_local_path(self, db, rel_or_abs: str) -> str:
        raw = str(rel_or_abs or "").strip()
        if not raw:
            return ""
        scans_root = os.path.abspath(self.scans_dir)
        cands = [raw, os.path.join(scans_root, os.path.basename(raw))]
        if hasattr(db, "_resolve_scan_image_abs"):
            r_db = db._resolve_scan_image_abs(raw)
            if r_db:
                cands.append(r_db)
        for c in cands:
            try:
                cand_abs = os.path.abspath(c)
                if os.path.isfile(cand_abs) and os.path.commonpath([scans_root, cand_abs]) == scans_root:
                    return cand_abs
            except ValueError:
                continue
        return ""

    def process_once(self, max_files: int = 20) -> dict:
        with self._lock:
            enabled = self.enabled
            webhook_url = self.webhook_url
            token = self.token
            delete_local = self.delete_local
            now_m = self._clock()
            backoff_until = self._backoff_until

        summary = {"uploaded": 0, "deleted": 0, "protected": 0, "failed": 0, "preempted": False, "skipped_reason": ""}
        if not enabled:
            summary["skipped_reason"] = "disabled"
            return summary
        if not webhook_url:
            summary["skipped_reason"] = "missing_webhook"
            return summary
        if not self.is_idle_ready():
            summary["skipped_reason"] = "waiting_idle"
            return summary
        if now_m < backoff_until:
            summary["skipped_reason"] = "backoff"
            return summary

        db = self._db_getter()
        pending = db.list_pending_drive_uploads(limit=max(1, int(max_files)))
        if not pending:
            summary["skipped_reason"] = "empty"
            return summary
        protected = db.get_protected_image_basenames()

        for row in pending:
            if self._stop.is_set() or not self.is_idle_ready():
                summary["preempted"] = True
                break
            with self._lock:
                if not self.enabled or not self.webhook_url:
                    break
                webhook_url = self.webhook_url
                token = self.token
                delete_local = self.delete_local

            img_abs = self._resolve_local_path(db, row.get("image_path") or "")
            if not img_abs:
                db.update_scan_metadata(
                    row["id"],
                    {"drive_file_id": "", "drive_skipped": "missing_local_file"},
                    merge=True,
                    mark_reviewed=False,
                )
                continue

            date_part = str(row.get("scanned_at") or "").strip()[:10]
            if len(date_part) != 10 or date_part[4] != "-":
                date_part = time.strftime("%Y-%m-%d")
            bin_code = str(row.get("expected_bin") or row.get("bin") or "PASS").strip() or "PASS"
            subfolder = f"{date_part}/{bin_code}"
            meta = _build_training_metadata(row, img_abs)

            res = upload_scan_to_drive(
                webhook_url=webhook_url,
                img_abs=img_abs,
                metadata=meta,
                subfolder=subfolder,
                token=token,
                post_fn=self._post_fn,
            )

            if res.get("ok"):
                base_name = os.path.basename(img_abs)
                is_protected = base_name in protected
                # 1) Cập nhật DB trước khi xóa ảnh local: nếu DB lỗi thì giữ lại ảnh để retry, tránh mất dữ liệu.
                updated_meta = db.update_scan_metadata(
                    row["id"],
                    {
                        "drive_file_id": res["file_id"],
                        "drive_url": res["url"],
                        "drive_meta_file_id": res.get("meta_file_id", ""),
                        "drive_subfolder": subfolder,
                        "drive_uploaded_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                        "local_deleted": False,
                        "protected_by_catalog": is_protected,
                    },
                    merge=True,
                    mark_reviewed=False,
                )
                if not updated_meta:
                    summary["failed"] += 1
                    continue
                protected_now = db.get_protected_image_basenames()
                is_protected = base_name in protected_now
                still_exists = db.get_scan_detail(row["id"]) is not None
                deleted = False
                if delete_local and not is_protected and still_exists:
                    # 2) Chỉ xóa local sau khi metadata Drive đã ghi thành công; nếu xóa lỗi thì cập nhật lại cờ.
                    try:
                        os.remove(img_abs)
                        deleted = True
                    except OSError:
                        deleted = False
                    if deleted:
                        try:
                            db.update_scan_metadata(row["id"], {"local_deleted": True}, merge=True, mark_reviewed=False)
                        except (sqlite3.Error, OSError, ValueError, TypeError, RuntimeError):
                            _LOG.warning(
                                "Đã xóa cache %s nhưng không cập nhật được cờ local_deleted cho scan #%s",
                                base_name, row.get("id"), exc_info=True,
                            )

                with self._lock:
                    self._fail_streak = 0
                    self._backoff_until = 0.0
                    self.uploaded_count += 1
                    if deleted:
                        self.deleted_count += 1
                    if is_protected:
                        self.protected_count += 1
                    self.last_error = ""

                summary["uploaded"] += 1
                if deleted:
                    summary["deleted"] += 1
                if is_protected:
                    summary["protected"] += 1

                del_note = "đã xóa cache máy" if deleted else ("giữ lại (ảnh kho sách)" if is_protected else "giữ cache máy")
                self._log(f"[Drive Cache] Đã tải {base_name} → {subfolder} ({del_note})")
            else:
                err_msg = str(res.get("error") or "Lỗi upload Drive")
                with self._lock:
                    self._fail_streak += 1
                    wait_s = min(60.0, 10.0 * (2 ** (self._fail_streak - 1)))
                    self._backoff_until = self._clock() + wait_s
                    self.failed_count += 1
                    self.last_error = err_msg
                summary["failed"] += 1
                self._log(f"[Cảnh báo] [Drive Cache] Tạm giữ cache trên máy (lỗi: {err_msg[:75]}). Thử lại sau {int(wait_s)}s.")
                break

        return summary

    def _run_loop(self):
        while not self._stop.is_set():
            self._wake.clear()
            try:
                res = self.process_once(max_files=10)
            except (sqlite3.Error, requests.RequestException, OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError) as e:
                res = {"skipped_reason": "exception"}
                with self._lock:
                    self.last_error = str(e)

            if self._stop.is_set():
                break

            reason = res.get("skipped_reason", "")
            if not self.enabled or not self.webhook_url or reason == "empty":
                wait_s = 15.0
            elif reason == "waiting_idle":
                wait_s = max(0.5, min(2.0, self.idle_remaining_sec() + 0.1))
            elif reason == "backoff":
                wait_s = 5.0
            elif res.get("preempted"):
                wait_s = max(1.0, self.idle_delay_sec)
            elif res.get("uploaded", 0) > 0:
                wait_s = 0.2
            else:
                wait_s = 5.0

            self._wake.wait(timeout=wait_s)

    def status_summary(self) -> dict:
        pending_cnt = 0
        try:
            db = self._db_getter()
            pending_cnt = len(db.list_pending_drive_uploads(limit=200))
        except (sqlite3.Error, OSError, ValueError, TypeError, AttributeError, RuntimeError):
            pending_cnt = 0
        with self._lock:
            return {
                "enabled": self.enabled,
                "configured": bool(self.webhook_url),
                "idle_delay_sec": self.idle_delay_sec,
                "delete_local": self.delete_local,
                "pending_count": pending_cnt,
                "uploaded_count": self.uploaded_count,
                "deleted_count": self.deleted_count,
                "protected_count": self.protected_count,
                "failed_count": self.failed_count,
                "last_error": self.last_error,
                "idle_remaining_sec": self.idle_remaining_sec(),
            }
