# -*- coding: utf-8 -*-
"""OpenRouter vision, Decisions API, and per-model cooldown/fallback client."""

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
    DECISION_MIN_CONFIDENCE,
    DEFAULT_DECISION_OPENROUTER_MODEL,
    DEFAULT_GEMINI_MODEL,
    DEFAULT_GEMINI_TIMEOUT,
    DEFAULT_MODE3_OPENROUTER_MODEL,
    DEFAULT_OPENROUTER_MODEL,
    EMPTY_BIN,
    MODEL_FALLBACK_POOL,
    OPENROUTER_API_URL,
    OPENROUTER_DECISIONS_URL,
    OPENROUTER_FALLBACK_POOL,
    OPENROUTER_LOCKED_RESPONSE_FORMAT,
    REJECT_BIN,
    STOP_BIN,
    VALID_BINS,
    _GEMINI_SESSION,
    _LOG,
    _MODEL_COOLDOWN_LOCK,
    _MODEL_COOLDOWN_UNTIL,
    _decision_model_candidates,
    _is_decision_model,
    build_gemini_vision_prompt,
    extract_and_encode_roi,
    parse_gemini_response,
)



def _split_api_keys(api_key: str) -> list[str]:
    """Tách chuỗi nhiều API key Google AI Studio (ngăn cách bởi dấu phẩy, chấm phẩy hoặc xuống dòng)."""
    return [k.strip() for k in re.split(r"[,;\n]+", str(api_key or "")) if k.strip()]


def _canonical_model_bucket(model_name: str) -> str:
    """Chuẩn hóa tên model về nhóm hạn mức RPM chung (vd: gemini-flash-lite-latest ~ gemini-3.5-flash-lite)."""
    m = str(model_name or "").strip().lower()
    if m.startswith("models/"):
        m = m[len("models/"):].strip()
    if m == "gemini-flash-lite-latest":
        return "gemini-3.5-flash-lite"
    return m


def reset_model_cooldowns() -> None:
    """Xóa toàn bộ bộ nhớ cooldown của các model Gemini."""
    with _MODEL_COOLDOWN_LOCK:
        _MODEL_COOLDOWN_UNTIL.clear()


def _model_cooldown_remaining(api_key: str, model_name: str, now: float = None) -> float:
    t_now = time.monotonic() if now is None else float(now)
    bkey = (str(api_key or "").strip(), _canonical_model_bucket(model_name))
    with _MODEL_COOLDOWN_LOCK:
        until = float(_MODEL_COOLDOWN_UNTIL.get(bkey, 0.0) or 0.0)
        if until <= t_now:
            if bkey in _MODEL_COOLDOWN_UNTIL:
                del _MODEL_COOLDOWN_UNTIL[bkey]
            return 0.0
        return until - t_now


def _mark_model_cooldown(api_key: str, model_name: str, sec: float, now: float = None) -> None:
    t_now = time.monotonic() if now is None else float(now)
    bkey = (str(api_key or "").strip(), _canonical_model_bucket(model_name))
    expiry = t_now + max(1.0, float(sec))
    with _MODEL_COOLDOWN_LOCK:
        prev = float(_MODEL_COOLDOWN_UNTIL.get(bkey, 0.0) or 0.0)
        _MODEL_COOLDOWN_UNTIL[bkey] = max(prev, expiry)


def _clear_model_cooldown(api_key: str, model_name: str) -> None:
    bkey = (str(api_key or "").strip(), _canonical_model_bucket(model_name))
    with _MODEL_COOLDOWN_LOCK:
        _MODEL_COOLDOWN_UNTIL.pop(bkey, None)


def _extract_openrouter_text(resp_json: dict) -> tuple[str, str]:
    """Trích xuất text từ payload JSON phản hồi chuẩn OpenAI/OpenRouter chat/completions."""
    if not isinstance(resp_json, dict):
        return "", "Phản hồi JSON không hợp lệ"
    if "error" in resp_json and resp_json["error"]:
        err_val = resp_json["error"]
        msg = (err_val.get("message") or str(err_val)) if isinstance(err_val, dict) else str(err_val)
        return "", msg
    choices = resp_json.get("choices")
    if not isinstance(choices, list) or not choices:
        return "", "OpenRouter trả về choices rỗng"
    c0 = choices[0] if isinstance(choices[0], dict) else {}
    msg_obj = c0.get("message") if isinstance(c0.get("message"), dict) else {}
    content = msg_obj.get("content")
    if isinstance(content, list):
        parts = [
            str(p.get("text", ""))
            for p in content
            if isinstance(p, dict) and p.get("type") in ("text", "output_text", None) and "text" in p
        ]
        joined = "\n".join(t for t in parts if t).strip()
    else:
        joined = str(content or "").strip()
    if not joined:
        return "", f"Phản hồi OpenRouter rỗng (finish_reason={c0.get('finish_reason', 'UNKNOWN')})"
    return joined, ""


def _build_candidate_models(primary_model: str, pool=None) -> list[str]:
    """Tạo danh sách xoay vòng gồm model chính + bể dự phòng, loại bỏ các bí danh trùng bucket RPM."""
    fallback = MODEL_FALLBACK_POOL if pool is None else pool
    primary = str(primary_model or DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL
    seen_buckets = {_canonical_model_bucket(primary)}
    out = [primary]
    for m in fallback:
        bk = _canonical_model_bucket(m)
        if bk not in seen_buckets:
            seen_buckets.add(bk)
            out.append(m)
    return out



def _classify_with_fallback_impl(
    keys: list[str],
    primary_model: str,
    timeout_s: float,
    call_once_fn,
    fallback_pool=None,
    default_bin: str = "PASS",
) -> dict:
    """Xoay vòng tự động qua bể model & bỏ qua tức thì model đang cooldown RPM (429/503/402/timeout)."""
    candidates = _build_candidate_models(primary_model, pool=fallback_pool)
    t_start = time.perf_counter()
    budget_s = max(1.5, float(timeout_s))
    deadline = t_start + budget_s
    if fallback_pool is OPENROUTER_FALLBACK_POOL:
        per_call_cap = 3.5
        primary_cap = 2.8 if len(candidates) > 1 else 3.5
    elif budget_s >= 6.0:
        per_call_cap = 3.5
        primary_cap = 3.5
    elif budget_s >= 5.5:
        per_call_cap = 3.2
        primary_cap = 3.2
    else:
        per_call_cap = 2.5
        primary_cap = 2.5
    primary_to = min(budget_s, primary_cap) if budget_s >= 4.0 else budget_s

    attempts = 0
    last_res = None
    soonest_rem = None

    for cur_model in candidates:
        now_m = time.monotonic()
        active_keys = []
        for k in keys:
            cd = _model_cooldown_remaining(k, cur_model, now=now_m)
            if cd > 0.0:
                soonest_rem = cd if soonest_rem is None else min(soonest_rem, cd)
            else:
                active_keys.append(k)
        if not active_keys:
            continue

        for k in active_keys:
            rem = deadline - time.perf_counter()
            if attempts > 0 and rem < 1.2:
                return last_res
            call_to = min(primary_to if attempts == 0 else per_call_cap, max(0.5, rem))
            attempts += 1
            res = call_once_fn(k, cur_model, call_to)
            last_res = res
            if res.get("ok"):
                _clear_model_cooldown(k, cur_model)
                return res

            status = int(res.get("status", 0) or 0)
            dcode = str(res.get("debug_code") or "")
            if status == 429:
                _mark_model_cooldown(k, cur_model, 60.0)
                continue
            if status == 503:
                _mark_model_cooldown(k, cur_model, 90.0)
                break
            if status in (401, 402):
                # Lỗi khóa hoặc hết credit toàn tài khoản: ngắn mạch ngay để không đốt thêm request.
                _mark_model_cooldown(k, cur_model, 300.0)
                return last_res
            if status == 404:
                _mark_model_cooldown(k, cur_model, 300.0)
                break
            if status == 400:
                _mark_model_cooldown(k, cur_model, 180.0)
                break
            if dcode == "ERR_GEMINI_TIMEOUT":
                _mark_model_cooldown(k, cur_model, 15.0)
                break
            return last_res

    if last_res is not None:
        return last_res

    wait_s = max(1, int(round(soonest_rem or 60.0)))
    prov_lbl = "OpenRouter" if (fallback_pool is OPENROUTER_FALLBACK_POOL) else "Gemini"
    return {
        "ok": False,
        "bin": default_bin,
        "title": "",
        "category": "",
        "subject": "",
        "grade": "",
        "confidence": 0.0,
        "via": f"{prov_lbl} tạm nghỉ RPM ({wait_s}s)",
        "error": f"Tất cả model {prov_lbl} đang tạm nghỉ hạn mức RPM (tự hồi sau ~{wait_s}s)",
        "debug_code": "ERR_GEMINI_HTTP_429",
        "status": 429,
        "crop": None,
        "box": None,
        "t_api_ms": 0,
        "raw_response": "",
    }


def classify_image_with_openrouter_decision(
    frame,
    api_key: str,
    mode_key: str = "mode1",
    custom_rules: dict = None,
    model_name: str = DEFAULT_DECISION_OPENROUTER_MODEL,
    timeout: float = DEFAULT_GEMINI_TIMEOUT,
    roi_mode: str = "auto",
    custom_roi=None,
    default_bin: str = "PASS",
    post_fn=None,
    scan_zone: str = "full",
    zone_frac: float = 0.52,
    subject_rules: dict = None,
    class_rules: dict = None,
) -> dict:
    """
    Phân loại sách siêu nhanh trên băng tải bằng OpenRouter Decisions API (`google/gemini-decision-1`):
    0 output tokens, trả xác suất chuẩn hóa cho từng tiêu chí và ánh xạ về '1R'/'2R'/'PASS'/'REJECT'/'EMPTY'/'STOP'.
    """
    t0 = time.time()
    keys = _split_api_keys(api_key or "")
    if not keys:
        return {
            "ok": False, "bin": default_bin, "title": "", "category": "", "subject": "", "grade": "",
            "confidence": 0.0, "via": "Thiếu OpenRouter Key", "error": "Chưa nhập OpenRouter API Key",
            "crop": None, "box": None, "t_api_ms": 0, "raw_response": "",
        }
    key = keys[0]
    model = (model_name or DEFAULT_DECISION_OPENROUTER_MODEL).strip() or DEFAULT_DECISION_OPENROUTER_MODEL

    jpeg_bytes, crop, box = extract_and_encode_roi(
        frame,
        roi_mode=roi_mode,
        custom_roi=custom_roi,
        max_dim=640,
        jpeg_quality=82,
        scan_zone=scan_zone,
        zone_frac=zone_frac,
    )
    if not jpeg_bytes:
        return {
            "ok": False, "bin": default_bin, "title": "", "category": "", "subject": "", "grade": "",
            "confidence": 0.0, "via": "Không có ảnh", "error": "Không trích xuất được ảnh ROI từ camera",
            "crop": crop, "box": box, "t_api_ms": int((time.time() - t0) * 1000), "raw_response": "",
        }

    b64_jpeg = base64.b64encode(jpeg_bytes).decode("ascii")
    questions: dict[str, dict] = {
        "is_empty": {
            "type": "noul",
            "instructions": "Is the conveyor scan zone completely empty with no book and no object on it?",
        },
        "is_book": {
            "type": "noul",
            "instructions": "Is the main object in the scan zone a book, textbook, workbook, comic, or printed volume (not a hand, tool, phone, bottle, or non-book item)?",
        },
        "grade": {
            "type": "choice",
            "instructions": "Which school grade is printed on this book cover?",
            "criteria": {
                "10": "Grade 10 (Lớp 10)",
                "11": "Grade 11 (Lớp 11)",
                "12": "Grade 12 (Lớp 12)",
                "other": "Other grades (1-9) or not a grade-specific school book (novel, comic, general book)",
            },
        },
        "subject": {
            "type": "choice",
            "instructions": "Which subject or book category does this book belong to?",
            "criteria": {
                "Toán": "Mathematics (Toán, Đại số, Hình học)",
                "Ngữ Văn": "Literature / Vietnamese (Ngữ văn)",
                "Tiếng Anh": "English (Tiếng Anh, Global Success)",
                "Vật Lí": "Physics (Vật lí / Vật lý)",
                "Hóa Học": "Chemistry (Hóa học)",
                "Sinh Học": "Biology (Sinh học)",
                "Lịch Sử": "History (Lịch sử)",
                "Địa Lí": "Geography (Địa lí / Địa lý)",
                "GDKT & PL": "Economics & Law Education (Giáo dục kinh tế và pháp luật)",
                "Tin Học": "Informatics / Computer Science (Tin học)",
                "Công Nghệ": "Technology (Công nghệ)",
                "GDQP & AN": "National Defense & Security Education (Giáo dục quốc phòng và an ninh)",
                "HĐTN & HN": "Experiential Activities & Career Guidance (Hoạt động trải nghiệm, hướng nghiệp)",
                "GD Thể Chất": "Physical Education (Giáo dục thể chất)",
                "Khác & Truyện": "Comics, novels, skills, foreign language other than English, or general books",
            },
        },
        "book_type": {
            "type": "choice",
            "instructions": "What exact edition/type is printed on the book cover?",
            "criteria": {
                "sgk": "Standard Vietnamese textbook (Sách giáo khoa / SGK, NOT Chuyên đề and NOT Bài tập)",
                "chuyen_de": "Special Topics textbook (Chuyên đề học tập printed on cover)",
                "sbt": "Workbook / Exercise book (Sách bài tập / Bài tập / SBT printed on cover)",
                "sgv": "Teacher's guide (Sách giáo viên / SGV printed on cover)",
                "other": "Novel, comic, manga, story, reference book, or non-textbook volume",
            },
        },
        "volume": {
            "type": "choice",
            "instructions": "Which volume number (Tập) is printed on the cover, if any?",
            "criteria": {
                "tap1": "Volume 1 (Tập 1 / Tập một / Tập I)",
                "tap2": "Volume 2 (Tập 2 / Tập hai / Tập II)",
                "none": "No volume number printed on cover",
            },
        },
        "series": {
            "type": "choice",
            "instructions": "Which textbook publisher series logo/name is printed on the cover, if any?",
            "criteria": {
                "kntt": "Kết nối tri thức với cuộc sống",
                "ctst": "Chân trời sáng tạo",
                "cd": "Cánh diều",
                "none": "Not one of the 3 textbook series above or unclear",
            },
        },
        "track": {
            "type": "choice",
            "instructions": "Which specific specialization, sub-track, or English textbook series is printed on the cover, if any?",
            "criteria": {
                "tin_ung_dung": "Định hướng Tin học ứng dụng (Applied Informatics printed on Tin học cover)",
                "khmt": "Định hướng Khoa học máy tính (Computer Science / KHMT printed on Tin học cover)",
                "cn_thiet_ke": "Thiết kế và Công nghệ (printed on Công nghệ 10 cover)",
                "cn_trong_trot": "Công nghệ trồng trọt (printed on Công nghệ 10 cover)",
                "cn_co_khi": "Công nghệ cơ khí (printed on Công nghệ 11 cover)",
                "cn_chan_nuoi": "Công nghệ chăn nuôi (printed on Công nghệ 11 cover)",
                "cn_dien_tu": "Công nghệ điện - điện tử (printed on Công nghệ 12 cover)",
                "cn_lam_thuy": "Công nghệ lâm nghiệp - thủy sản (printed on Công nghệ 12 cover)",
                "en_global_success": "Tiếng Anh Global Success",
                "en_friends_global": "Tiếng Anh Friends Global",
                "en_ilearn": "Tiếng Anh i-Learn Smart World",
                "en_bright": "Tiếng Anh Bright",
                "none": "No sub-track / specialization printed on cover or not applicable",
            },
        },
        "publisher_group": {
            "type": "choice",
            "instructions": "Which publisher or publishing group is printed on the cover?",
            "criteria": {
                "nxbgd": "NXB Giáo dục Việt Nam (Vietnam Education Publishing House)",
                "nxbdhsp": "NXB Đại học Sư phạm / NXB Đại học Quốc gia (Cánh diều / reference)",
                "nxb_tre_kd": "NXB Kim Đồng or NXB Trẻ (comics, manga, youth literature)",
                "nxb_vanhoc": "NXB Văn Học / NXB Hội Nhà Văn / Nhã Nam / NXB Tổng hợp TP.HCM",
                "foreign": "Foreign/international publisher (Penguin, Vintage, Cambridge, Oxford, etc.)",
                "other": "Other publisher or not visible on cover",
            },
        },
        "language": {
            "type": "choice",
            "instructions": "What is the primary language printed on the book cover?",
            "criteria": {
                "vi": "Vietnamese (Tiếng Việt)",
                "en": "English (Tiếng Anh)",
                "other": "Other language (Japanese, Chinese, French, Korean, etc.)",
            },
        },
    }

    if mode_key == "mode3":
        cr = custom_rules if isinstance(custom_rules, dict) else core.DEFAULT_CUSTOM_RULES
        b1n = str(cr.get("bin1_name") or "Ngăn 1").strip()
        b1d = str(cr.get("bin1_desc") or "").strip()
        b2n = str(cr.get("bin2_name") or "Ngăn 2").strip()
        b2d = str(cr.get("bin2_desc") or "").strip()
        b3n = str(cr.get("bin3_name") or "Ngăn 3").strip()
        b3d = str(cr.get("bin3_desc") or "").strip()
        ep = str(cr.get("extra_prompt") or "").strip()
        ep_note = f" Extra rule: {ep}" if ep else ""
        questions["route"] = {
            "type": "choice",
            "instructions": f"Decide which conveyor bin/action this item should take based on user rules.{ep_note}",
            "criteria": {
                "1R": f"Bin 1 ({b1n}): {b1d or b1n}",
                "2R": f"Bin 2 ({b2n}): {b2d or b2n}",
                "PASS": f"Bin 3 ({b3n}): {b3d or b3n}",
                "REJECT": "Reject / reverse conveyor if item violates rules, is excluded, or is a non-book item meant to be rejected",
                "STOP": "Stop conveyor immediately only if extra rules explicitly require stopping for this object",
            },
        }

    payload = {
        "model": model,
        "state": [{"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64_jpeg}"}}],
        "questions": questions,
    }
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
        "HTTP-Referer": "https://booksort.local",
        "X-Title": "BookSort AI",
    }
    sender = post_fn or _GEMINI_SESSION.post
    try:
        resp = sender(OPENROUTER_DECISIONS_URL, headers=headers, json=payload, timeout=float(timeout or DEFAULT_GEMINI_TIMEOUT))
        ms = int((time.time() - t0) * 1000)
        status = int(getattr(resp, "status_code", 500) or 500)
        if status >= 400:
            return {
                "ok": False, "status": status, "bin": default_bin, "title": "", "category": "", "subject": "", "grade": "",
                "confidence": 0.0, "via": f"Decision HTTP {status}", "error": f"HTTP {status}",
                "crop": crop, "box": box, "t_api_ms": ms, "raw_response": getattr(resp, "text", "")[:300],
            }
        rj = resp.json() if hasattr(resp, "json") else {}
        ans = rj.get("answers") or {}
        if not isinstance(ans, dict) or not ans:
            return {
                "ok": False, "bin": default_bin, "title": "", "category": "", "subject": "", "grade": "",
                "confidence": 0.0, "via": "Decision rỗng", "error": "Không có answers",
                "crop": crop, "box": box, "t_api_ms": ms, "raw_response": json.dumps(rj, ensure_ascii=False)[:300],
            }

        is_book_obj = ans.get("is_book")
        if not isinstance(is_book_obj, dict) or "noul" not in is_book_obj or not isinstance(is_book_obj.get("noul"), (int, float)):
            return {
                "ok": False, "bin": default_bin, "title": "", "category": "", "subject": "", "grade": "",
                "confidence": 0.0, "via": "Decision thiếu is_book",
                "error": "Thiếu trường khóa đầu ra bắt buộc: is_book.noul",
                "crop": crop, "box": box, "t_api_ms": ms, "raw_response": json.dumps(ans, ensure_ascii=False)[:300],
            }
        is_empty_obj = ans.get("is_empty") if isinstance(ans.get("is_empty"), dict) else {}
        p_empty = float(is_empty_obj.get("noul")) if isinstance(is_empty_obj.get("noul"), (int, float)) else 0.0
        p_book = float(is_book_obj["noul"])
        # Khóa đầu ra theo từng mode: chỉ bắt buộc trường mà mode thực sự dùng.
        # Mode 1/4 chỉ cần grade; mode 2/5 cần subject; mode 6 cần cả hai; mode 3 cần route.
        required_dec_keys = []
        if mode_key in ("mode1", "mode4", "mode6"):
            required_dec_keys.append("grade")
        if mode_key in ("mode2", "mode5", "mode6"):
            required_dec_keys.append("subject")
        if mode_key == "mode3":
            required_dec_keys.append("route")
        if p_empty < 0.65 and p_book >= 0.40:
            missing_dec = [rk for rk in required_dec_keys if not isinstance(ans.get(rk), dict) or not str((ans.get(rk) or {}).get("choice") or "").strip()]
            if missing_dec:
                return {
                    "ok": False, "bin": default_bin, "title": "", "category": "", "subject": "", "grade": "",
                    "confidence": 0.0, "via": "Decision thiếu trường cơ bản",
                    "error": f"Thiếu trường khóa đầu ra: {', '.join(missing_dec)}",
                    "crop": crop, "box": box, "t_api_ms": ms, "raw_response": json.dumps(ans, ensure_ascii=False)[:300],
                }
        gr_ans = ans.get("grade") or {}
        sb_ans = ans.get("subject") or {}
        bt_ans = ans.get("book_type") or {}
        vol_ans = ans.get("volume") or {}
        ser_ans = ans.get("series") or {}
        tr_ans = ans.get("track") or {}
        pub_ans = ans.get("publisher_group") or {}
        lang_ans = ans.get("language") or {}
        grade_val = str(gr_ans.get("choice") or "other").strip()
        subj_val = str(sb_ans.get("choice") or "Khác & Truyện").strip()
        grade_lbl = "Khác" if grade_val == "other" else grade_val
        conf_gr = float(gr_ans.get("confidence") or 0.0)
        conf_sb = float(sb_ans.get("confidence") or 0.0)
        book_type = str(bt_ans.get("choice") or "").strip().lower()
        conf_bt = float(bt_ans.get("confidence") or 0.0)
        vol_val = str(vol_ans.get("choice") or "none").strip().lower()
        conf_vol = float(vol_ans.get("confidence") or 0.0)
        ser_val = str(ser_ans.get("choice") or "none").strip().lower()
        conf_ser = float(ser_ans.get("confidence") or 0.0)
        track_val = str(tr_ans.get("choice") or "none").strip().lower()
        conf_tr = float(tr_ans.get("confidence") or 0.0)
        pub_grp = str(pub_ans.get("choice") or "other").strip().lower()
        conf_pub = float(pub_ans.get("confidence") or 0.0)
        lang_val = str(lang_ans.get("choice") or "vi").strip().lower()
        conf_lang = float(lang_ans.get("confidence") or 0.0)
        conf_rt = float((ans.get("route") or {}).get("confidence") or 0.0)

        # Ngưỡng tự tin: không định tuyến/bác bỏ theo Decision khi bằng chứng quá yếu.
        if p_empty < 0.65 and p_book >= 0.40:
            min_conf = DECISION_MIN_CONFIDENCE
            low_fields = []
            if mode_key in ("mode1", "mode4", "mode6") and conf_gr < min_conf:
                low_fields.append(f"grade={grade_val}({conf_gr:.2f})")
            if mode_key in ("mode2", "mode5", "mode6") and conf_sb < min_conf:
                low_fields.append(f"subject={subj_val}({conf_sb:.2f})")
            if mode_key == "mode3" and conf_rt < min_conf:
                low_fields.append(f"route({conf_rt:.2f})")
            if low_fields:
                return {
                    "ok": False, "bin": default_bin, "title": "", "category": "", "subject": "", "grade": "",
                    "confidence": 0.0, "via": "Decision chưa đủ tự tin",
                    "error": f"Decision confidence dưới ngưỡng {min_conf:.2f}: {', '.join(low_fields)}",
                    "crop": crop, "box": box, "t_api_ms": ms, "raw_response": json.dumps(ans, ensure_ascii=False)[:300],
                }

        track_label = ""
        publisher_label = ""
        lookup_query = ""
        needs_title_ocr = False

        if p_empty >= 0.65:
            out_bin = EMPTY_BIN
            conf = p_empty
            disp_title = ""
        elif p_book < 0.40:
            if mode_key == "mode3" and str((ans.get("route") or {}).get("choice") or "").upper() == STOP_BIN:
                out_bin = STOP_BIN
                conf = float((ans.get("route") or {}).get("confidence") or (1.0 - p_book))
            else:
                out_bin = REJECT_BIN
                conf = 1.0 - p_book
            disp_title = "Vật lạ (không phải sách)"
        else:
            base_name = subj_val if grade_lbl == "Khác" else f"{subj_val} {grade_lbl}".strip()
            disp_title = base_name
            if (grade_lbl != "Khác" or subj_val != "Khác & Truyện") and conf_bt >= 0.45:
                if book_type == "chuyen_de":
                    disp_title = f"Chuyên đề học tập {base_name}"
                elif book_type == "sbt":
                    disp_title = f"Bài tập {base_name}"
                elif book_type == "sgv":
                    disp_title = f"Sách giáo viên {base_name}"

            # Guard track theo đúng môn học để tránh ghép nhầm sang môn khác
            if conf_tr >= 0.50 and track_val != "none":
                if subj_val == "Tin Học" and track_val in ("tin_ung_dung", "khmt"):
                    track_label = {
                        "tin_ung_dung": "Định hướng Tin học ứng dụng",
                        "khmt": "Định hướng Khoa học máy tính",
                    }[track_val]
                elif subj_val == "Công Nghệ" and track_val.startswith("cn_"):
                    track_label = {
                        "cn_thiet_ke": "Thiết kế và Công nghệ",
                        "cn_trong_trot": "Công nghệ trồng trọt",
                        "cn_co_khi": "Công nghệ cơ khí",
                        "cn_chan_nuoi": "Công nghệ chăn nuôi",
                        "cn_dien_tu": "Công nghệ điện - điện tử",
                        "cn_lam_thuy": "Công nghệ lâm nghiệp - thủy sản",
                    }.get(track_val, "")
                elif subj_val == "Tiếng Anh" and track_val.startswith("en_"):
                    track_label = {
                        "en_global_success": "Global Success",
                        "en_friends_global": "Friends Global",
                        "en_ilearn": "i-Learn Smart World",
                        "en_bright": "Bright",
                    }.get(track_val, "")
            if track_label:
                disp_title = f"{disp_title} - {track_label}"

            if conf_vol >= 0.55:
                if vol_val == "tap1":
                    disp_title = f"{disp_title} - Tập 1"
                elif vol_val == "tap2":
                    disp_title = f"{disp_title} - Tập 2"
            if conf_ser >= 0.55:
                ser_lbl = {"kntt": "Kết nối tri thức", "ctst": "Chân trời sáng tạo", "cd": "Cánh diều"}.get(ser_val, "")
                if ser_lbl:
                    disp_title = f"{disp_title} ({ser_lbl})"

            if conf_pub >= 0.55:
                publisher_label = {
                    "nxbgd": "NXB Giáo dục Việt Nam",
                    "nxbdhsp": "NXB Đại học Sư phạm",
                    "nxb_tre_kd": "NXB Kim Đồng",
                    "nxb_vanhoc": "NXB Văn Học",
                }.get(pub_grp, "")

            needs_title_ocr = (subj_val == "Khác & Truyện")
            clean_q = re.sub(r"[()]", " ", disp_title)
            if publisher_label and publisher_label.lower() not in clean_q.lower():
                clean_q = f"{clean_q} {publisher_label}"
            lookup_query = re.sub(r"\s+", " ", clean_q).strip()
            if mode_key == "mode1":
                out_bin = {"10": "1R", "11": "2R", "12": "PASS"}.get(grade_val, REJECT_BIN)
                conf = conf_gr
            elif mode_key == "mode3":
                rt_ans = ans.get("route") or {}
                cand_bin = str(rt_ans.get("choice") or default_bin).upper()
                out_bin = cand_bin if cand_bin in (VALID_BINS + (REJECT_BIN, STOP_BIN)) else default_bin
                conf = float(rt_ans.get("confidence") or conf_sb)
            elif mode_key == "mode6":
                res_m6 = core.evaluate_mode6_decision(
                    subject=subj_val,
                    grade=grade_lbl,
                    raw_text=disp_title,
                    class_rules=class_rules,
                )
                out_bin = res_m6[0] if res_m6 else REJECT_BIN
                conf = min(conf_gr, conf_sb)
            elif mode_key == "mode2":
                nat_subjs = {"Toán", "Vật Lí", "Hóa Học", "Sinh Học", "Tin Học", "Công Nghệ"}
                soc_subjs = {"Ngữ Văn", "Lịch Sử", "Địa Lí", "GDKT & PL", "Tiếng Anh", "GDQP & AN", "HĐTN & HN", "GD Thể Chất"}
                if subj_val in nat_subjs:
                    out_bin = "1R"
                elif subj_val in soc_subjs:
                    out_bin = "2R"
                else:
                    out_bin = "PASS"
                conf = conf_sb
            elif mode_key == "mode4":
                out_bin = {"10": "1R", "11": "2R"}.get(grade_val, "PASS")
                conf = conf_gr
            elif mode_key == "mode5":
                res_m5 = core.fast_rule_2servo(disp_title, "mode5", subject_rules=subject_rules)
                out_bin = res_m5[0] if res_m5 else REJECT_BIN
                conf = conf_sb
            else:
                out_bin = default_bin
                conf = conf_sb

        return {
            "ok": True,
            "bin": out_bin,
            "title": disp_title,
            "category": subj_val,
            "subject": subj_val,
            "grade": grade_lbl,
            "book_type": book_type,
            "volume": vol_val,
            "series": ser_val,
            "track": track_val if track_label else "none",
            "publisher": publisher_label,
            "language": lang_val if conf_lang >= 0.45 else "vi",
            "lookup_query": lookup_query,
            "search_meta": {
                "subject": subj_val,
                "grade": grade_lbl,
                "book_type": book_type,
                "volume": vol_val,
                "series": ser_val,
                "track": track_val if track_label else "none",
                "track_label": track_label,
                "publisher": publisher_label,
                "language": lang_val if conf_lang >= 0.45 else "vi",
                "needs_title_ocr": needs_title_ocr,
            },
            "output_locked": True,
            "confidence": round(float(conf or 0.0), 4),
            "via": f"OpenRouter Decision ({model})",
            "error": "",
            "crop": crop,
            "box": box,
            "t_api_ms": ms,
            "raw_response": json.dumps(ans, ensure_ascii=False)[:400],
        }
    except (requests.RequestException, OSError, json.JSONDecodeError, ValueError, TypeError, KeyError, AttributeError, RuntimeError) as e:
        return {
            "ok": False, "status": 0, "bin": default_bin, "title": "", "category": "", "subject": "", "grade": "",
            "confidence": 0.0, "via": "Decision Lỗi", "error": str(e),
            "crop": crop, "box": box, "t_api_ms": int((time.time() - t0) * 1000), "raw_response": "",
        }


def classify_image_with_openrouter(
    frame,
    api_key: str,
    mode_key: str = "mode1",
    custom_rules: dict = None,
    model_name: str = DEFAULT_OPENROUTER_MODEL,
    timeout: float = DEFAULT_GEMINI_TIMEOUT,
    roi_mode: str = "auto",
    custom_roi=None,
    default_bin: str = "PASS",
    post_fn=None,
    scan_zone: str = "full",
    zone_frac: float = 0.52,
    subject_rules: dict = None,
    class_rules: dict = None,
) -> dict:
    """
    Chụp vùng ROI từ frame, mã hóa JPEG/Base64 và gọi OpenRouter Vision API (Qwen 3.7 Flash, Gemini, Gemma 4...).
    Tự động tắt reasoning để phản hồi nhanh & xoay vòng model dự phòng khi gặp 429/503/402.
    """
    t0 = time.time()
    key = (api_key or "").strip()
    model = (model_name or DEFAULT_OPENROUTER_MODEL).strip() or DEFAULT_OPENROUTER_MODEL
    if mode_key == "mode3" and _is_decision_model(model):
        # Mode 3 (Tùy chỉnh AI) cần hiểu ngữ nghĩa/màu bìa/NXB chi tiết -> luôn dùng Gemma 4 26B A4B thay cho Decision
        model = DEFAULT_MODE3_OPENROUTER_MODEL
    if _is_decision_model(model):
        last_dec = None
        dec_keys = _split_api_keys(key)
        for dk in (dec_keys or [key]):
            for dec_model in _decision_model_candidates(model):
                if _model_cooldown_remaining(dk, dec_model) > 0:
                    continue
                dec_res = classify_image_with_openrouter_decision(
                    frame=frame,
                    api_key=dk,
                    mode_key=mode_key,
                    custom_rules=custom_rules,
                    model_name=dec_model,
                    timeout=timeout,
                    roi_mode=roi_mode,
                    custom_roi=custom_roi,
                    default_bin=default_bin,
                    post_fn=post_fn,
                    scan_zone=scan_zone,
                    zone_frac=zone_frac,
                    subject_rules=subject_rules,
                    class_rules=class_rules,
                )
                if dec_res.get("ok"):
                    _clear_model_cooldown(dk, dec_model)
                    return dec_res
                d_status = int(dec_res.get("status", 0) or 0)
                if d_status in (401, 402):
                    _mark_model_cooldown(dk, dec_model, 300.0)
                    return dec_res
                if d_status in (429, 503):
                    _mark_model_cooldown(dk, dec_model, 60.0)
                last_dec = dec_res
        if last_dec is not None and not last_dec.get("ok"):
            return last_dec
        return {
            "ok": False, "bin": default_bin, "title": "", "category": "", "subject": "", "grade": "",
            "confidence": 0.0, "via": "Decision tạm nghỉ", "error": "Các Decision model đang trong thời gian chờ cooldown",
            "crop": None, "box": None, "t_api_ms": 0, "raw_response": "",
        }
    try:
        timeout_s = float(timeout)
        if not math.isfinite(timeout_s):
            timeout_s = DEFAULT_GEMINI_TIMEOUT
        timeout_s = min(120.0, max(1.0, timeout_s))
    except (TypeError, ValueError):
        timeout_s = DEFAULT_GEMINI_TIMEOUT

    if not key:
        return {
            "ok": False, "bin": default_bin, "title": "", "category": "", "subject": "", "grade": "",
            "confidence": 0.0, "via": "Thiếu OpenRouter Key", "error": "Chưa nhập OpenRouter API Key",
            "crop": None, "box": None, "t_api_ms": 0, "raw_response": "",
        }

    is_qwen4 = "qwen4" in model.lower()
    jpeg_bytes, crop, box = extract_and_encode_roi(
        frame,
        roi_mode=roi_mode,
        custom_roi=custom_roi,
        max_dim=896 if is_qwen4 else (768 if mode_key == "mode3" else 576),
        jpeg_quality=88 if is_qwen4 else 82,
        scan_zone=scan_zone,
        zone_frac=zone_frac,
        min_dim=512 if is_qwen4 else 0,
        sharpen=is_qwen4,
    )
    if not jpeg_bytes:
        return {
            "ok": False, "bin": default_bin, "title": "", "category": "", "subject": "", "grade": "",
            "confidence": 0.0, "via": "Không có ảnh", "error": "Không trích xuất được ảnh ROI từ camera",
            "crop": crop, "box": box, "t_api_ms": int((time.time() - t0) * 1000), "raw_response": "",
        }

    prompt = build_gemini_vision_prompt(mode_key=mode_key, custom_rules=custom_rules, subject_rules=subject_rules, class_rules=class_rules)
    b64_jpeg = base64.b64encode(jpeg_bytes).decode("ascii")
    img_url_obj = {"url": f"data:image/jpeg;base64,{b64_jpeg}"}
    if is_qwen4:
        img_url_obj["detail"] = "high"
        messages = [
            {"role": "system", "content": prompt},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Phân loại ảnh bìa sách này theo quy tắc trên và trả về đúng 1 JSON."},
                    {"type": "image_url", "image_url": img_url_obj},
                ],
            },
        ]
    else:
        messages = [{
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": img_url_obj},
            ],
        }]
    sender = post_fn or _GEMINI_SESSION.post
    mode_entry = core.MODES.get(mode_key, core.MODES["mode1"]) if isinstance(mode_key, str) else core.MODES["mode1"]
    if mode_key == "mode5" and hasattr(core, "build_mode5_bins"):
        bins_dict = core.build_mode5_bins(subject_rules if subject_rules is not None else mode_entry.get("subject_rules"))
    elif mode_key == "mode6" and hasattr(core, "build_mode6_bins"):
        bins_dict = core.build_mode6_bins(class_rules if class_rules is not None else mode_entry.get("class_rules"))
    else:
        bins_dict = mode_entry["bins"]

    def _call_once(cur_key: str, cur_model: str, cur_timeout: float) -> dict:
        t_call = time.time()
        headers = {
            "Authorization": f"Bearer {cur_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "https://booksort.local",
            "X-Title": "BookSort AI",
        }
        low_m = cur_model.lower()
        provider_cfg = {}
        if low_m != "openrouter/free":
            provider_cfg = {
                "sort": "latency",
                "require_parameters": True,
                "allow_fallbacks": True,
            }
            # Tránh bản nén int4/fp4 (dễ nhìn nhầm dấu tiếng Việt / số lớp nhỏ) với Gemma 4 và Qwen 4 trả phí
            if "gemma-4" in low_m and ":free" not in low_m:
                provider_cfg["quantizations"] = ["bf16", "fp8"]
            elif "qwen4" in low_m and ":free" not in low_m:
                provider_cfg["quantizations"] = ["fp8"]
                provider_cfg["order"] = ["primeintellect/fp8", "primeintellect/flex", "akashml/fp8"]

        cur_max_tokens = 128 if "qwen4" in low_m else 256
        payload = {
            "model": cur_model,
            "temperature": 0.0,
            "max_tokens": cur_max_tokens,
            "reasoning": {"effort": "none"},
            "response_format": OPENROUTER_LOCKED_RESPONSE_FORMAT,
            "messages": messages,
        }
        if provider_cfg:
            payload["provider"] = provider_cfg
        try:
            resp = sender(OPENROUTER_API_URL, headers=headers, json=payload, timeout=cur_timeout)
        except (requests.exceptions.Timeout, TimeoutError) as e:
            err_line = dbglog.log_debug_error("ERR_GEMINI_TIMEOUT", f"Hết thời gian chờ OpenRouter ({cur_timeout:.1f}s)", model=cur_model, err=e)
            return {
                "ok": False, "bin": default_bin, "title": "", "category": "", "subject": "", "grade": "",
                "confidence": 0.0, "via": "OpenRouter Timeout", "error": err_line,
                "debug_code": "ERR_GEMINI_TIMEOUT", "status": 0,
                "crop": crop, "box": box, "t_api_ms": int((time.time() - t_call) * 1000), "raw_response": "",
            }
        except (requests.exceptions.RequestException, OSError) as e:
            err_line = dbglog.log_debug_error("ERR_GEMINI_NET", "Lỗi kết nối mạng tới OpenRouter API", model=cur_model, err=e)
            return {
                "ok": False, "bin": default_bin, "title": "", "category": "", "subject": "", "grade": "",
                "confidence": 0.0, "via": "OpenRouter Lỗi mạng", "error": err_line,
                "debug_code": "ERR_GEMINI_NET", "status": 0,
                "crop": crop, "box": box, "t_api_ms": int((time.time() - t_call) * 1000), "raw_response": "",
            }
        except (RuntimeError, ValueError, TypeError, KeyError, AttributeError) as e:
            err_line = dbglog.log_debug_error("ERR_GEMINI_UNKNOWN", "Lỗi ngoại lệ khi gọi OpenRouter API", model=cur_model, err=e)
            return {
                "ok": False, "bin": default_bin, "title": "", "category": "", "subject": "", "grade": "",
                "confidence": 0.0, "via": "OpenRouter Lỗi", "error": err_line,
                "debug_code": "ERR_GEMINI_UNKNOWN", "status": 0,
                "crop": crop, "box": box, "t_api_ms": int((time.time() - t_call) * 1000), "raw_response": "",
            }

        try:
            raw_status = getattr(resp, "status_code", 500)
            status_code = int(raw_status) if raw_status is not None else 500
        except (TypeError, ValueError):
            status_code = 500

        if status_code in (400, 404):
            try:
                err_txt = str((resp.json() or {}).get("error", {}).get("message", "") or getattr(resp, "text", ""))
            except (json.JSONDecodeError, ValueError, TypeError, AttributeError):
                err_txt = str(getattr(resp, "text", "") or "")
            err_low = err_txt.lower()
            schema_unsupported = (
                status_code == 400
                and "reasoning" not in err_low
                and any(k in err_low for k in ("json_schema", "schema", "structured"))
            )
            need_param_retry = (
                ("reasoning" in err_low or "response_format" in err_low)
                and status_code == 400
                and not schema_unsupported
            )
            need_prov_retry = ("provider" in payload) and (
                "provider" in err_low or "quantization" in err_low or "no endpoints" in err_low or "no allowed providers" in err_low
            )
            if need_param_retry or need_prov_retry or schema_unsupported:
                fallback_payload = {
                    "model": cur_model,
                    "temperature": 0.0,
                    "max_tokens": cur_max_tokens,
                    "messages": messages,
                }
                if schema_unsupported or not need_param_retry:
                    fallback_payload["reasoning"] = {"effort": "none"}
                    fallback_payload["response_format"] = {"type": "json_object"}
                try:
                    rem_t = cur_timeout - (time.time() - t_call)
                    if rem_t >= 0.8:
                        resp = sender(OPENROUTER_API_URL, headers=headers, json=fallback_payload, timeout=max(0.8, rem_t))
                        raw_status = getattr(resp, "status_code", 500)
                        status_code = int(raw_status) if raw_status is not None else 500
                except (requests.RequestException, OSError, RuntimeError, ValueError, TypeError, AttributeError):
                    _LOG.debug("Bỏ qua lỗi (%s:1822)", __name__, exc_info=True)

        elapsed_ms = int((time.time() - t_call) * 1000)
        try:
            resp_json = resp.json()
        except (json.JSONDecodeError, ValueError, TypeError, AttributeError):
            resp_json = None

        if status_code >= 400:
            err_msg = f"HTTP {status_code}"
            if isinstance(resp_json, dict) and isinstance(resp_json.get("error"), dict):
                err_msg = f"HTTP {status_code}: {resp_json['error'].get('message', err_msg)}"
            elif getattr(resp, "text", ""):
                err_msg = f"HTTP {status_code}: {resp.text[:160]}"
            hint = (
                "Hết credit OpenRouter (nạp tối thiểu $5 hoặc đổi model :free)" if status_code == 402
                else ("Hết quota / giới hạn tần suất (RPM)" if status_code == 429
                else ("Server quá tải tạm thời" if status_code == 503 else ""))
            )
            err_line = dbglog.log_debug_error(f"ERR_GEMINI_HTTP_{status_code}", err_msg, model=cur_model, ms=elapsed_ms, hint=hint)
            return {
                "ok": False, "bin": default_bin, "title": "", "category": "", "subject": "", "grade": "",
                "confidence": 0.0, "via": f"OpenRouter HTTP {status_code}", "error": err_line,
                "debug_code": f"ERR_GEMINI_HTTP_{status_code}", "status": status_code,
                "crop": crop, "box": box, "t_api_ms": elapsed_ms, "raw_response": "",
            }

        raw_text, extract_err = _extract_openrouter_text(resp_json)
        if extract_err:
            err_line = dbglog.log_debug_error("ERR_GEMINI_EMPTY_RESP", extract_err, model=cur_model, ms=elapsed_ms)
            return {
                "ok": False, "bin": default_bin, "title": "", "category": "", "subject": "", "grade": "",
                "confidence": 0.0, "via": "OpenRouter Lỗi phản hồi", "error": err_line,
                "debug_code": "ERR_GEMINI_EMPTY_RESP", "status": status_code,
                "crop": crop, "box": box, "t_api_ms": elapsed_ms, "raw_response": raw_text,
            }

        parsed = parse_gemini_response(raw_text, bins_dict=bins_dict)
        if not parsed["bin"]:
            err_line = dbglog.log_debug_error(
                "ERR_GEMINI_PARSE",
                "Không xác định được mã ngăn từ phản hồi JSON OpenRouter",
                model=cur_model,
                raw=raw_text[:100],
            )
            return {
                "ok": False, "bin": default_bin, "title": parsed["title"], "category": parsed["category"],
                "subject": parsed["subject"], "grade": parsed["grade"], "confidence": 0.0,
                "via": "OpenRouter JSON lỗi", "error": err_line,
                "debug_code": "ERR_GEMINI_PARSE", "status": status_code,
                "crop": crop, "box": box, "t_api_ms": elapsed_ms, "raw_response": raw_text,
            }

        return {
            "ok": True,
            "bin": parsed["bin"],
            "is_book": parsed.get("is_book", True),
            "title": parsed["title"],
            "category": parsed["category"],
            "subject": parsed["subject"],
            "grade": parsed["grade"],
            "book_type": parsed.get("book_type", "other"),
            "series": parsed.get("series", "none"),
            "track": parsed.get("track", ""),
            "volume": parsed.get("volume", "none"),
            "publisher": parsed.get("publisher", ""),
            "author": parsed.get("author", ""),
            "language": parsed.get("language", "vi"),
            "lookup_query": parsed.get("lookup_query", parsed["title"]),
            "search_meta": parsed.get("search_meta", {}),
            "output_locked": True,
            "confidence": parsed["confidence"],
            "via": f"OpenRouter ({cur_model})",
            "error": "",
            "crop": crop,
            "box": box,
            "t_api_ms": elapsed_ms,
            "raw_response": raw_text,
        }

    keys = _split_api_keys(key)
    if post_fn is not None:
        return _call_once(keys[0], model, timeout_s)
    out = _classify_with_fallback_impl(keys, model, timeout_s, _call_once, fallback_pool=OPENROUTER_FALLBACK_POOL)
    if isinstance(out, dict) and not out.get("ok") and out.get("crop") is None:
        out["crop"] = crop
        out["box"] = box
        out["bin"] = default_bin
    return out
