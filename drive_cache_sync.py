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
import sys
import threading
import time

import requests
import logging

_LOG = logging.getLogger(__name__)

BASE_DIR = os.environ.get("BOOKSORT_DATA_DIR") or os.path.dirname(os.path.abspath(__file__))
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
    except Exception:
        return default
    return max(MIN_IDLE_DELAY_SEC, min(MAX_IDLE_DELAY_SEC, v))


def test_drive_webhook(webhook_url: str, token: str = "", timeout: float = 12.0, post_fn=None) -> dict:
    """Kiểm tra kết nối tới Google Apps Script Web App bằng action=ping."""
    url = str(webhook_url or "").strip()
    if not url:
        return {"ok": False, "error": "Chưa nhập đường dẫn Drive Webhook (/exec)."}
    if not (url.startswith("https://") or url.startswith("http://")):
        return {"ok": False, "error": "URL Webhook phải bắt đầu bằng https://"}

    sender = post_fn or requests.post
    try:
        resp = sender(
            url,
            json={"action": "ping", "token": str(token or "").strip()},
            timeout=max(3.0, float(timeout or 12.0)),
            allow_redirects=True,
        )
    except Exception as e:
        return {"ok": False, "error": f"Lỗi kết nối Drive Webhook: {e}"}

    status = int(getattr(resp, "status_code", 0) or 0)
    if status != 200:
        return {"ok": False, "error": f"HTTP {status} từ Drive Webhook"}
    try:
        data = resp.json()
    except Exception:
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
    url = str(webhook_url or "").strip()
    if not url:
        return {"ok": False, "error": "Chưa cấu hình Drive Webhook URL"}
    if not img_abs or not os.path.isfile(img_abs):
        return {"ok": False, "error": f"Không tìm thấy file cache: {img_abs}"}

    try:
        with open(img_abs, "rb") as f:
            raw_bytes = f.read()
    except Exception as e:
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

    sender = post_fn or requests.post
    try:
        resp = sender(
            url,
            json=payload,
            timeout=max(5.0, float(timeout or 25.0)),
            allow_redirects=True,
        )
    except Exception as e:
        return {"ok": False, "error": f"Lỗi mạng khi tải lên Drive: {e}"}

    status = int(getattr(resp, "status_code", 0) or 0)
    if status != 200:
        return {"ok": False, "error": f"HTTP {status} khi tải lên Drive"}

    try:
        data = resp.json()
    except Exception:
        return {"ok": False, "error": "Phản hồi Drive Webhook không phải JSON hợp lệ"}

    if not isinstance(data, dict) or not data.get("ok"):
        return {"ok": False, "error": str((data or {}).get("error") or "Drive từ chối lưu file")}

    file_id = str(data.get("file_id") or "").strip()
    if not file_id:
        return {"ok": False, "error": "Drive không trả về file_id xác nhận"}

    if "size_bytes" in data and data["size_bytes"] is not None:
        try:
            remote_size = int(data["size_bytes"])
        except Exception:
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
            except Exception:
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
                        except Exception:
                            deleted = False
                            try:
                                db.update_scan_metadata(row["id"], {"local_deleted": False}, merge=True, mark_reviewed=False)
                            except Exception:
                                _LOG.debug("Không cập nhật lại được cờ local_deleted", exc_info=True)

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
            except Exception as e:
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
        except Exception:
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
