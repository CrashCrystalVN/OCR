# -*- coding: utf-8 -*-
import hashlib
import io
import os
import tempfile
import unittest
import zipfile
from unittest.mock import patch

import cv2
import numpy as np
from cryptography import x509

from booksort.hardware import camera_utils as cu
from booksort.hardware import phone_cam_server as pcs


class TestPhoneCamServer(unittest.TestCase):
    def test_tls_cert_upload_snapshot_mjpeg_and_camera_source_parsing(self):
        # 1. Tự tạo chứng chỉ TLS tự ký hợp lệ kèm SAN IP LAN & localhost
        with tempfile.TemporaryDirectory() as td:
            cert_p = os.path.join(td, "cert.pem")
            key_p = os.path.join(td, "key.pem")
            pcs.ensure_self_signed_cert(cert_p, key_p, lan_ips=["192.168.1.50"])
            self.assertTrue(os.path.isfile(cert_p))
            self.assertTrue(os.path.isfile(key_p))
            with open(cert_p, "rb") as f_cert:
                cert_obj = x509.load_pem_x509_certificate(f_cert.read())
            san = cert_obj.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
            self.assertIn("localhost", san.get_values_for_type(x509.DNSName))

        # 2. Upload ảnh JPEG hợp lệ -> /health, /snapshot.jpg, /video (MJPEG stream) hoạt động đúng
        relay = pcs.FrameRelayBuffer()
        app = pcs.create_phone_cam_app(relay)
        client = app.test_client()

        r_empty = client.get("/snapshot.jpg")
        self.assertEqual(r_empty.status_code, 503)

        r_bad = client.post("/upload", data=b"not-a-jpeg", content_type="image/jpeg")
        self.assertEqual(r_bad.status_code, 400)

        img = np.zeros((240, 320, 3), dtype=np.uint8)
        cv2.putText(img, "BOOK", (60, 130), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (255, 255, 255), 2)
        ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
        self.assertTrue(ok)
        jpg_bytes = buf.tobytes()

        r_up = client.post("/upload", data=jpg_bytes, content_type="image/jpeg")
        self.assertEqual(r_up.status_code, 200)
        up_json = r_up.get_json()
        self.assertTrue(up_json["ok"])
        self.assertEqual(up_json["width"], 320)
        self.assertEqual(up_json["height"], 240)

        r_hp = client.get("/health")
        self.assertEqual(r_hp.status_code, 200)
        hp = r_hp.get_json()
        self.assertTrue(hp["connected"])
        self.assertEqual(hp["width"], 320)
        self.assertEqual(hp["height"], 240)

        r_snap = client.get("/snapshot.jpg")
        self.assertEqual(r_snap.status_code, 200)
        self.assertEqual(r_snap.data, jpg_bytes)

        # Kiểm tra header & chunk đầu của MJPEG stream /video
        r_vid = client.get("/video", buffered=False)
        try:
            self.assertEqual(r_vid.status_code, 200)
            self.assertIn("multipart/x-mixed-replace", r_vid.headers.get("Content-Type", ""))
            first_chunk = next(r_vid.response)
            self.assertIn(b"--frame", first_chunk)
            self.assertIn(b"Content-Type: image/jpeg", first_chunk)
        finally:
            r_vid.close()

        # 3. Kiểm tra PhoneRelayCapture đọc thẳng từ RAM (không tốn overhead HTTP/GPU)
        cap = pcs.PhoneRelayCapture(relay)
        self.assertTrue(cap.isOpened())
        ok_read, frame = cap.read()
        self.assertTrue(ok_read)
        self.assertEqual(frame.shape[:2], (240, 320))
        ok_idle, empty_frame = cap.read()
        self.assertFalse(ok_idle)
        self.assertIsNone(empty_frame)
        cap.release()
        self.assertFalse(cap.isOpened())

        # 4. Kiểm tra parse_camera_source hỗ trợ cả chỉ số webcam lẫn URL stream
        self.assertEqual(cu.parse_camera_source("Phone Cam: http://127.0.0.1:8444/video"), "http://127.0.0.1:8444/video")
        self.assertEqual(cu.parse_camera_source("rtsp://192.168.1.20:8554/live"), "rtsp://192.168.1.20:8554/live")
        self.assertEqual(cu.parse_camera_source("2: HD Webcam"), 2)
        self.assertEqual(cu.parse_camera_source(1), 1)

        # 5. Trang web Phone Cam có tùy chọn 2K QHD và Crop ROI bìa sách
        r_idx = client.get("/")
        self.assertEqual(r_idx.status_code, 200)
        html = r_idx.get_data(as_text=True)
        self.assertIn("2560x1440", html)
        self.assertIn("sel-crop", html)
        self.assertIn("roi-guide", html)

    def test_adb_usb_tunnel_states_and_commands(self):
        from types import SimpleNamespace

        # 1. Kiểm tra find_adb_executable() phát hiện được adb.exe trong BOOKSORT_DATA_DIR/platform-tools/
        with tempfile.TemporaryDirectory() as fake_data_dir:
            fake_pt = os.path.join(fake_data_dir, "platform-tools")
            os.makedirs(fake_pt, exist_ok=True)
            fake_adb = os.path.join(fake_pt, "adb.exe")
            with open(fake_adb, "wb") as fh:
                fh.write(b"MZ-fake-adb")
            with patch.dict(os.environ, {"BOOKSORT_DATA_DIR": fake_data_dir}, clear=False):
                found = pcs.find_adb_executable()
            self.assertEqual(found, os.path.abspath(fake_adb))

            # 2. Chưa cắm thiết bị -> trả hướng dẫn tiếng Việt rõ ràng
            res_none = pcs.setup_adb_usb_tunnel(
                adb_path=found,
                auto_download=False,
                run_fn=lambda cmd: SimpleNamespace(returncode=0, stdout="List of devices attached\n\n", stderr=""),
            )
            self.assertFalse(res_none["ok"])
            self.assertIn("Gỡ lỗi USB", res_none["error"])

            # 3. Đang ở trạng thái unauthorized -> nhắc bấm Cho phép trên điện thoại
            res_unauth = pcs.setup_adb_usb_tunnel(
                adb_path=found,
                auto_download=False,
                run_fn=lambda cmd: SimpleNamespace(returncode=0, stdout="List of devices attached\nR58M123\tunauthorized\n", stderr=""),
            )
            self.assertFalse(res_unauth["ok"])
            self.assertIn("Cho phép gỡ lỗi USB", res_unauth["error"])

            # 4. Thiết bị đã cấp quyền -> chạy đúng reverse & am start mở trình duyệt
            seen_cmds = []

            def fake_run(cmd):
                seen_cmds.append(cmd)
                if cmd[1:] == ["devices"]:
                    return SimpleNamespace(returncode=0, stdout="List of devices attached\nR58M123\tdevice\n", stderr="")
                return SimpleNamespace(returncode=0, stdout="", stderr="")

            res_ok = pcs.setup_adb_usb_tunnel(http_port=8444, open_on_phone=True, adb_path=found, auto_download=False, run_fn=fake_run)
            self.assertTrue(res_ok["ok"])
            self.assertEqual(res_ok["serial"], "R58M123")
            self.assertEqual(res_ok["phone_url"], "http://localhost:8444/")
            self.assertTrue(res_ok["opened_on_phone"])
            self.assertEqual(seen_cmds[1][1:], ["-s", "R58M123", "reverse", "tcp:8444", "tcp:8444"])
            self.assertEqual(seen_cmds[2][1:4], ["-s", "R58M123", "shell"])

        # 5. download_official_adb kiểm tra SHA-256 tùy chọn và tính toàn vẹn ZIP
        with tempfile.TemporaryDirectory() as td:
            zbuf = io.BytesIO()
            with zipfile.ZipFile(zbuf, "w") as zf:
                zf.writestr("platform-tools/adb.exe", b"MZ-fake-adb")
                zf.writestr("platform-tools/AdbWinApi.dll", b"fake-dll")
                zf.writestr("platform-tools/AdbWinUsbApi.dll", b"fake-usb")
            raw_zip = zbuf.getvalue()
            good_sha = hashlib.sha256(raw_zip).hexdigest()

            class _Resp:
                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

                def read(self):
                    return raw_zip

            with patch.object(pcs.urllib.request, "urlopen", return_value=_Resp()):
                with patch.dict(os.environ, {"BOOKSORT_ADB_SHA256": "0" * 64}, clear=False):
                    with self.assertRaises(ValueError):
                        pcs.download_official_adb(td)
                with patch.dict(os.environ, {"BOOKSORT_ADB_SHA256": good_sha}, clear=False):
                    adb_path = pcs.download_official_adb(td)
                    self.assertTrue(os.path.isfile(adb_path))
                    with open(adb_path, "rb") as fh:
                        self.assertEqual(fh.read(), b"MZ-fake-adb")

    def test_phone_cam_token_rejects_query_upload_and_supports_fragment_header_and_cookie(self):
        relay = pcs.FrameRelayBuffer()
        app = pcs.create_phone_cam_app(relay, auth_token="cam-tok-123")
        client = app.test_client()
        lan_env = {"REMOTE_ADDR": "192.168.1.25"}

        img = np.zeros((160, 200, 3), dtype=np.uint8)
        ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
        self.assertTrue(ok)
        jpg_bytes = buf.tobytes()

        # 1. HTML trang phone đọc fragment #t= và xóa ngay qua history.replaceState, gửi X-Cam-Token
        r_page = client.get("/", environ_base=lan_env)
        self.assertEqual(r_page.status_code, 200)
        html = r_page.get_data(as_text=True)
        self.assertIn("window.location.hash", html)
        self.assertIn("history.replaceState", html)
        self.assertIn("X-Cam-Token", html)

        # 2. Từ chối ?t= trên POST /upload (cả loopback lẫn LAN)
        self.assertEqual(
            client.post("/upload?t=cam-tok-123", data=jpg_bytes, environ_base={"REMOTE_ADDR": "127.0.0.1"}).status_code,
            401,
        )
        self.assertEqual(
            client.post("/upload?t=cam-tok-123", data=jpg_bytes, environ_base=lan_env).status_code,
            401,
        )

        # 3. Chấp nhận header X-Cam-Token
        self.assertEqual(
            client.post(
                "/upload",
                data=jpg_bytes,
                headers={"X-Cam-Token": "cam-tok-123"},
                environ_base=lan_env,
            ).status_code,
            200,
        )

        # 4. POST /auth cấp cookie HttpOnly; SameSite=Strict và cho phép POST /upload bằng cookie
        cookie_client = app.test_client()
        self.assertEqual(
            cookie_client.post("/auth", headers={"X-Cam-Token": "wrong"}, environ_base=lan_env).status_code,
            401,
        )
        r_auth = cookie_client.post("/auth", headers={"X-Cam-Token": "cam-tok-123"}, environ_base=lan_env)
        self.assertEqual(r_auth.status_code, 200)
        set_cookie = r_auth.headers.get("Set-Cookie", "")
        self.assertIn("bs_cam_token=cam-tok-123", set_cookie)
        self.assertIn("HttpOnly", set_cookie)
        self.assertIn("SameSite=Strict", set_cookie)
        self.assertEqual(
            cookie_client.post("/upload", data=jpg_bytes, environ_base=lan_env).status_code,
            200,
        )

        # 5. GET /?t= sai bị từ chối 401; đúng chuyển hướng 302 + cookie
        bad_q = app.test_client().get("/?t=wrong", environ_base=lan_env)
        self.assertEqual(bad_q.status_code, 401)
        good_q = app.test_client().get("/?t=cam-tok-123", environ_base=lan_env)
        self.assertEqual(good_q.status_code, 302)
        self.assertEqual(good_q.headers.get("Location"), "/")
        self.assertIn("bs_cam_token=cam-tok-123", good_q.headers.get("Set-Cookie", ""))


if __name__ == "__main__":
    unittest.main()
