#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
phone_cam_server.py - Stream Camera Điện thoại qua PC (0% GPU, Không cần cài app ngoài).

Thay thế Camo Studio (vốn ngốn GPU vì render/encode/giải mã webcam ảo):
  - Điện thoại mở trình duyệt truy cập https://<IP_LAN>:8443/ (hoặc http://localhost:8444/ qua USB adb reverse).
  - Điện thoại gửi thẳng ảnh JPEG nhẹ qua Wi-Fi/USB tới PC (không dùng GPU PC).
  - PC phát luồng MJPEG chuẩn tại http://127.0.0.1:8444/video để BookSort AI mở trực tiếp.

Khởi chạy nhanh:
  python phone_cam_server.py
  python phone_cam_server.py --preview   (mở thêm cửa sổ xem thử trên PC)
"""

import argparse
import datetime
import hashlib
import hmac
import io
import ipaddress
import logging
import os
import secrets
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from flask import Flask, Response, jsonify, request
from werkzeug.serving import make_server

_LOG = logging.getLogger(__name__)

from booksort.core.paths import project_root as _project_root
BASE_DIR = _project_root()
DEFAULT_CERT_DIR = os.path.join(os.environ.get("BOOKSORT_DATA_DIR") or BASE_DIR, "backups")
DEFAULT_CERT_FILE = os.path.join(DEFAULT_CERT_DIR, "phone_cam_cert.pem")
DEFAULT_KEY_FILE = os.path.join(DEFAULT_CERT_DIR, "phone_cam_key.pem")


def get_lan_ips() -> list:
    """Liệt kê các địa chỉ IPv4 LAN khả dụng của máy PC để điện thoại kết nối qua Wi-Fi."""
    ips = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(0.2)
            s.connect(("8.8.8.8", 80))
            primary = s.getsockname()[0]
        if primary and not primary.startswith("127."):
            ips.append(primary)
    except OSError:
        _LOG.debug("Bỏ qua lỗi (%s:60)", __name__, exc_info=True)
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127.") and ip not in ips:
                ips.append(ip)
    except OSError:
        _LOG.debug("Bỏ qua lỗi (%s:67)", __name__, exc_info=True)
    return ips or ["127.0.0.1"]


def ensure_self_signed_cert(
    cert_path: str = DEFAULT_CERT_FILE,
    key_path: str = DEFAULT_KEY_FILE,
    lan_ips: list = None,
) -> tuple:
    """Tự tạo chứng chỉ TLS tự ký (kèm SAN localhost + IP LAN) để Safari/Chrome cấp quyền Camera."""
    os.makedirs(os.path.dirname(os.path.abspath(cert_path)), exist_ok=True)
    os.makedirs(os.path.dirname(os.path.abspath(key_path)), exist_ok=True)

    # Dùng lại nếu cả 2 tệp chứng chỉ còn hạn > 7 ngày
    if os.path.isfile(cert_path) and os.path.isfile(key_path):
        try:
            with open(cert_path, "rb") as f:
                cert_obj = x509.load_pem_x509_certificate(f.read())
            now_utc = datetime.datetime.now(datetime.timezone.utc)
            if cert_obj.not_valid_after_utc > now_utc + datetime.timedelta(days=7):
                return cert_path, key_path
        except (OSError, ValueError, TypeError, AttributeError):
            _LOG.debug("Bỏ qua lỗi (%s:89)", __name__, exc_info=True)

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name([
        x509.NameAttribute(NameOID.COMMON_NAME, "BookSortAI Phone Camera"),
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, "BookSort AI Local"),
    ])

    san_entries = [
        x509.DNSName("localhost"),
        x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
        x509.IPAddress(ipaddress.ip_address("192.168.137.1")),
    ]
    for raw_ip in (lan_ips if lan_ips is not None else get_lan_ips()):
        try:
            san_entries.append(x509.IPAddress(ipaddress.ip_address(str(raw_ip).strip())))
        except ValueError:
            _LOG.debug("Bỏ qua lỗi (%s:106)", __name__, exc_info=True)

    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=365))
        .add_extension(x509.SubjectAlternativeName(san_entries), critical=False)
        .sign(key, hashes.SHA256())
    )

    with open(key_path, "wb") as fk:
        fk.write(
            key.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.TraditionalOpenSSL,
                encryption_algorithm=serialization.NoEncryption(),
            )
        )
    if os.name != "nt":
        try:
            os.chmod(key_path, 0o600)
        except OSError:
            _LOG.debug("Không đặt được chmod 0600 cho %s", key_path, exc_info=True)
    with open(cert_path, "wb") as fc:
        fc.write(cert.public_bytes(serialization.Encoding.PEM))
    return cert_path, key_path


MAX_JPEG_PIXELS = 16_000_000


def _parse_jpeg_dimensions(jpeg_bytes: bytes) -> tuple:
    """Đọc nhanh chiều rộng x cao trực tiếp từ header JPEG SOF (0% CPU/GPU decode ảnh)."""
    if not jpeg_bytes or len(jpeg_bytes) < 4 or jpeg_bytes[:2] != b"\xff\xd8":
        return 0, 0
    i = 2
    n = len(jpeg_bytes)
    while i + 4 <= n:
        if jpeg_bytes[i] != 0xFF:
            i += 1
            continue
        while i < n and jpeg_bytes[i] == 0xFF:
            i += 1
        if i >= n:
            break
        marker = jpeg_bytes[i]
        i += 1
        if marker in (0xD8, 0xD9, 0x00) or (0xD0 <= marker <= 0xD7):
            continue
        if i + 2 > n:
            break
        seg_len = struct.unpack(">H", jpeg_bytes[i:i + 2])[0]
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF) and i + 7 <= n:
            h, w = struct.unpack(">HH", jpeg_bytes[i + 3:i + 7])
            return int(w), int(h)
        i += max(2, seg_len)
    return 0, 0


class FrameRelayBuffer:
    """Bộ đệm RAM giữ khung JPEG mới nhất từ điện thoại & phát lại tức thì cho BookSort AI."""

    def __init__(self):
        self._cond = threading.Condition()
        self._stop_event = threading.Event()
        self._frame = None
        self._seq = 0
        self._width = 0
        self._height = 0
        self._last_ts = 0.0
        self._fps_window = []
        self._fps = 0.0

    def stop(self) -> None:
        self._stop_event.set()
        with self._cond:
            self._cond.notify_all()

    def is_stopped(self) -> bool:
        return self._stop_event.is_set()

    def update(self, jpeg_bytes: bytes) -> dict:
        now = time.monotonic()
        w, h = _parse_jpeg_dimensions(jpeg_bytes)
        with self._cond:
            self._frame = jpeg_bytes
            self._seq += 1
            if w > 0 and h > 0:
                self._width = w
                self._height = h
            self._last_ts = now
            self._fps_window.append(now)
            cutoff = now - 2.0
            while self._fps_window and self._fps_window[0] < cutoff:
                self._fps_window.pop(0)
            span = (self._fps_window[-1] - self._fps_window[0]) if len(self._fps_window) >= 2 else 1.0
            self._fps = round((len(self._fps_window) - 1) / max(0.2, span), 1) if len(self._fps_window) >= 2 else 0.0
            self._cond.notify_all()
            return {"seq": self._seq, "fps": self._fps, "width": self._width, "height": self._height, "bytes": len(jpeg_bytes)}

    def wait_next(self, last_seq: int, timeout: float = 2.0):
        with self._cond:
            if self._seq <= last_seq and not self._stop_event.is_set():
                self._cond.wait(timeout=timeout)
            return self._frame, self._seq

    def latest(self):
        with self._cond:
            return self._frame, self._seq

    def stats(self) -> dict:
        with self._cond:
            age_ms = int((time.monotonic() - self._last_ts) * 1000) if self._last_ts else -1
            connected = bool(self._frame and 0 <= age_ms <= 5000)
            return {
                "ok": True,
                "service": "booksort-phone-cam",
                "connected": connected,
                "seq": self._seq,
                "fps": self._fps if connected else 0.0,
                "width": self._width,
                "height": self._height,
                "last_frame_age_ms": age_ms,
                "kb": round(len(self._frame) / 1024.0, 1) if self._frame else 0.0,
            }


PHONE_WEB_HTML = """<!doctype html>
<html lang="vi">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no" />
<title>BookSort AI • Camera Điện Thoại</title>
<style>
  :root{--bg:#0b0e14;--card:#151b26;--acc:#6366f1;--ok:#10b981;--warn:#f59e0b;--txt:#f1f5f9;--mut:#94a3b8}
  *{box-sizing:border-box;font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
  body{margin:0;background:var(--bg);color:var(--txt);display:flex;flex-direction:column;min-height:100vh;padding:12px;gap:10px}
  header{display:flex;justify-content:space-between;align-items:center;background:var(--card);padding:10px 14px;border-radius:12px}
  .pill{font-size:12px;font-weight:700;padding:4px 10px;border-radius:999px;background:#1e293b;color:var(--mut)}
  .pill.ok{background:rgba(16,185,129,.18);color:var(--ok)}
  .pill.err{background:rgba(245,158,11,.18);color:var(--warn)}
  .stage{position:relative;flex:1;min-height:240px;background:#000;border-radius:14px;overflow:hidden;display:flex;align-items:center;justify-content:center}
  video{width:100%;height:100%;object-fit:contain}
  #roi-guide{position:absolute;pointer-events:none;border:2px dashed #10b981;border-radius:8px;box-shadow:0 0 0 9999px rgba(0,0,0,.38);display:none}
  .controls{display:grid;grid-template-columns:1fr 1fr;gap:8px;background:var(--card);padding:12px;border-radius:12px}
  label{font-size:12px;color:var(--mut);display:flex;flex-direction:column;gap:4px}
  select,button{height:40px;border-radius:9px;border:1px solid #283246;background:#1d2536;color:var(--txt);padding:0 10px;font-size:14px;font-weight:600}
  input[type=range]{width:100%;accent-color:#10b981;height:28px}
  .btn-lock-on{background:#059669!important;border-color:#10b981!important;color:#fff!important}
  .btn-main{grid-column:span 2;background:var(--acc);border:none;font-size:15px}
  .btn-main.stop{background:#dc2626}
  .row{display:flex;gap:8px;grid-column:span 2}
  .row button{flex:1}
  .msg{font-size:12px;color:var(--mut);text-align:center;line-height:1.4}
</style>
</head>
<body>
  <header>
    <div><strong>BookSort Phone Cam</strong><div style="font-size:11px;color:var(--mut)">0% GPU Streamer</div></div>
    <span id="status-pill" class="pill">Chưa phát</span>
  </header>
  <div class="stage">
    <video id="vid" autoplay playsinline muted></video>
    <div id="roi-guide"></div>
  </div>
  <div class="controls">
    <button id="btn-toggle" class="btn-main">Bắt đầu truyền Camera</button>
    <div class="row">
      <button id="btn-flip">Đổi Cam (Sau/Trước)</button>
      <button id="btn-torch">Đèn Flash</button>
    </div>
    <div class="row">
      <button id="btn-focus">Khóa nét (Tắt AF)</button>
      <button id="btn-refocus">Lấy nét lại</button>
    </div>
    <div class="row">
      <button id="btn-shutter">Chống nhòe (Màn trập nhanh)</button>
    </div>
    <label id="ev-wrap" style="grid-column:span 2;display:none">
      <span>Bù phơi sáng (EV — giảm nhẹ để chống nhòe chuyển động): <strong id="ev-val">0.0</strong></span>
      <input id="rng-ev" type="range" min="-2" max="2" step="0.5" value="0" />
    </label>
    <label id="focus-wrap" style="grid-column:span 2;display:none">
      <span>Khoảng nét thủ công: <strong id="focus-val">--</strong></span>
      <input id="rng-focus" type="range" min="0" max="10" step="0.1" value="1" />
    </label>
    <label>Độ phân giải cảm biến
      <select id="sel-res">
        <option value="1280x720" selected>HD 1280×720 (Nhanh 15–20 FPS)</option>
        <option value="1920x1080">Full HD 1920×1080 (Ổn định)</option>
        <option value="2560x1440">2K QHD 2560×1440 (Siêu nét, chậm ~5 FPS)</option>
        <option value="960x540">960×540 (Mạng yếu)</option>
      </select>
    </label>
    <label>Crop ROI vừa bìa sách
      <select id="sel-crop">
        <option value="1.0" selected>Toàn khung 100% (Giữ trọn viền ROI)</option>
        <option value="0.8">Cắt gọn 80% (1.25×)</option>
        <option value="0.65">Vừa bìa sách 65% (1.5×)</option>
        <option value="0.5">Cận cảnh 50% (2.0×)</option>
        <option value="0.4">Siêu cận 40% (2.5×)</option>
      </select>
    </label>
    <label>Tốc độ (FPS)
      <select id="sel-fps">
        <option value="15" selected>15 FPS (Ổn định)</option>
        <option value="10">10 FPS (Tiết kiệm pin)</option>
        <option value="20">20 FPS (Mượt)</option>
        <option value="24">24 FPS (Tối đa)</option>
      </select>
    </label>
    <label>Chất lượng JPEG
      <select id="sel-q">
        <option value="0.82" selected>82% (Nét chữ nhỏ)</option>
        <option value="0.90">90% (Siêu nét 2K)</option>
        <option value="0.72">72% (Nhẹ băng thông)</option>
      </select>
    </label>
    <label style="grid-column:span 2">Góc xoay khung
      <select id="sel-rot">
        <option value="0" selected>0° (Bình thường)</option>
        <option value="90">90°</option>
        <option value="180">180° (Ngược đầu)</option>
        <option value="270">270°</option>
      </select>
    </label>
    <div id="info" class="msg" style="grid-column:span 2">Sẵn sàng HD 1280×720 Toàn khung 100% (15–20 FPS mượt cho băng tải). Đặt sách vào vùng camera rồi bấm Bắt đầu.</div>
  </div>
  <canvas id="cv" style="display:none"></canvas>
<script>
const vid = document.getElementById('vid'), cv = document.getElementById('cv'), ctx = cv.getContext('2d');
const pill = document.getElementById('status-pill'), info = document.getElementById('info'), roiGuide = document.getElementById('roi-guide');
const _hashParams = new URLSearchParams((window.location.hash || '').replace(/^#/, ''));
const _queryParams = new URLSearchParams(window.location.search || '');
const CAM_TOKEN = _hashParams.get('t') || _queryParams.get('t') || '';
if (window.location.hash && _hashParams.has('t')) {
  try { history.replaceState(null, '', '/'); } catch (_) {}
}
if (CAM_TOKEN) {
  fetch('/auth', { method: 'POST', headers: { 'X-Cam-Token': CAM_TOKEN } }).catch(() => {});
}
const btnToggle = document.getElementById('btn-toggle'), btnFlip = document.getElementById('btn-flip'), btnTorch = document.getElementById('btn-torch');
const btnFocus = document.getElementById('btn-focus'), btnRefocus = document.getElementById('btn-refocus');
const btnShutter = document.getElementById('btn-shutter'), evWrap = document.getElementById('ev-wrap'), rngEv = document.getElementById('rng-ev'), evVal = document.getElementById('ev-val');
const focusWrap = document.getElementById('focus-wrap'), rngFocus = document.getElementById('rng-focus'), focusVal = document.getElementById('focus-val');
let stream = null, running = false, facing = 'environment', torchOn = false, focusLocked = false, fastShutter = false, timer = null, inFlight = false, sentCount = 0, lastStatT = Date.now(), wakeLock = null;

function updateRoiGuide(){
  const frac = Math.min(1, Math.max(0.35, Number(document.getElementById('sel-crop').value) || 1));
  if (frac >= 0.99 || !vid.videoWidth || !vid.clientWidth) {
    roiGuide.style.display = 'none';
    return;
  }
  const stageW = vid.clientWidth, stageH = vid.clientHeight;
  const vRatio = vid.videoWidth / vid.videoHeight;
  const sRatio = stageW / stageH;
  let dispW = stageW, dispH = stageH;
  if (vRatio > sRatio) { dispH = stageW / vRatio; } else { dispW = stageH * vRatio; }
  roiGuide.style.width = Math.round(dispW * frac) + 'px';
  roiGuide.style.height = Math.round(dispH * frac) + 'px';
  roiGuide.style.display = 'block';
}
async function reqWakeLock(){
  try { if ('wakeLock' in navigator) wakeLock = await navigator.wakeLock.request('screen'); } catch(_) {}
}
async function applyFocusConstraint(mode, dist){
  if (!stream) return false;
  const track = stream.getVideoTracks()[0];
  if (!track || !track.applyConstraints) return false;
  const adv = [{ focusMode: mode }];
  if (mode === 'manual' && Number.isFinite(dist)) adv[0].focusDistance = dist;
  try {
    await track.applyConstraints({ advanced: adv });
    return true;
  } catch (_) {
    if (mode === 'manual') {
      try {
        await track.applyConstraints({ advanced: [{ focusMode: 'single-shot' }] });
        return true;
      } catch (__) {}
    }
    return false;
  }
}
function updateFocusBtn(){
  if (focusLocked) {
    btnFocus.textContent = 'Đã khóa nét';
    btnFocus.classList.add('btn-lock-on');
  } else {
    btnFocus.textContent = 'Khóa nét (Tắt AF)';
    btnFocus.classList.remove('btn-lock-on');
  }
}
async function setupFocusControls(){
  if (!stream) return;
  const track = stream.getVideoTracks()[0];
  const caps = (track && track.getCapabilities) ? (track.getCapabilities() || {}) : {};
  const sets = (track && track.getSettings) ? (track.getSettings() || {}) : {};
  if (caps.focusDistance && Number.isFinite(caps.focusDistance.min) && Number.isFinite(caps.focusDistance.max)) {
    rngFocus.min = caps.focusDistance.min;
    rngFocus.max = caps.focusDistance.max;
    rngFocus.step = caps.focusDistance.step || 0.05;
    const savedDist = parseFloat(localStorage.getItem('bs_focus_dist'));
    const curDist = Number.isFinite(savedDist) ? savedDist : (Number.isFinite(sets.focusDistance) ? sets.focusDistance : caps.focusDistance.min);
    rngFocus.value = curDist;
    focusVal.textContent = Number(curDist).toFixed(2);
    focusWrap.style.display = 'flex';
  } else {
    focusWrap.style.display = 'none';
  }
  focusLocked = localStorage.getItem('bs_focus_locked') === '1';
  updateFocusBtn();
  if (focusLocked) {
    const dist = parseFloat(rngFocus.value);
    await applyFocusConstraint('manual', dist);
  }
  await setupExposureAndTorch(caps, sets);
}
function updateShutterUi(){
  btnTorch.textContent = torchOn ? 'Tắt Flash' : 'Đèn Flash';
  btnTorch.classList.toggle('btn-lock-on', torchOn);
  btnShutter.textContent = fastShutter ? 'Chống nhòe: BẬT' : 'Chống nhòe (Màn trập nhanh)';
  btnShutter.classList.toggle('btn-lock-on', fastShutter);
}
async function applyExposureAndTorch(evOverride){
  if (!stream) return false;
  const track = stream.getVideoTracks()[0];
  if (!track || !track.applyConstraints) return false;
  const caps = (track.getCapabilities) ? (track.getCapabilities() || {}) : {};
  const adv = {};
  let hasAny = false;
  if ('torch' in caps) { adv.torch = torchOn; hasAny = true; }
  if (caps.exposureCompensation && Number.isFinite(caps.exposureCompensation.min) && Number.isFinite(caps.exposureCompensation.max)) {
    let targetEv = Number.isFinite(evOverride) ? evOverride : (fastShutter ? -0.7 : 0.0);
    targetEv = Math.max(caps.exposureCompensation.min, Math.min(caps.exposureCompensation.max, targetEv));
    adv.exposureCompensation = targetEv;
    rngEv.value = targetEv;
    evVal.textContent = Number(targetEv).toFixed(1);
    hasAny = true;
  }
  if (fastShutter && caps.exposureMode) {
    adv.exposureMode = 'continuous';
  }
  if (!hasAny) return false;
  try {
    await track.applyConstraints({ advanced: [adv] });
    return true;
  } catch (_) { return false; }
}
async function setupExposureAndTorch(caps, sets){
  if (caps && caps.exposureCompensation && Number.isFinite(caps.exposureCompensation.min) && Number.isFinite(caps.exposureCompensation.max)) {
    rngEv.min = caps.exposureCompensation.min;
    rngEv.max = caps.exposureCompensation.max;
    rngEv.step = caps.exposureCompensation.step || 0.25;
    const savedEv = parseFloat(localStorage.getItem('bs_ev'));
    const curEv = Number.isFinite(savedEv) ? savedEv : (Number.isFinite(sets.exposureCompensation) ? sets.exposureCompensation : 0.0);
    rngEv.value = curEv;
    evVal.textContent = Number(curEv).toFixed(1);
    evWrap.style.display = 'flex';
  } else {
    evWrap.style.display = 'none';
  }
  torchOn = localStorage.getItem('bs_torch_on') === '1';
  fastShutter = localStorage.getItem('bs_fast_shutter') === '1';
  updateShutterUi();
  if (torchOn || fastShutter) {
    const savedEv = parseFloat(localStorage.getItem('bs_ev'));
    await applyExposureAndTorch(Number.isFinite(savedEv) ? savedEv : undefined);
  }
}
async function toggleFocusLock(){
  if (!stream) return;
  focusLocked = !focusLocked;
  localStorage.setItem('bs_focus_locked', focusLocked ? '1' : '0');
  if (focusLocked) {
    const track = stream.getVideoTracks()[0];
    const sets = (track && track.getSettings) ? (track.getSettings() || {}) : {};
    const dist = Number.isFinite(sets.focusDistance) ? sets.focusDistance : parseFloat(rngFocus.value);
    if (Number.isFinite(dist)) {
      rngFocus.value = dist;
      focusVal.textContent = Number(dist).toFixed(2);
      localStorage.setItem('bs_focus_dist', String(dist));
    }
    const ok = await applyFocusConstraint('manual', dist);
    info.textContent = ok ? 'Đã khóa nét cố định (tắt Auto-Focus săn nét).' : 'Thiết bị không hỗ trợ khóa nét thủ công trên trình duyệt.';
  } else {
    await applyFocusConstraint('continuous');
    info.textContent = 'Đã bật lại Auto-Focus liên tục.';
  }
  updateFocusBtn();
}
async function startCam(){
  stopCam(false);
  const [rw, rh] = document.getElementById('sel-res').value.split('x').map(Number);
  try {
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        audio: false,
        video: { facingMode: { ideal: facing }, width: { ideal: rw }, height: { ideal: rh }, focusMode: { ideal: 'continuous' } }
      });
    } catch (_) {
      stream = await navigator.mediaDevices.getUserMedia({
        audio: false,
        video: { facingMode: { ideal: facing }, width: { ideal: rw }, height: { ideal: rh } }
      });
    }
    vid.srcObject = stream;
    await vid.play();
    updateRoiGuide();
    await setupFocusControls();
    await reqWakeLock();
    running = true;
    btnToggle.textContent = 'Dừng truyền Camera';
    btnToggle.classList.add('stop');
    pill.textContent = 'Đang kết nối...';
    pill.className = 'pill ok';
    scheduleLoop();
  } catch (e) {
    pill.textContent = 'Lỗi Camera';
    pill.className = 'pill err';
    info.textContent = 'Không mở được camera: ' + (e.message || e);
  }
}
function stopCam(resetBtn = true){
  running = false;
  if (timer) { clearInterval(timer); timer = null; }
  if (stream) { stream.getTracks().forEach(t => t.stop()); stream = null; }
  if (wakeLock) { try { wakeLock.release(); } catch(_) {} wakeLock = null; }
  if (resetBtn) {
    btnToggle.textContent = 'Bắt đầu truyền Camera';
    btnToggle.classList.remove('stop');
    pill.textContent = 'Đã dừng';
    pill.className = 'pill';
  }
}
function scheduleLoop(){
  if (timer) clearInterval(timer);
  const fps = Math.max(5, Number(document.getElementById('sel-fps').value) || 15);
  timer = setInterval(pushFrame, Math.round(1000 / fps));
}
async function pushFrame(){
  if (!running || inFlight || !vid.videoWidth) return;
  inFlight = true;
  try {
    const rot = Number(document.getElementById('sel-rot').value) || 0;
    const cropFrac = Math.min(1, Math.max(0.35, Number(document.getElementById('sel-crop').value) || 1));
    const vw = vid.videoWidth, vh = vid.videoHeight;
    const sw = Math.max(64, Math.round(vw * cropFrac));
    const sh = Math.max(64, Math.round(vh * cropFrac));
    const sx = Math.round((vw - sw) / 2);
    const sy = Math.round((vh - sh) / 2);
    if (rot === 90 || rot === 270) { cv.width = sh; cv.height = sw; } else { cv.width = sw; cv.height = sh; }
    ctx.save();
    ctx.translate(cv.width / 2, cv.height / 2);
    ctx.rotate(rot * Math.PI / 180);
    ctx.drawImage(vid, sx, sy, sw, sh, -sw / 2, -sh / 2, sw, sh);
    ctx.restore();
    const q = Number(document.getElementById('sel-q').value) || 0.82;
    const blob = await new Promise(res => cv.toBlob(res, 'image/jpeg', q));
    if (!blob) return;
    const headers = { 'Content-Type': 'image/jpeg' };
    if (CAM_TOKEN) headers['X-Cam-Token'] = CAM_TOKEN;
    const r = await fetch('/upload', { method: 'POST', headers, body: blob });
    if (r.ok) {
      sentCount++;
      const now = Date.now();
      if (now - lastStatT >= 1500) {
        const realFps = (sentCount * 1000 / (now - lastStatT)).toFixed(1);
        const kb = (blob.size / 1024).toFixed(0);
        const pct = Math.round(cropFrac * 100);
        pill.textContent = `${realFps} FPS • ${cv.width}×${cv.height}`;
        info.textContent = `Cảm biến ${vw}×${vh} → Crop ${pct}% (${cv.width}×${cv.height}, ${kb} KB/khung).`;
        sentCount = 0; lastStatT = now;
      }
    }
  } catch (e) {
    pill.textContent = 'Mất kết nối PC';
    pill.className = 'pill err';
  } finally {
    inFlight = false;
  }
}
btnToggle.onclick = () => running ? stopCam(true) : startCam();
btnFlip.onclick = () => { facing = (facing === 'environment') ? 'user' : 'environment'; if (running) startCam(); };
btnTorch.onclick = async () => {
  if (!stream) return;
  const track = stream.getVideoTracks()[0];
  try {
    torchOn = !torchOn;
    localStorage.setItem('bs_torch_on', torchOn ? '1' : '0');
    await track.applyConstraints({ advanced: [{ torch: torchOn }] });
    updateShutterUi();
    info.textContent = torchOn ? 'Đã bật đèn trợ sáng giảm nhòe chuyển động.' : 'Đã tắt đèn Flash.';
  } catch (_) {
    torchOn = false;
    localStorage.setItem('bs_torch_on', '0');
    updateShutterUi();
    info.textContent = 'Trình duyệt/thiết bị này chưa hỗ trợ điều khiển Flash từ web.';
  }
};
btnShutter.onclick = async () => {
  fastShutter = !fastShutter;
  localStorage.setItem('bs_fast_shutter', fastShutter ? '1' : '0');
  const nextEv = fastShutter ? -0.7 : 0.0;
  localStorage.setItem('bs_ev', String(nextEv));
  updateShutterUi();
  const ok = await applyExposureAndTorch(nextEv);
  info.textContent = fastShutter
    ? (ok ? 'Đã bật Chống nhòe (giảm EV ưu tiên tốc độ màn trập nhanh).' : 'Đã bật Chống nhòe (giữ khóa mức ưu tiên màn trập).')
    : 'Đã tắt Chống nhòe (phơi sáng tự động chuẩn).';
};
rngEv.oninput = async () => {
  const ev = parseFloat(rngEv.value);
  evVal.textContent = Number(ev).toFixed(1);
  localStorage.setItem('bs_ev', String(ev));
  fastShutter = ev < -0.1;
  localStorage.setItem('bs_fast_shutter', fastShutter ? '1' : '0');
  updateShutterUi();
  await applyExposureAndTorch(ev);
};
btnFocus.onclick = toggleFocusLock;
btnRefocus.onclick = async () => {
  if (!stream) return;
  await applyFocusConstraint('continuous');
  info.textContent = 'Đang lấy nét lại theo sách trên băng tải...';
  setTimeout(async () => {
    const track = stream && stream.getVideoTracks()[0];
    const sets = (track && track.getSettings) ? (track.getSettings() || {}) : {};
    if (Number.isFinite(sets.focusDistance)) {
      rngFocus.value = sets.focusDistance;
      focusVal.textContent = Number(sets.focusDistance).toFixed(2);
      localStorage.setItem('bs_focus_dist', String(sets.focusDistance));
    }
    focusLocked = true;
    localStorage.setItem('bs_focus_locked', '1');
    updateFocusBtn();
    await applyFocusConstraint('manual', parseFloat(rngFocus.value));
    info.textContent = 'Đã lấy nét xong và khóa nét cố định!';
  }, 450);
};
rngFocus.oninput = async () => {
  const dist = parseFloat(rngFocus.value);
  focusVal.textContent = Number(dist).toFixed(2);
  localStorage.setItem('bs_focus_dist', String(dist));
  focusLocked = true;
  localStorage.setItem('bs_focus_locked', '1');
  updateFocusBtn();
  await applyFocusConstraint('manual', dist);
};
document.getElementById('sel-res').onchange = () => { if (running) startCam(); };
document.getElementById('sel-crop').onchange = () => { updateRoiGuide(); };
document.getElementById('sel-fps').onchange = () => { if (running) scheduleLoop(); };
window.addEventListener('resize', updateRoiGuide);
vid.addEventListener('loadedmetadata', updateRoiGuide);
</script>
</body>
</html>
"""


def create_phone_cam_app(relay: FrameRelayBuffer = None, auth_token: str = None) -> Flask:
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = 6 * 1024 * 1024
    buf = relay or FrameRelayBuffer()
    app.relay_buffer = buf
    app.auth_token = str(auth_token or "").strip()

    @app.after_request
    def _phone_security_headers(resp):
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
        resp.headers.setdefault("Permissions-Policy", "camera=(self), microphone=()")
        resp.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; connect-src 'self'; media-src 'self' blob:; frame-ancestors 'none'",
        )
        resp.headers.setdefault("Cache-Control", "no-store")
        return resp

    def _extract_request_cam_token(allow_json: bool = False) -> str:
        got = str(
            request.headers.get("X-Cam-Token")
            or request.headers.get("X-Auth-Token")
            or request.cookies.get("bs_cam_token")
            or ""
        ).strip()
        if not got:
            auth_hdr = str(request.headers.get("Authorization") or "").strip()
            if auth_hdr.lower().startswith("bearer "):
                got = auth_hdr[7:].strip()
            elif auth_hdr:
                got = auth_hdr
        if not got and allow_json:
            body = request.get_json(silent=True)
            if isinstance(body, dict):
                got = str(body.get("token") or "").strip()
        return got

    auth_rate_lock = threading.Lock()
    auth_fails: dict[str, list[float]] = {}

    def _origin_same_host_ok() -> bool:
        sec_fetch = str(request.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if sec_fetch == "cross-site":
            return False
        origin = str(request.headers.get("Origin") or "").strip()
        if not origin:
            return True
        if origin.lower() == "null":
            return False
        import urllib.parse as _up
        try:
            parsed = _up.urlsplit(origin)
            return parsed.scheme.lower() in ("http", "https") and parsed.netloc.lower() == str(request.host or "").strip().lower()
        except ValueError:
            return False

    def _auth_rate_limited(remote: str) -> bool:
        now_m = time.monotonic()
        with auth_rate_lock:
            fails = [t for t in auth_fails.get(remote, []) if (now_m - t) < 60.0]
            if fails:
                auth_fails[remote] = fails
            else:
                auth_fails.pop(remote, None)
            return len(fails) >= 10

    def _note_auth_fail(remote: str) -> None:
        now_m = time.monotonic()
        with auth_rate_lock:
            if len(auth_fails) >= 256 and remote not in auth_fails:
                auth_fails.pop(next(iter(auth_fails)), None)
            lst = [t for t in auth_fails.get(remote, []) if (now_m - t) < 60.0]
            lst.append(now_m)
            auth_fails[remote] = lst

    @app.before_request
    def _lan_token_guard():
        tok = app.auth_token
        if request.path in ("/auth", "/upload") and not _origin_same_host_ok():
            return jsonify({"ok": False, "error": "Nguồn yêu cầu không hợp lệ (Origin bị từ chối)"}), 403
        if not tok:
            return None
        remote = str(request.remote_addr or "").strip()
        is_loopback = remote in ("127.0.0.1", "::1", "::ffff:127.0.0.1")
        # Không bao giờ tin remote == ""; và riêng POST /upload bắt buộc phải có token kể cả qua loopback.
        if is_loopback and request.path != "/upload":
            return None
        if request.method == "GET" and request.path == "/":
            qtok = str(request.args.get("t") or "").strip()
            if qtok and not hmac.compare_digest(qtok.encode("utf-8"), tok.encode("utf-8")):
                return jsonify({"ok": False, "error": "Cần mã xác thực Phone Cam hợp lệ"}), 401
            # Cho phép tải trang tĩnh để JS đọc #t=<tok> từ fragment (fragment không gửi lên server).
            return None
        if request.method == "POST" and request.path == "/auth":
            return None
        if _auth_rate_limited(remote or "unknown"):
            return jsonify({"ok": False, "error": "Quá nhiều lần xác thực thất bại, thử lại sau 60s"}), 429
        got = _extract_request_cam_token(allow_json=False)
        if not got or not hmac.compare_digest(got.encode("utf-8"), tok.encode("utf-8")):
            _note_auth_fail(remote or "unknown")
            return jsonify({"ok": False, "error": "Cần mã xác thực Phone Cam hợp lệ"}), 401
        return None

    @app.post("/auth")
    def auth_session():
        tok = app.auth_token
        if not tok:
            return jsonify({"ok": True})
        remote = str(request.remote_addr or "unknown").strip() or "unknown"
        if _auth_rate_limited(remote):
            return jsonify({"ok": False, "error": "Quá nhiều lần xác thực thất bại, thử lại sau 60s"}), 429
        got = _extract_request_cam_token(allow_json=True)
        if not got or not hmac.compare_digest(got.encode("utf-8"), tok.encode("utf-8")):
            _note_auth_fail(remote)
            return jsonify({"ok": False, "error": "Cần mã xác thực Phone Cam hợp lệ"}), 401
        with auth_rate_lock:
            auth_fails.pop(remote, None)
        resp = jsonify({"ok": True})
        resp.set_cookie(
            "bs_cam_token",
            tok,
            httponly=True,
            samesite="Strict",
            secure=bool(request.is_secure),
        )
        return resp

    @app.get("/")
    def phone_page():
        tok = app.auth_token
        qtok = str(request.args.get("t") or "").strip()
        if tok and qtok and hmac.compare_digest(qtok.encode("utf-8"), tok.encode("utf-8")):
            resp = Response("", status=302, headers={"Location": "/"})
            resp.set_cookie(
                "bs_cam_token",
                tok,
                httponly=True,
                samesite="Strict",
                secure=bool(request.is_secure),
            )
            return resp
        return Response(PHONE_WEB_HTML, mimetype="text/html; charset=utf-8")

    @app.post("/upload")
    def upload_frame():
        raw = request.get_data()
        if len(raw) > 6 * 1024 * 1024:
            return jsonify({"ok": False, "error": "Khung JPEG vượt quá 6 MB"}), 413
        if not raw or len(raw) < 128 or raw[:2] != b"\xff\xd8":
            return jsonify({"ok": False, "error": "Khung JPEG không hợp lệ"}), 400
        w, h = _parse_jpeg_dimensions(raw)
        if w <= 0 or h <= 0:
            return jsonify({"ok": False, "error": "Không đọc được kích thước JPEG hợp lệ"}), 400
        if (w * h) > MAX_JPEG_PIXELS:
            return jsonify({"ok": False, "error": "Kích thước ảnh JPEG vượt quá giới hạn 16 MP"}), 413
        info = buf.update(raw)
        return jsonify({"ok": True, **info})

    @app.get("/health")
    def health():
        return jsonify(buf.stats())

    @app.get("/snapshot.jpg")
    def snapshot():
        frame, _ = buf.latest()
        if not frame:
            return Response("Chưa có khung hình từ điện thoại", status=503)
        return Response(frame, mimetype="image/jpeg", headers={"Cache-Control": "no-store"})

    @app.get("/video")
    def mjpeg_video():
        def _gen():
            last_seq = 0
            while not buf.is_stopped():
                frame, seq = buf.wait_next(last_seq, timeout=2.0)
                if buf.is_stopped():
                    break
                if frame is not None and seq != last_seq:
                    last_seq = seq
                    header = (
                        b"--frame\r\n"
                        b"Content-Type: image/jpeg\r\n"
                        + f"Content-Length: {len(frame)}\r\n\r\n".encode("ascii")
                    )
                    yield header + frame + b"\r\n"

        return Response(
            _gen(),
            mimetype="multipart/x-mixed-replace; boundary=frame",
            headers={"Cache-Control": "no-store"},
        )

    return app


def start_phone_cam_servers(https_port: int = 8443, http_port: int = 8444, cert_dir: str = None, auth_token: str = None):
    """Khởi chạy đồng thời HTTPS (cho Wi-Fi iOS/Android có token phiên) và HTTP localhost (cho OpenCV / USB ADB)."""
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    relay = FrameRelayBuffer()
    tok = (auth_token if auth_token is not None else secrets.token_urlsafe(16)).strip()
    app = create_phone_cam_app(relay, auth_token=tok)
    lan_ips = get_lan_ips()
    use_cert_dir = cert_dir or os.path.join(os.environ.get("BOOKSORT_DATA_DIR") or BASE_DIR, "backups")
    cert_p, key_p = ensure_self_signed_cert(
        os.path.join(use_cert_dir, "phone_cam_cert.pem"),
        os.path.join(use_cert_dir, "phone_cam_key.pem"),
        lan_ips=lan_ips,
    )
    ssl_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ssl_ctx.load_cert_chain(certfile=cert_p, keyfile=key_p)

    srv_http = make_server("127.0.0.1", int(http_port), app, threaded=True)
    srv_https = make_server("0.0.0.0", int(https_port), app, threaded=True, ssl_context=ssl_ctx)

    threading.Thread(target=srv_http.serve_forever, daemon=True).start()
    threading.Thread(target=srv_https.serve_forever, daemon=True).start()
    frag_tok = f"#t={tok}" if tok else ""
    return {
        "relay": relay,
        "http_server": srv_http,
        "https_server": srv_https,
        "lan_ips": lan_ips,
        "https_port": int(https_port),
        "http_port": int(http_port),
        "auth_token": tok,
        "stream_url": f"http://127.0.0.1:{http_port}/video",
        "health_url": f"http://127.0.0.1:{http_port}/health",
        "usb_phone_url": f"http://localhost:{http_port}/{frag_tok}",
        "phone_urls": [f"https://{ip}:{https_port}/{frag_tok}" for ip in lan_ips],
    }


_BG_PHONE_INFO = None
_BG_PHONE_LOCK = threading.Lock()


def ensure_phone_cam_running(https_port: int = 8443, http_port: int = 8444, cert_dir: str = None) -> dict:
    """Khởi chạy nền Phone Cam Server (singleton an toàn luồng) bên trong ứng dụng BookSort AI."""
    global _BG_PHONE_INFO
    with _BG_PHONE_LOCK:
        if _BG_PHONE_INFO is None:
            _BG_PHONE_INFO = start_phone_cam_servers(https_port=https_port, http_port=http_port, cert_dir=cert_dir)
        return _BG_PHONE_INFO


def get_phone_cam_info():
    """Trả về thông tin Phone Cam Server đang chạy cùng tiến trình (hoặc None nếu chưa khởi chạy)."""
    return _BG_PHONE_INFO


def stop_phone_cam_servers():
    """Đóng các máy chủ Phone Cam nền sạch sẽ khi thoát ứng dụng."""
    global _BG_PHONE_INFO
    with _BG_PHONE_LOCK:
        info = _BG_PHONE_INFO
        _BG_PHONE_INFO = None
    if isinstance(info, dict):
        relay = info.get("relay")
        if relay is not None and hasattr(relay, "stop"):
            relay.stop()
        for k in ("http_server", "https_server"):
            srv = info.get(k)
            if srv is not None:
                try:
                    srv.shutdown()
                except (OSError, RuntimeError, AttributeError):
                    _LOG.debug("Bỏ qua lỗi (%s:793)", __name__, exc_info=True)
                try:
                    srv.server_close()
                except (OSError, RuntimeError, AttributeError):
                    _LOG.debug("Bỏ qua lỗi (%s:797)", __name__, exc_info=True)


class PhoneRelayCapture:
    """Bộ đọc khung hình tương thích cv2.VideoCapture, lấy thẳng bytes JPEG từ RAM không tốn GPU."""

    def __init__(self, relay: FrameRelayBuffer):
        import cv2
        import numpy as np

        self._cv2 = cv2
        self._np = np
        self._relay = relay
        self._opened = relay is not None
        self._last_seq = 0

    def isOpened(self) -> bool:
        return bool(self._opened and self._relay is not None)

    def set(self, prop_id, value) -> bool:
        return True

    def read(self):
        if not self.isOpened():
            return False, None
        raw, seq = self._relay.wait_next(self._last_seq, timeout=0.4)
        if not raw or seq == self._last_seq:
            return False, None
        self._last_seq = seq
        arr = self._np.frombuffer(raw, dtype=self._np.uint8)
        frame = self._cv2.imdecode(arr, self._cv2.IMREAD_COLOR)
        if frame is None or getattr(frame, "size", 0) == 0:
            return False, None
        return True, frame

    def release(self):
        self._opened = False


# ============================ TÍCH HỢP USB ANDROID ADB ============================
ADB_ZIP_URL = "https://dl.google.com/android/repository/platform-tools-latest-windows.zip"


def find_adb_executable() -> str | None:
    """Tìm adb.exe theo thứ tự: thư mục dữ liệu app, thư mục dự án, gói đóng gói PyInstaller, PATH & Android SDK."""
    candidates = []
    data_dir = os.environ.get("BOOKSORT_DATA_DIR", "").strip()
    if data_dir:
        candidates.append(os.path.join(data_dir, "platform-tools", "adb.exe"))
    candidates.append(os.path.join(BASE_DIR, "platform-tools", "adb.exe"))
    meipass = getattr(sys, "_MEIPASS", "")
    if meipass:
        candidates.append(os.path.join(meipass, "platform-tools", "adb.exe"))
    which_adb = shutil.which("adb")
    if which_adb:
        candidates.append(which_adb)
    candidates.extend([
        os.path.expandvars(r"%LOCALAPPDATA%\Android\Sdk\platform-tools\adb.exe"),
        os.path.expandvars(r"%USERPROFILE%\platform-tools\adb.exe"),
        r"C:\platform-tools\adb.exe",
        r"C:\Android\platform-tools\adb.exe",
    ])
    for c in candidates:
        if c and os.path.isfile(c):
            return os.path.abspath(c)
    return None


def download_official_adb(target_dir: str = None) -> str:
    """Tải bộ ADB chính thức của Google và giải nén đúng 3 file adb.exe + DLL cần thiết vào platform-tools/."""
    base = target_dir or (os.environ.get("BOOKSORT_DATA_DIR") or BASE_DIR)
    pt_dir = os.path.join(base, "platform-tools")
    os.makedirs(pt_dir, exist_ok=True)
    with urllib.request.urlopen(ADB_ZIP_URL, timeout=45) as resp:
        raw = resp.read()
    if len(raw) > 100 * 1024 * 1024:
        raise ValueError("Gói platform-tools vượt quá giới hạn 100 MB")
    digest = hashlib.sha256(raw).hexdigest()
    expected_sha = str(os.environ.get("BOOKSORT_ADB_SHA256") or "").strip().lower()
    if expected_sha and not hmac.compare_digest(expected_sha, digest):
        raise ValueError("SHA-256 gói platform-tools không khớp biến môi trường BOOKSORT_ADB_SHA256")
    _LOG.info("Đã tải platform-tools, SHA-256=%s", digest)
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        bad_member = zf.testzip()
        if bad_member:
            raise ValueError(f"Gói platform-tools bị hỏng tại {bad_member}")
        for name in zf.namelist():
            fn = os.path.basename(name)
            if fn in ("adb.exe", "AdbWinApi.dll", "AdbWinUsbApi.dll"):
                data = zf.read(name)
                if not data:
                    continue
                dst_p = os.path.join(pt_dir, fn)
                tmp_p = dst_p + ".tmp"
                with open(tmp_p, "wb") as out:
                    out.write(data)
                os.replace(tmp_p, dst_p)
    adb_p = os.path.join(pt_dir, "adb.exe")
    if not os.path.isfile(adb_p):
        raise FileNotFoundError("Không giải nén được adb.exe từ gói platform-tools")
    return adb_p


def parse_adb_devices(output: str) -> list:
    """Phân tích đầu ra `adb devices` thành danh sách [(serial, state), ...]."""
    res = []
    for line in str(output or "").splitlines():
        line = line.strip()
        if not line or line.lower().startswith("list of devices"):
            continue
        parts = line.split()
        if len(parts) >= 2:
            res.append((parts[0], parts[1].lower()))
    return res


def setup_adb_usb_tunnel(
    http_port: int = 8444,
    open_on_phone: bool = True,
    auto_download: bool = True,
    adb_path: str = None,
    run_fn=None,
    auth_token: str = None,
) -> dict:
    """
    Thiết lập cầu nối USB Android 1-click qua ADB:
      1. Tìm hoặc tự tải adb.exe chính thức nếu thiếu.
      2. Kiểm tra thiết bị đang cắm cáp & bật Gỡ lỗi USB (USB Debugging).
      3. Chạy `adb reverse tcp:<port> tcp:<port>`.
      4. Tự mở thẳng `http://localhost:<port>/` trên trình duyệt điện thoại.
    """
    adb_exe = adb_path or find_adb_executable()
    if not adb_exe and auto_download:
        try:
            adb_exe = download_official_adb()
        except (OSError, ValueError, zipfile.BadZipFile, urllib.error.URLError, RuntimeError) as e:
            return {
                "ok": False,
                "error": f"Không tìm thấy và không tải được ADB: {e}",
                "adb_path": "",
            }
    if not adb_exe:
        return {
            "ok": False,
            "error": "Chưa có adb.exe trong platform-tools/.",
            "adb_path": "",
        }

    def _default_run(cmd):
        kw = {
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "timeout": 12,
        }
        if os.name == "nt":
            kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        return subprocess.run(cmd, **kw)

    runner = run_fn or _default_run
    try:
        r_dev = runner([adb_exe, "devices"])
    except (OSError, subprocess.SubprocessError, ValueError, RuntimeError) as e:
        return {"ok": False, "error": f"Lỗi chạy ADB: {e}", "adb_path": adb_exe}

    devices = parse_adb_devices(getattr(r_dev, "stdout", ""))
    if not devices:
        return {
            "ok": False,
            "adb_path": adb_exe,
            "error": (
                "Chưa thấy điện thoại Android qua USB. Hãy cắm cáp truyền dữ liệu (không phải cáp sạc) "
                "và bật 'Gỡ lỗi USB (USB Debugging)' trong Tùy chọn nhà phát triển."
            ),
        }

    unauth = [s for s, st in devices if st == "unauthorized"]
    ready = [s for s, st in devices if st == "device"]
    if not ready:
        if unauth:
            return {
                "ok": False,
                "adb_path": adb_exe,
                "serial": unauth[0],
                "error": "Điện thoại đang chờ xác nhận: hãy bấm 'Cho phép gỡ lỗi USB' trên màn hình điện thoại rồi thử lại.",
            }
        return {
            "ok": False,
            "adb_path": adb_exe,
            "error": f"Thiết bị chưa sẵn sàng ({devices[0][0]}: {devices[0][1]}). Hãy kiểm tra lại cáp USB.",
        }

    serial = ready[0]
    r_rev = runner([adb_exe, "-s", serial, "reverse", f"tcp:{int(http_port)}", f"tcp:{int(http_port)}"])
    if getattr(r_rev, "returncode", 1) != 0:
        err = (getattr(r_rev, "stderr", "") or getattr(r_rev, "stdout", "") or "adb reverse failed").strip()
        return {"ok": False, "adb_path": adb_exe, "serial": serial, "error": f"Lỗi tạo tunnel USB: {err}"}

    eff_tok = str(auth_token if auth_token is not None else ((get_phone_cam_info() or {}).get("auth_token") or "")).strip()
    frag_tok = f"#t={eff_tok}" if eff_tok else ""
    phone_url = f"http://localhost:{int(http_port)}/{frag_tok}"
    opened = False
    if open_on_phone:
        r_open = runner([
            adb_exe, "-s", serial, "shell", "am", "start",
            "-a", "android.intent.action.VIEW", "-d", phone_url,
        ])
        opened = getattr(r_open, "returncode", 1) == 0

    return {
        "ok": True,
        "adb_path": adb_exe,
        "serial": serial,
        "phone_url": phone_url,
        "opened_on_phone": opened,
    }


def _run_preview_window(stream_url: str, relay: FrameRelayBuffer):
    import cv2

    cap = cv2.VideoCapture(stream_url)
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    win = "BookSort Phone Cam Preview (Nhan Q de thoat)"
    while True:
        ok, frame = cap.read()
        if ok and frame is not None:
            st = relay.stats()
            txt = f"{st['width']}x{st['height']} | {st['fps']} FPS | 0% GPU Relay"
            cv2.putText(frame, txt, (12, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.75, (16, 220, 120), 2)
            cv2.imshow(win, frame)
        else:
            time.sleep(0.05)
        if (cv2.waitKey(1) & 0xFF) in (ord("q"), ord("Q"), 27):
            break
    cap.release()
    cv2.destroyAllWindows()


def main():
    ap = argparse.ArgumentParser(description="BookSort AI - Stream Camera Điện Thoại 0% GPU")
    ap.add_argument("--https-port", type=int, default=8443)
    ap.add_argument("--http-port", type=int, default=8444)
    ap.add_argument("--preview", action="store_true", help="Mở thêm cửa sổ xem thử video trên PC")
    args = ap.parse_args()

    info = start_phone_cam_servers(https_port=args.https_port, http_port=args.http_port)
    print("================================================================")
    print("  BOOKSORT AI - CAMERA DIEN THOAI QUA PC (0% GPU STREAMING)")
    print("================================================================")
    print("1. Tren dien thoai (cung mang Wi-Fi), mo trinh duyet vao:")
    for u in info["phone_urls"]:
        print(f"   -> {u}")
    print("   (Neu trinh duyet bao chung chi tu ky: chon Nang cao -> Tiep tuc)")
    print("2. Hoac neu cam cap USB Android (khong can Wi-Fi):")
    print(f"   Chay: adb reverse tcp:{args.http_port} tcp:{args.http_port}")
    print(f"   Roi mo tren dien thoai: {info.get('usb_phone_url') or f'http://localhost:{args.http_port}/'}")
    print("3. Trong BookSort AI -> bam nut Tai lai Camera -> chon:")
    print(f"   Phone Cam: {info['stream_url']}")
    print("================================================================")

    if args.preview:
        _run_preview_window(info["stream_url"], info["relay"])
        return

    try:
        while True:
            time.sleep(3.0)
            st = info["relay"].stats()
            if st["connected"]:
                print(
                    f"\r[Dang phat] {st['width']}x{st['height']} | {st['fps']} FPS | {st['kb']} KB/khung   ",
                    end="",
                    flush=True,
                )
    except KeyboardInterrupt:
        print("\nDa tat Phone Cam Server.")


if __name__ == "__main__":
    main()
