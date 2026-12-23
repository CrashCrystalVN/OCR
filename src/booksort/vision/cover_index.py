# -*- coding: utf-8 -*-
"""
cover_index.py - Chỉ mục ảnh bìa cục bộ nhẹ (Local Visual Cover Index) chạy hoàn toàn trên CPU.

Cơ chế 2 bước (không cần PyTorch/GPU):
  1. Lọc nhanh bằng dHash (64-bit Hamming distance <= max_hamming).
  2. Xác minh hình học bằng ORB keypoints + BFMatcher + ratio test + RANSAC homography inliers
     để chịu được góc chụp nghiêng / ánh sáng webcam khác biệt mà không nhận nhầm giữa các lớp SGK.
"""

from __future__ import annotations

import logging
import os
import threading
from pathlib import Path
from typing import Any

import cv2
import numpy as np

_LOG = logging.getLogger(__name__)
_LOCK = threading.Lock()
_DEFAULT_INDEX_CACHE: dict[str, Any] = {"entries": [], "built": False}


def _dhash_64(img_gray: np.ndarray) -> int:
    small = cv2.resize(img_gray, (9, 8), interpolation=cv2.INTER_AREA)
    diff = small[:, 1:] > small[:, :-1]
    bits = 0
    for idx, val in enumerate(diff.flatten()):
        if val:
            bits |= 1 << idx
    return bits


def _hamming_64(a: int, b: int) -> int:
    return (int(a) ^ int(b)).bit_count()


def _to_gray(img_bgr: np.ndarray) -> np.ndarray | None:
    if img_bgr is None or getattr(img_bgr, "size", 0) == 0:
        return None
    if img_bgr.ndim == 2:
        return img_bgr
    if img_bgr.ndim == 3 and img_bgr.shape[2] == 4:
        return cv2.cvtColor(img_bgr, cv2.COLOR_BGRA2GRAY)
    return cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY)


def _resize_max(gray: np.ndarray, max_dim: int = 360) -> np.ndarray:
    h, w = gray.shape[:2]
    m = max(h, w)
    if m <= max_dim or m <= 0:
        return gray
    sc = max_dim / float(m)
    return cv2.resize(gray, (max(16, int(w * sc)), max(16, int(h * sc))), interpolation=cv2.INTER_AREA)


class LocalCoverIndex:
    """Chỉ mục bìa cục bộ in-memory hỗ trợ dHash + ORB verification."""

    def __init__(self, max_features: int = 320) -> None:
        self._orb = cv2.ORB_create(nfeatures=max_features) if hasattr(cv2, "ORB_create") else None
        self._matcher = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=False) if hasattr(cv2, "BFMatcher") else None
        self._entries: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self._orb_lock = threading.Lock()

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)

    def add_entry(self, img_bgr: np.ndarray, metadata: dict[str, Any]) -> bool:
        gray = _to_gray(img_bgr)
        if gray is None or self._orb is None:
            return False
        g_small = _resize_max(gray)
        h_val = _dhash_64(g_small)
        with self._orb_lock:
            kp, des = self._orb.detectAndCompute(g_small, None)
        if des is None or len(kp) < 8:
            return False
        entry = {
            "dhash": h_val,
            "kp_pts": np.float32([p.pt for p in kp]),
            "des": des,
            "meta": dict(metadata or {}),
        }
        with self._lock:
            self._entries.append(entry)
        return True

    def load_from_manifest(self, repo_root: str | os.PathLike[str], manifest_rel: str = "seed_covers/manifest.json") -> int:
        import json

        root = Path(repo_root)
        mp = root / manifest_rel
        if not mp.is_file():
            return 0
        try:
            items = json.loads(mp.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, ValueError, TypeError):
            _LOG.debug("Không đọc được manifest cover_index", exc_info=True)
            return 0
        if not isinstance(items, list):
            return 0
        added = 0
        for it in items:
            if not isinstance(it, dict):
                continue
            rel_p = str(it.get("path") or "").strip()
            if not rel_p:
                continue
            p = root / rel_p
            if not p.is_file():
                continue
            try:
                raw = np.fromfile(str(p), dtype=np.uint8)
                im = cv2.imdecode(raw, cv2.IMREAD_COLOR) if raw.size else None
            except (OSError, cv2.error, ValueError, TypeError):
                im = None
            if im is None:
                continue
            meta = {
                "title": str(it.get("clean_title") or it.get("title") or "").strip(),
                "grade_name": str(it.get("grade_name") or "").strip(),
                "source": str(it.get("source") or "local_cover_index").strip(),
                "path": str(rel_p),
            }
            if meta["title"] and self.add_entry(im, meta):
                added += 1
        return added

    def match(
        self,
        img_bgr: np.ndarray,
        max_hamming: int = 12,
        min_inliers: int = 18,
        ratio_thresh: float = 0.72,
    ) -> dict[str, Any] | None:
        gray = _to_gray(img_bgr)
        if gray is None or self._orb is None or self._matcher is None:
            return None
        g_small = _resize_max(gray)
        q_hash = _dhash_64(g_small)
        with self._orb_lock:
            q_kp, q_des = self._orb.detectAndCompute(g_small, None)
        if q_des is None or len(q_kp) < 8:
            return None
        q_pts = np.float32([p.pt for p in q_kp])

        with self._lock:
            entries = list(self._entries)
        if not entries:
            return None

        # Pre-filter by dHash distance first; keep top 8 nearest candidates
        scored = sorted(
            ((_hamming_64(q_hash, e["dhash"]), e) for e in entries),
            key=lambda x: x[0],
        )
        cands = [e for dist, e in scored[:8] if dist <= max_hamming]
        if not cands:
            return None

        best_inliers = 0
        best_entry = None
        for e in cands:
            try:
                matches = self._matcher.knnMatch(q_des, e["des"], k=2)
            except (cv2.error, ValueError, TypeError):
                continue
            good = []
            for pair in matches:
                if len(pair) == 2 and pair[0].distance < ratio_thresh * pair[1].distance:
                    good.append(pair[0])
            if len(good) < min_inliers:
                continue
            src_pts = q_pts[[m.queryIdx for m in good]].reshape(-1, 1, 2)
            dst_pts = e["kp_pts"][[m.trainIdx for m in good]].reshape(-1, 1, 2)
            _, mask = cv2.findHomography(src_pts, dst_pts, cv2.RANSAC, 5.0)
            inliers = int(mask.sum()) if mask is not None else 0
            if inliers > best_inliers:
                best_inliers = inliers
                best_entry = e

        if best_entry is None or best_inliers < min_inliers:
            return None
        out = dict(best_entry["meta"])
        out["inliers"] = best_inliers
        return out


def get_default_cover_index(repo_root: str | os.PathLike[str] | None = None) -> LocalCoverIndex:
    with _LOCK:
        idx = _DEFAULT_INDEX_CACHE.get("index")
        if idx is None:
            idx = LocalCoverIndex()
            _DEFAULT_INDEX_CACHE["index"] = idx
        if repo_root:
            resolved = str(Path(repo_root).resolve())
            if _DEFAULT_INDEX_CACHE.get("built_root") != resolved:
                loaded = idx.load_from_manifest(repo_root)
                if loaded > 0 or _DEFAULT_INDEX_CACHE.get("built_root") is None:
                    _DEFAULT_INDEX_CACHE["built_root"] = resolved
        return idx
