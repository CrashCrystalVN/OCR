# -*- coding: utf-8 -*-
"""Gemini vision model listing and availability probing helpers."""

from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor, as_completed
import copy
import json
import logging
import math
import os
import re
import threading
import time
import unicodedata

import cv2
import requests

from booksort.core import debug_logger as dbglog
from booksort.ocr import core as core
from booksort.vision.gemini_vision import (
    DEFAULT_GEMINI_MODEL,
    GEMINI_API_URL_TEMPLATE,
    GEMINI_MODELS_LIST_URL,
    _GEMINI_SESSION,
    _LOG,
    _NON_VISION_MODEL_TOKENS,
)



def _is_candidate_vision_model(model_id: str) -> bool:
    low = model_id.lower()
    if not low.startswith("gemini"):
        return False
    return not any(tok in low for tok in _NON_VISION_MODEL_TOKENS)


def list_gemini_models(api_key: str, timeout: float = 10.0, get_fn=None) -> dict:
    """Lấy toàn bộ danh sách model Gemini hỗ trợ generateContent từ API Google."""
    key = (api_key or "").strip()
    if not key:
        return {"ok": False, "models": [], "error": "Chưa cấu hình Google Gemini API Key."}

    req_get = get_fn or _GEMINI_SESSION.get
    headers = {"x-goog-api-key": key}
    found = []
    seen = set()
    page_token = None

    try:
        for _ in range(10):
            params = {"pageSize": 100}
            if page_token:
                params["pageToken"] = page_token
            resp = req_get(GEMINI_MODELS_LIST_URL, headers=headers, params=params, timeout=timeout)
            status = int(getattr(resp, "status_code", 500) or 500)
            try:
                data = resp.json()
            except (json.JSONDecodeError, ValueError, TypeError, AttributeError):
                data = {}
            if status >= 400:
                msg = f"HTTP {status}"
                if isinstance(data, dict) and isinstance(data.get("error"), dict):
                    msg = f"HTTP {status}: {data['error'].get('message', msg)}"
                return {"ok": False, "models": [], "error": msg}

            for m in data.get("models", []) if isinstance(data, dict) else []:
                if not isinstance(m, dict):
                    continue
                methods = m.get("supportedGenerationMethods") or []
                if "generateContent" not in methods:
                    continue
                name = str(m.get("name") or "").strip()
                if name.startswith("models/"):
                    name = name[len("models/"):].strip()
                if name and name not in seen and _is_candidate_vision_model(name):
                    seen.add(name)
                    found.append(name)

            page_token = data.get("nextPageToken") if isinstance(data, dict) else None
            if not page_token:
                break
    except requests.exceptions.Timeout:
        return {"ok": False, "models": [], "error": f"Hết thời gian tải danh sách model ({timeout:.1f}s)"}
    except (requests.RequestException, OSError, ValueError, TypeError, RuntimeError, AttributeError) as e:
        return {"ok": False, "models": [], "error": f"Lỗi tải danh sách model: {e}"}

    # Sắp xếp ưu tiên các model flash-lite / flash nhanh lên đầu
    def _rank(name: str):
        low = name.lower()
        if low == DEFAULT_GEMINI_MODEL:
            return (0, low)
        if "flash-lite" in low:
            return (1, low)
        if "flash" in low:
            return (2, low)
        return (3, low)

    found.sort(key=_rank)
    return {"ok": True, "models": found, "error": ""}


def _probe_single_model(api_key: str, model_id: str, timeout: float, post_fn) -> dict:
    """Ping nhẹ một model để xác nhận khả dụng thực tế (HTTP 200) và đo độ trễ (ms)."""
    url = GEMINI_API_URL_TEMPLATE.format(model=model_id)
    headers = {"x-goog-api-key": api_key, "Content-Type": "application/json"}
    payload = {
        "contents": [{"parts": [{"text": "OK"}]}],
        "generationConfig": {"maxOutputTokens": 4, "temperature": 0.0},
    }
    t0 = time.time()
    try:
        resp = post_fn(url, headers=headers, json=payload, timeout=timeout)
        elapsed_ms = int((time.time() - t0) * 1000)
        status = int(getattr(resp, "status_code", 500) or 500)
        if status == 200:
            return {"model": model_id, "ok": True, "status": 200, "latency_ms": elapsed_ms, "error": ""}
        err_msg = f"HTTP {status}"
        try:
            err_json = resp.json()
            if isinstance(err_json, dict) and isinstance(err_json.get("error"), dict):
                err_msg = f"HTTP {status}: {err_json['error'].get('message', err_msg)}"
        except (json.JSONDecodeError, ValueError, TypeError, AttributeError):
            _LOG.debug("Bỏ qua lỗi (%s:1997)", __name__, exc_info=True)
        return {"model": model_id, "ok": False, "status": status, "latency_ms": elapsed_ms, "error": err_msg}
    except requests.exceptions.Timeout:
        return {"model": model_id, "ok": False, "status": 408, "latency_ms": int((time.time() - t0) * 1000), "error": "Timeout"}
    except (requests.RequestException, OSError, ValueError, TypeError, RuntimeError, AttributeError) as e:
        return {"model": model_id, "ok": False, "status": 0, "latency_ms": int((time.time() - t0) * 1000), "error": str(e)}


def check_available_gemini_models(
    api_key: str,
    models: list = None,
    probe: bool = True,
    timeout: float = 8.0,
    max_workers: int = 6,
    get_fn=None,
    post_fn=None,
) -> dict:
    """
    Tự động liệt kê và kiểm tra song song toàn bộ model Gemini khả dụng cho API Key hiện tại.
    Trả về danh sách `available` đã sắp xếp từ nhanh nhất đến chậm nhất, kèm chi tiết từng model.
    """
    key = (api_key or "").strip()
    if not key:
        return {
            "ok": False,
            "available": [],
            "unavailable": [],
            "results": [],
            "fastest": "",
            "error": "Chưa cấu hình Google Gemini API Key.",
        }

    if models is None:
        listed = list_gemini_models(key, timeout=timeout, get_fn=get_fn)
        if not listed["ok"]:
            return {
                "ok": False,
                "available": [],
                "unavailable": [],
                "results": [],
                "fastest": "",
                "error": listed["error"],
            }
        candidates = listed["models"]
    else:
        candidates = [str(m).strip().replace("models/", "") for m in models if str(m).strip()]

    if not candidates:
        return {
            "ok": False,
            "available": [],
            "unavailable": [],
            "results": [],
            "fastest": "",
            "error": "Không tìm thấy model Gemini nào hỗ trợ generateContent.",
        }

    if not probe:
        return {
            "ok": True,
            "available": list(candidates),
            "unavailable": [],
            "results": [{"model": m, "ok": True, "status": 200, "latency_ms": 0, "error": ""} for m in candidates],
            "fastest": candidates[0],
            "error": "",
        }

    req_post = post_fn or _GEMINI_SESSION.post
    results = []
    workers = max(1, min(int(max_workers or 1), len(candidates)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = [pool.submit(_probe_single_model, key, m, timeout, req_post) for m in candidates]
        for fut in as_completed(futs):
            results.append(fut.result())

    ok_results = sorted([r for r in results if r["ok"]], key=lambda r: (r["latency_ms"], r["model"]))
    bad_results = sorted([r for r in results if not r["ok"]], key=lambda r: (r["status"], r["model"]))
    available = [r["model"] for r in ok_results]

    return {
        "ok": bool(available),
        "available": available,
        "unavailable": bad_results,
        "results": ok_results + bad_results,
        "fastest": available[0] if available else "",
        "error": "" if available else "Không có model nào phản hồi HTTP 200 cho API Key này.",
    }
