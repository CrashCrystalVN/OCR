# -*- coding: utf-8 -*-
"""Kiểm thử các bản vá bảo mật SSRF, xác thực PhoneCam, chống JPEG bomb và retry cache đĩa."""

import json
import os
import socket
import struct
import sys
import tempfile
import unittest
import urllib.parse
from types import SimpleNamespace
from unittest.mock import patch

import cv2
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from booksort.data import book_lookup as bl
from booksort.data import drive_cache_sync as dsync
from booksort.hardware import phone_cam_server as pcs


def _url_parts(url: str) -> tuple[str, str]:
    parsed = urllib.parse.urlsplit(str(url or ""))
    return (parsed.hostname or "").lower(), parsed.path or ""


def _make_valid_jpeg(w: int = 64, h: int = 64) -> bytes:
    img = np.zeros((h, w, 3), dtype=np.uint8)
    ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
    assert ok
    return buf.tobytes()


def _make_fake_jpeg_sof(w: int, h: int, pad_len: int = 140) -> bytes:
    # Tạo header JPEG SOI + SOF0 tối thiểu để kiểm tra kích thước SOF trước khi decode.
    sof_payload = struct.pack(">BHHB", 8, h, w, 3) + b"\x01\x11\x00\x02\x11\x01\x03\x11\x01"
    sof_seg = b"\xff\xc0" + struct.pack(">H", len(sof_payload) + 2) + sof_payload
    body = b"\xff\xd8" + sof_seg + (b"\x00" * max(0, pad_len - len(sof_seg) - 4)) + b"\xff\xd9"
    return body


class TestBookMetadataCacheRetry(unittest.TestCase):
    def test_dirty_kept_on_write_failure_and_flushed_on_retry(self):
        with tempfile.TemporaryDirectory() as td:
            cache_path = os.path.join(td, "book_cache.json")
            cache = bl.BookMetadataCache(path=cache_path)
            cache.put("Toán 10", {"found": True, "title": "Toán 10"})
            self.assertTrue(cache._dirty)

            # Lần 1: atomic_write_json trả False -> _dirty phải giữ nguyên True, dữ liệu không mất
            with patch.object(bl, "atomic_write_json", return_value=False) as m_write:
                cache.flush()
                self.assertEqual(m_write.call_count, 1)
                self.assertTrue(cache._dirty)
                self.assertIsNotNone(cache.get("Toán 10"))

            # Lần 1b: ném exception -> _dirty vẫn là True và retry tự động bị chặn ở _max_auto_retries
            with patch.object(bl, "atomic_write_json", side_effect=OSError("disk full")):
                for _ in range(6):
                    cache._write_disk_locked(from_timer=True)
                self.assertTrue(cache._dirty)
                # Hủy timer retry nếu còn để không chạy nền sau test
                if cache._save_timer is not None:
                    cache._save_timer.cancel()
                    cache._save_timer = None

            # Lần 2: flush() lúc đóng app vẫn thử ghi lại và thành công
            cache.flush()
            self.assertFalse(cache._dirty)
            self.assertTrue(os.path.isfile(cache_path))
            with open(cache_path, "r", encoding="utf-8") as fh:
                saved = json.load(fh)
            self.assertTrue(saved)


class TestSSRFHardening(unittest.TestCase):
    def test_is_safe_external_url_blocks_cgnat_internal_and_dns_rebinding(self):
        for bad in (
            "http://100.64.0.1/cover.jpg",
            "https://100.127.255.254/cover.jpg",
            "http://metadata.google.internal/computeMetadata/v1/",
            "http://printer.local/status",
            "https://127.0.0.1.nip.io/x.jpg",
            "http://[::ffff:100.64.0.1]/x.jpg",
        ):
            self.assertFalse(bl._is_safe_external_url(bad), bad)

        # Domain resolve về IP loopback phải bị chặn
        fake_loopback = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 0))]
        with patch("socket.getaddrinfo", return_value=fake_loopback):
            self.assertFalse(bl._is_safe_external_url("https://rebind.example.com/a.jpg"))

        # Lỗi DNS (socket.gaierror) hoặc trả danh sách rỗng phải FAIL-CLOSED (False)
        with patch("socket.getaddrinfo", side_effect=socket.gaierror("DNS failed")):
            self.assertFalse(bl._is_safe_external_url("https://nonexistent.example.com/a.jpg"))
        with patch("socket.getaddrinfo", return_value=[]):
            self.assertFalse(bl._is_safe_external_url("https://empty-dns.example.com/a.jpg"))

        # Domain resolve về IP công khai thực sự phải được phép
        fake_public = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))]
        with patch("socket.getaddrinfo", return_value=fake_public):
            self.assertTrue(bl._is_safe_external_url("https://example.com/a.jpg"))
            ok_res, ips = bl._resolve_and_validate_url("https://example.com/a.jpg")
            self.assertTrue(ok_res)
            self.assertEqual(ips, ["93.184.216.34"])

    def test_dl_thumb_blocks_redirect_to_loopback(self):
        seen_urls = []

        def fake_get(url, params=None, headers=None, timeout=None, allow_redirects=True):
            seen_urls.append((url, allow_redirects))
            host, path = _url_parts(url)
            if (host == "tiki.vn" or host.endswith(".tiki.vn")) and path == "/api/v2/products":
                return SimpleNamespace(
                    status_code=200,
                    json=lambda: {
                        "data": [
                            {
                                "id": 1,
                                "name": "Toán 10",
                                "original_price": 20000,
                                "thumbnail_url": "https://salt.tikicdn.com/cover.jpg",
                                "url_path": "toan-10",
                            }
                        ]
                    },
                )
            if host == "salt.tikicdn.com" and path == "/cover.jpg":
                return SimpleNamespace(
                    status_code=302,
                    headers={"Location": "http://127.0.0.1:8080/admin"},
                    content=b"",
                )
            if host == "127.0.0.1":
                raise AssertionError(f"Không bao giờ được theo redirect nội bộ: {url}")
            return SimpleNamespace(status_code=404, content=b"", json=lambda: {})

        img = np.full((80, 60, 3), 200, dtype=np.uint8)
        fake_public = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("139.177.246.200", 0))]
        with patch("socket.getaddrinfo", return_value=fake_public):
            res = bl.lookup_slims_web_match("Toán 10", img_bgr=img, get_fn=fake_get)
        self.assertTrue(res.get("found"))
        self.assertFalse(any(_url_parts(u)[0] == "127.0.0.1" for u, _ in seen_urls))
        thumb_calls = [ar for u, ar in seen_urls if _url_parts(u)[0] == "salt.tikicdn.com"]
        self.assertEqual(thumb_calls, [False])

    def test_safe_http_get_pins_resolved_ip_against_dns_rebinding(self):
        fake_public = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))]
        captured = {}

        def fake_send(self, request, **kwargs):
            adapter = self.get_adapter(request.url)
            host_params, pool_kwargs = adapter.build_connection_pool_key_attributes(request, verify=True)
            captured["request_url"] = request.url
            captured["pinned_host"] = host_params.get("host")
            captured["assert_hostname"] = pool_kwargs.get("assert_hostname")
            captured["server_hostname"] = pool_kwargs.get("server_hostname")
            captured["allow_redirects"] = kwargs.get("allow_redirects")
            return SimpleNamespace(status_code=200, headers={}, content=b"OK")

        with patch("socket.getaddrinfo", return_value=fake_public), patch.object(
            bl.requests.Session, "send", fake_send
        ):
            r = bl._safe_http_get(bl._HTTP_SESSION.get, "https://books.example.com/cover.jpg", timeout=1.0)

        self.assertIsNotNone(r)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(captured["request_url"], "https://books.example.com/cover.jpg")
        self.assertEqual(captured["pinned_host"], "93.184.216.34")
        self.assertEqual(captured["assert_hostname"], "books.example.com")
        self.assertEqual(captured["server_hostname"], "books.example.com")

    def test_drive_cache_sync_rejects_http_and_internal_urls_and_unsafe_redirects(self):
        with tempfile.TemporaryDirectory() as td:
            img_p = os.path.join(td, "scan.jpg")
            with open(img_p, "wb") as fh:
                fh.write(b"JPEG_BYTES")

            for bad_url in (
                "http://script.google.com/macros/s/demo/exec",
                "https://127.0.0.1/exec",
                "https://100.64.0.1/exec",
                "https://169.254.169.254/latest/meta-data",
                "https://metadata.google.internal/exec",
            ):
                r_ping = dsync.test_drive_webhook(bad_url, token="secret")
                self.assertFalse(r_ping["ok"], bad_url)
                r_up = dsync.upload_scan_to_drive(bad_url, img_p, {"ocr_text": "Test"}, token="secret")
                self.assertFalse(r_up["ok"], bad_url)

            # Fallback khi import book_lookup thất bại phải fail-closed (không fallback startswith("https://"))
            orig_import = __import__

            def fake_import(name, *args, **kwargs):
                if name == "book_lookup":
                    raise ImportError("simulated missing book_lookup")
                return orig_import(name, *args, **kwargs)

            with patch("builtins.__import__", side_effect=fake_import):
                self.assertFalse(dsync._is_safe_external_url("https://169.254.169.254/latest"))
                with patch("socket.getaddrinfo", side_effect=socket.gaierror("no dns")):
                    self.assertFalse(dsync._is_safe_external_url("https://unknown.invalid/exec"))

            fake_google = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("74.125.203.139", 0))]
            with patch("socket.getaddrinfo", return_value=fake_google):
                # Nhánh post_fn cũng phải ép allow_redirects=False và chặn redirect nội bộ/host lạ
                seen_allow_redirects = []

                def fake_post_redir(url, json=None, timeout=None, allow_redirects=True):
                    seen_allow_redirects.append(allow_redirects)
                    return SimpleNamespace(
                        status_code=302,
                        headers={"Location": "http://127.0.0.1:8080/admin"},
                    )

                r_postfn_bad = dsync.test_drive_webhook(
                    "https://script.google.com/macros/s/demo/exec", token="secret", post_fn=fake_post_redir
                )
                self.assertFalse(r_postfn_bad["ok"])
                self.assertEqual(seen_allow_redirects, [False])

                # Chặn redirect 302 từ Apps Script sang địa chỉ nội bộ hoặc host lạ
                with patch.object(
                    dsync.requests,
                    "post",
                    return_value=SimpleNamespace(
                        status_code=302,
                        headers={"Location": "http://127.0.0.1:8080/admin"},
                    ),
                ), patch.object(dsync.requests, "get", side_effect=AssertionError("Không được theo redirect nội bộ")):
                    r_bad_redir = dsync.test_drive_webhook("https://script.google.com/macros/s/demo/exec", token="secret")
                    self.assertFalse(r_bad_redir["ok"])

                # Cho phép redirect hợp lệ sang script.googleusercontent.com bằng GET không gửi lại token
                get_calls = []

                def fake_get(self, url, timeout=None, allow_redirects=False, headers=None, **kw):
                    get_calls.append((url, allow_redirects))
                    return SimpleNamespace(
                        status_code=200,
                        json=lambda: {"ok": True, "folder_id": "F1", "folder_name": "DriveFolder"},
                    )

                with patch.object(
                    dsync.requests.Session,
                    "post",
                    return_value=SimpleNamespace(
                        status_code=302,
                        headers={"Location": "https://script.googleusercontent.com/macros/echo?lib=1"},
                    ),
                ) as m_post, patch.object(dsync.requests.Session, "get", fake_get):
                    r_ok = dsync.test_drive_webhook("https://script.google.com/macros/s/demo/exec", token="secret")
                    self.assertTrue(r_ok["ok"])
                    self.assertEqual(m_post.call_args.kwargs.get("allow_redirects"), False)
                    self.assertEqual(get_calls, [("https://script.googleusercontent.com/macros/echo?lib=1", False)])


class TestPhoneCamAuthAndJpegBomb(unittest.TestCase):
    def test_upload_requires_token_on_loopback_and_empty_remote_addr_and_blocks_jpeg_bomb(self):
        relay = pcs.FrameRelayBuffer()
        app = pcs.create_phone_cam_app(relay, auth_token="secret-cam-token")
        client = app.test_client()
        jpg = _make_valid_jpeg()

        # 1. Thiếu token qua 127.0.0.1 hoặc REMOTE_ADDR="" đều bị từ chối 401
        self.assertEqual(
            client.post("/upload", data=jpg, environ_base={"REMOTE_ADDR": "127.0.0.1"}).status_code,
            401,
        )
        self.assertEqual(
            client.post("/upload", data=jpg, environ_base={"REMOTE_ADDR": ""}).status_code,
            401,
        )
        self.assertEqual(
            client.get("/snapshot.jpg", environ_base={"REMOTE_ADDR": ""}).status_code,
            401,
        )

        # 2. Từ chối token qua query ?t= trên POST /upload (chỉ chấp nhận header hoặc cookie HttpOnly)
        self.assertEqual(
            client.post("/upload?t=secret-cam-token", data=jpg, environ_base={"REMOTE_ADDR": "127.0.0.1"}).status_code,
            401,
        )
        self.assertEqual(
            client.post(
                "/upload",
                data=jpg,
                headers={"X-Cam-Token": "secret-cam-token"},
                environ_base={"REMOTE_ADDR": "127.0.0.1"},
            ).status_code,
            200,
        )
        self.assertEqual(
            client.post(
                "/upload",
                data=jpg,
                headers={"X-Auth-Token": "secret-cam-token"},
                environ_base={"REMOTE_ADDR": "127.0.0.1"},
            ).status_code,
            200,
        )
        self.assertEqual(
            client.post(
                "/upload",
                data=jpg,
                headers={"Authorization": "Bearer secret-cam-token"},
                environ_base={"REMOTE_ADDR": ""},
            ).status_code,
            200,
        )

        # 3. Từ chối JPEG decompression bomb vượt quá 16_000_000 pixel
        bomb_jpg = _make_fake_jpeg_sof(5000, 5000)
        r_bomb = client.post(
            "/upload",
            data=bomb_jpg,
            headers={"X-Auth-Token": "secret-cam-token"},
            environ_base={"REMOTE_ADDR": "127.0.0.1"},
        )
        self.assertEqual(r_bomb.status_code, 413)

        # 4. setup_adb_usb_tunnel tự gắn #t=<auth_token> (fragment) khi server đang chạy có auth_token
        found = pcs.find_adb_executable()
        if found:
            def fake_run(cmd):
                if cmd[1:] == ["devices"]:
                    return SimpleNamespace(returncode=0, stdout="List of devices attached\nDEV1\tdevice\n", stderr="")
                return SimpleNamespace(returncode=0, stdout="", stderr="")

            with patch.object(pcs, "get_phone_cam_info", return_value={"auth_token": "adb-tok-99"}):
                res = pcs.setup_adb_usb_tunnel(
                    http_port=8444, open_on_phone=True, adb_path=found, auto_download=False, run_fn=fake_run
                )
            self.assertTrue(res["ok"])
            self.assertEqual(res["phone_url"], "http://localhost:8444/#t=adb-tok-99")


if __name__ == "__main__":
    unittest.main()
