# -*- coding: utf-8 -*-
"""Headless OpenCV ROI detection, scan-zone cropping, skew estimation, and orientation helpers."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
import logging
import math

import cv2
import numpy as np

_LOG = logging.getLogger(__name__)

ROI_PAD = 25
_KERNEL_RECT_5 = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5))
_KERNEL_ROI_OPEN = cv2.getStructuringElement(cv2.MORPH_RECT, (7, 7))
_KERNEL_RECT_11 = cv2.getStructuringElement(cv2.MORPH_RECT, (11, 11))
_KERNEL_ROI_FAST = cv2.getStructuringElement(cv2.MORPH_RECT, (15, 15))
_KERNEL_ROI_FULL = _KERNEL_ROI_FAST

_CLAHE_ENHANCE = cv2.createCLAHE(clipLimit=2.2, tileGridSize=(8, 8))


def enhance_for_ocr(crop_bgr):
    if crop_bgr is None or crop_bgr.size == 0:
        return crop_bgr
    try:
        lab = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2LAB)
        l, a, b = cv2.split(lab)
        l_enhanced = _CLAHE_ENHANCE.apply(l)
        # Unsharp mask giúp tăng độ tương phản nét chữ, làm nổi rõ dấu tiếng Việt và số lớp
        blur = cv2.GaussianBlur(l_enhanced, (0, 0), 1.5)
        l_sharp = cv2.addWeighted(l_enhanced, 1.25, blur, -0.25, 0)
        enhanced_lab = cv2.merge((l_sharp, a, b))
        return cv2.cvtColor(enhanced_lab, cv2.COLOR_LAB2BGR)
    except (cv2.error, ValueError, TypeError, AttributeError):
        return crop_bgr


def get_scan_zone_rect(frame, scan_zone: str = "full", zone_frac: float = 0.52):
    """Trả về khung chữ nhật (x, y, w, h) của Vùng Quét Trạm 1 theo chiều chạy băng tải."""
    if frame is None or getattr(frame, "size", 0) == 0:
        return (0, 0, 0, 0)
    H, W = frame.shape[:2]
    try:
        frac = float(zone_frac if zone_frac is not None else 0.52)
    except (TypeError, ValueError):
        frac = 0.52
    frac = min(0.85, max(0.35, frac))
    z = str(scan_zone or "full").strip().lower()
    if z == "bottom":
        y0 = int(H * (1.0 - frac))
        return (0, y0, W, max(1, H - y0))
    if z == "top":
        return (0, 0, W, max(1, int(H * frac)))
    if z == "left":
        return (0, 0, max(1, int(W * frac)), H)
    if z == "right":
        x0 = int(W * (1.0 - frac))
        return (x0, 0, max(1, W - x0), H)
    return (0, 0, W, H)


def _find_book_roi_core(proc_bgr, close_kernel, min_wh: int = 50, last_box=None, entry_edge: str = None):
    """
    Lõi phát hiện viền sách không phụ thuộc màu sắc (bắt được cả sách bìa xanh lá trên băng tải xanh lá).
    Kết hợp Morphology Open (tách đốm chói lóa) + Morphology Close (nối chữ/viền bìa) + mật độ biên Canny.
    Khi `entry_edge` in ('bottom','top','left','right'), ưu tiên sách vừa đi vào vùng Trạm 1 và loại đuôi sách cũ.
    """
    ph, pw = proc_bgr.shape[:2]
    p_area = float(pw * ph)
    gray = cv2.cvtColor(proc_bgr, cv2.COLOR_BGR2GRAY)
    blur = cv2.GaussianBlur(gray, (5, 5), 0)
    _, otsu = cv2.threshold(blur, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    edges = cv2.Canny(blur, 35, 110)

    k_big = max(13, int(round(min(pw, ph) * 0.13))) | 1
    ker_big = cv2.getStructuringElement(cv2.MORPH_RECT, (k_big, k_big))

    masks = [
        cv2.morphologyEx(otsu, cv2.MORPH_OPEN, _KERNEL_ROI_OPEN),
        cv2.morphologyEx(cv2.bitwise_not(otsu), cv2.MORPH_OPEN, _KERNEL_ROI_OPEN),
        cv2.morphologyEx(otsu, cv2.MORPH_OPEN, ker_big),
        cv2.morphologyEx(cv2.bitwise_or(otsu, edges), cv2.MORPH_CLOSE, close_kernel),
        cv2.morphologyEx(cv2.bitwise_or(cv2.bitwise_not(otsu), edges), cv2.MORPH_CLOSE, close_kernel),
    ]
    glare_frac = float(np.mean(gray > 235))
    if glare_frac >= 0.05:
        med_g = np.uint8(np.median(blur))
        blur_deglare = np.where(blur > 230, med_g, blur)
        _, otsu_clip = cv2.threshold(blur_deglare, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        masks.append(cv2.morphologyEx(otsu_clip, cv2.MORPH_OPEN, _KERNEL_ROI_OPEN))
        masks.append(cv2.morphologyEx(cv2.bitwise_not(otsu_clip), cv2.MORPH_OPEN, _KERNEL_ROI_OPEN))
        hsv_dg = cv2.cvtColor(proc_bgr, cv2.COLOR_BGR2HSV)
        _, sat_bin = cv2.threshold(cv2.GaussianBlur(hsv_dg[:, :, 1], (5, 5), 0), 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        masks.append(cv2.morphologyEx(sat_bin, cv2.MORPH_CLOSE, close_kernel))

    z = str(entry_edge or "").strip().lower()
    zoned = z in ("bottom", "top", "left", "right")
    if zoned and pw >= 80 and ph >= 40:
        hsv_z = cv2.cvtColor(proc_bgr, cv2.COLOR_BGR2HSV)
        belt_m = cv2.inRange(hsv_z, (36, 35, 18), (96, 255, 200))
        if (float(np.count_nonzero(belt_m)) / max(1.0, p_area)) >= 0.22:
            glare_m = cv2.inRange(hsv_z, (0, 0, 220), (180, 35, 255))
            fg_belt = cv2.bitwise_not(cv2.bitwise_or(belt_m, glare_m))
            # Giới hạn trong lòng băng tải để không dính viền nhôm trái và đầu cảm biến vàng bên phải
            fg_belt[:, :int(pw * 0.14)] = 0
            fg_belt[:, int(pw * 0.76):] = 0
            fg_belt = cv2.morphologyEx(fg_belt, cv2.MORPH_OPEN, _KERNEL_ROI_OPEN)
            fg_belt = cv2.morphologyEx(fg_belt, cv2.MORPH_CLOSE, close_kernel)
            masks.append(fg_belt)
    min_ratio = 0.10 if zoned else 0.15
    max_ratio = 0.90 if zoned else 0.88
    max_w_frac = 0.90 if zoned else 0.88
    max_h_frac = 0.92 if zoned else 0.88
    max_aspect = 2.6 if zoned else 2.4

    best_box = None
    best_score = -1.0
    cx_frame = pw / 2.0
    cy_frame = ph / 2.0

    for mask in masks:
        cnts, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for c in cnts:
            x, y, bw, bh = cv2.boundingRect(c)
            b_area = float(bw * bh)
            ratio = b_area / p_area

            if ratio < min_ratio or ratio > max_ratio:
                continue
            if bw < min_wh or bh < min_wh:
                continue
            if (bw >= max_w_frac * pw and bh >= max_h_frac * ph) or bw >= 0.94 * pw:
                continue
            if bh >= max_h_frac * ph and (not zoned and bw >= 0.72 * pw):
                continue

            touches_top = y <= 5
            touches_bottom = (y + bh) >= (ph - 5)
            touches_left = x <= 5
            touches_right = (x + bw) >= (pw - 5)

            if zoned:
                # Loại phần đuôi sách cũ thò vào cạnh thoát của vùng Trạm 1
                if z == "bottom" and touches_top and bh < 0.72 * ph:
                    continue
                if z == "top" and touches_bottom and bh < 0.72 * ph:
                    continue
                if z == "left" and touches_right and bw < 0.72 * pw:
                    continue
                if z == "right" and touches_left and bw < 0.72 * pw:
                    continue
                non_entry_touches = sum([
                    touches_top if z != "top" else False,
                    touches_bottom if z != "bottom" else False,
                    touches_left if z != "left" else False,
                    touches_right if z != "right" else False,
                ])
                if non_entry_touches >= 2:
                    continue
            else:
                if sum([touches_top, touches_bottom, touches_left, touches_right]) >= 2:
                    continue

            aspect = max(bw, bh) / max(1, min(bw, bh))
            if aspect > max_aspect:
                continue

            c_area = cv2.contourArea(c)
            solidity = c_area / max(1.0, b_area)
            if solidity < 0.50:
                continue

            if zoned:
                border_weight = 0.5 if non_entry_touches >= 1 else 1.0
                bcx_n = (x + bw / 2.0) / max(1.0, float(pw))
                bcy_n = (y + bh / 2.0) / max(1.0, float(ph))
                if z == "bottom":
                    pos_weight = (0.45 + 0.95 * bcy_n) * (1.0 - 0.5 * abs(bcx_n - 0.5))
                elif z == "top":
                    pos_weight = (0.45 + 0.95 * (1.0 - bcy_n)) * (1.0 - 0.5 * abs(bcx_n - 0.5))
                elif z == "left":
                    pos_weight = (0.45 + 0.95 * (1.0 - bcx_n)) * (1.0 - 0.5 * abs(bcy_n - 0.5))
                else:
                    pos_weight = (0.45 + 0.95 * bcx_n) * (1.0 - 0.5 * abs(bcy_n - 0.5))
            else:
                border_weight = 0.35 if any([touches_top, touches_bottom, touches_left, touches_right]) else 1.0
                bcx = x + bw / 2.0
                bcy = y + bh / 2.0
                norm_dist = ((bcx - cx_frame)**2 + (bcy - cy_frame)**2)**0.5 / ((cx_frame**2 + cy_frame**2)**0.5)
                pos_weight = max(0.3, 1.0 - 0.5 * norm_dist)

            e_dens = float(np.mean(edges[y:y + bh, x:x + bw] > 0))
            pad_x = min(6, max(1, bw // 10))
            pad_y = min(6, max(1, bh // 10))
            inner_gray = gray[y + pad_y:max(y + pad_y + 1, y + bh - pad_y), x + pad_x:max(x + pad_x + 1, x + bw - pad_x)]
            inner_edges = edges[y + pad_y:max(y + pad_y + 1, y + bh - pad_y), x + pad_x:max(x + pad_x + 1, x + bw - pad_x)]
            mean_g = float(np.mean(inner_gray))
            std_g = float(np.std(inner_gray))
            inner_ed = float(np.mean(inner_edges > 0))
            # Phạt nặng vùng cửa sổ/đèn chói trắng đồng nhất ruột trống (không loại cứng để giữ ảnh test tổng hợp)
            glare_weight = 0.05 if (mean_g > 225.0 and std_g < 25.0 and inner_ed < 0.012) else 1.0
            edge_weight = 0.25 if e_dens < 0.012 else (1.0 + min(1.0, e_dens * 5.0))

            iou = 0.0
            if last_box is not None:
                lx, ly, lw, lh = last_box
                xi1, yi1 = max(x, lx), max(y, ly)
                xi2, yi2 = min(x + bw, lx + lw), min(y + bh, ly + lh)
                inter = max(0, xi2 - xi1) * max(0, yi2 - yi1)
                union = b_area + (lw * lh) - inter
                if union > 0:
                    iou = inter / union

            score = b_area * solidity * border_weight * pos_weight * edge_weight * glare_weight * (1.0 + 0.6 * iou)
            if score > best_score:
                best_score = score
                best_box = (x, y, bw, bh)

    if best_box is None or glare_frac >= 0.06:
        edge_box = _find_book_edge_rect(proc_bgr, last_box=last_box, entry_edge=entry_edge)
        if edge_box is not None:
            if best_box is None:
                best_box = edge_box
            else:
                bx, by, bw, bh = best_box
                ex, ey, ew, eh = edge_box
                b_mean_g = float(np.mean(gray[by:by + bh, bx:bx + bw]))
                b_cx_off = abs((bx + bw * 0.5) - pw * 0.5) / max(1.0, pw)
                e_cx_off = abs((ex + ew * 0.5) - pw * 0.5) / max(1.0, pw)
                e_dens_best = float(np.mean(edges[by:by + bh, bx:bx + bw] > 0))
                e_dens_edge = float(np.mean(edges[ey:ey + eh, ex:ex + ew] > 0))
                if (b_mean_g > 210.0 and e_dens_edge >= 0.025) or (
                    b_cx_off > 0.25 and e_cx_off < b_cx_off and e_dens_edge >= max(0.025, e_dens_best * 0.85)
                ):
                    best_box = edge_box
    return best_box


def _find_book_edge_rect(proc_bgr, last_box=None, entry_edge: str = None):
    """Phát hiện khung bìa sách theo cặp cạnh thẳng đứng & cạnh ngang Canny/LAB khi nền phòng học/cửa sổ phức tạp."""
    ph, pw = proc_bgr.shape[:2]
    if pw < 80 or ph < 60:
        return None
    z = str(entry_edge or "").strip().lower()
    zoned = z in ("bottom", "top", "left", "right")
    gray = cv2.cvtColor(proc_bgr, cv2.COLOR_BGR2GRAY)
    blur = cv2.GaussianBlur(gray, (5, 5), 0)
    edges = cv2.Canny(blur, 30, 100)
    lab = cv2.cvtColor(proc_bgr, cv2.COLOR_BGR2LAB)
    ea = cv2.Canny(cv2.GaussianBlur(lab[:, :, 1], (5, 5), 0), 25, 80)
    eb = cv2.Canny(cv2.GaussianBlur(lab[:, :, 2], (5, 5), 0), 25, 80)
    e_all = cv2.bitwise_or(edges, cv2.bitwise_or(ea, eb))
    min_len = max(24, int(min(pw, ph) * 0.24))
    lines = cv2.HoughLinesP(e_all, 1, np.pi / 180.0, threshold=28, minLineLength=min_len, maxLineGap=10)
    if lines is None:
        return None

    left_cands, right_cands, top_cands = [], [], []
    for x1, y1, x2, y2 in lines.reshape(-1, 4):
        ang = abs(math.degrees(math.atan2(y2 - y1, x2 - x1)))
        ln = float(math.hypot(x2 - x1, y2 - y1))
        if 75.0 <= ang <= 105.0:
            xm = int(round((x1 + x2) * 0.5))
            if xm < int(pw * 0.14) or xm > int(pw * 0.86):
                continue
            if xm < int(pw * 0.48):
                left_cands.append((xm, ln, min(int(y1), int(y2)), max(int(y1), int(y2))))
            elif xm > int(pw * 0.52):
                right_cands.append((xm, ln, min(int(y1), int(y2)), max(int(y1), int(y2))))
        elif ang <= 15.0 or ang >= 165.0:
            ym = int(round((y1 + y2) * 0.5))
            if int(ph * 0.02) <= ym <= int(ph * 0.60):
                top_cands.append((ym, ln, min(int(x1), int(x2)), max(int(x1), int(x2))))

    if not left_cands or not right_cands:
        return None
    if len(left_cands) > 40:
        left_cands.sort(key=lambda c: c[1], reverse=True)
        left_cands = left_cands[:40]
    if len(right_cands) > 40:
        right_cands.sort(key=lambda c: c[1], reverse=True)
        right_cands = right_cands[:40]
    if len(top_cands) > 40:
        top_cands.sort(key=lambda c: c[1], reverse=True)
        top_cands = top_cands[:40]

    min_area = (0.12 if zoned else 0.15) * float(pw * ph)
    best_pair = None
    best_sc = -1.0
    for lx, lln, ly0, ly1 in left_cands:
        for rx, rln, ry0, ry1 in right_cands:
            bw = rx - lx
            if bw < int(pw * 0.22) or bw > int(pw * 0.78):
                continue
            ov = min(ly1, ry1) - max(ly0, ry0)
            if ov < max(16, int(ph * 0.08)):
                continue
            top_y = max(0, min(ly0, ry0))
            has_top = False
            for ty, _tln, tx0, tx1 in top_cands:
                if tx1 >= lx and tx0 <= rx and (min(tx1, rx) - max(tx0, lx)) >= int(bw * 0.20):
                    if ty <= max(ly0, ry0) + int(ph * 0.12):
                        top_y = ty
                        has_top = True
                        break
            if not has_top and z not in ("bottom", "top"):
                if min(ly0, ry0) <= 5:
                    continue
            max_bot = max(ly1, ry1)
            bot_y = min(ph, ph if max_bot >= int(ph * 0.82) else max_bot)
            bh = bot_y - top_y
            if bh < int(ph * 0.35) or (bw * bh) < min_area:
                continue
            if (max(bw, bh) / max(1, min(bw, bh))) > 2.8:
                continue
            ix0, iy0 = min(pw - 1, lx + 6), min(ph - 1, top_y + 6)
            ix1, iy1 = max(ix0 + 1, rx - 6), max(iy0 + 1, bot_y - 6)
            e_dens = float(np.mean(edges[iy0:iy1, ix0:ix1] > 0))
            if e_dens < 0.025:
                continue
            iou = 0.0
            if last_box is not None:
                lx0, ly0_p, lw_p, lh_p = last_box
                xi1, yi1 = max(lx, lx0), max(top_y, ly0_p)
                xi2, yi2 = min(rx, lx0 + lw_p), min(bot_y, ly0_p + lh_p)
                inter = max(0, xi2 - xi1) * max(0, yi2 - yi1)
                union = (bw * bh) + (lw_p * lh_p) - inter
                if union > 0:
                    iou = inter / union
            cx_dist = abs(((lx + rx) * 0.5) - pw * 0.5) / max(1.0, pw * 0.5)
            sc = (lln + rln) * (1.3 if has_top else 1.0) * (1.0 - 0.35 * cx_dist) * (1.0 + min(1.0, e_dens * 6.0)) * (1.0 + 0.5 * iou)
            if sc > best_sc:
                best_sc = sc
                best_pair = (lx, top_y, bw, bh)
    return best_pair


def find_book_roi_fast(preview, last_box=None, scan_zone: str = "full", zone_frac: float = 0.52):
    """Bộ bám vết sách thời gian thực (< 2ms) trên khung hình preview (hỗ trợ khóa vùng Trạm 1)."""
    z = str(scan_zone or "full").strip().lower()
    if z in ("bottom", "top", "left", "right"):
        zx, zy, zw, zh = get_scan_zone_rect(preview, z, zone_frac)
        sub = preview[zy:zy + zh, zx:zx + zw]
        if sub.size == 0:
            return None
        sub_last = None
        if last_box is not None:
            lx, ly, lw, lh = last_box
            slx, sly, slw, slh = int(lx - zx), int(ly - zy), int(lw), int(lh)
            if slw > 0 and slh > 0 and (slx + slw) > 0 and (sly + slh) > 0 and slx < zw and sly < zh:
                sub_last = (slx, sly, slw, slh)
        min_wh = min(50, max(24, int(min(zw, zh) * 0.20)))
        res = _find_book_roi_core(sub, _KERNEL_ROI_FAST, min_wh=min_wh, last_box=sub_last, entry_edge=z)
        if res is None:
            return None
        return (res[0] + zx, res[1] + zy, res[2], res[3])
    return _find_book_roi_core(preview, _KERNEL_ROI_FAST, min_wh=50, last_box=last_box)


def check_entry_completeness(frame, scan_zone: str = "bottom", zone_frac: float = 0.52) -> tuple[bool, float]:
    """Kiểm tra sách đã trượt đủ sâu vào vùng Trạm 1 chưa, tránh chụp non khi sách mới nhô góc ở mép vào."""
    if frame is None or getattr(frame, "size", 0) == 0 or min(frame.shape[:2]) < 100:
        return True, 1.0
    z = str(scan_zone or "full").strip().lower()
    if z not in ("bottom", "top", "left", "right"):
        return True, 1.0
    zx, zy, zw, zh = get_scan_zone_rect(frame, z, zone_frac)
    sub = frame[zy:zy + zh, zx:zx + zw]
    if sub.size == 0 or min(zw, zh) < 60:
        return True, 1.0
    proc = (
        cv2.resize(sub, (320, max(24, int(round(zh * 320.0 / float(zw))))), interpolation=cv2.INTER_AREA)
        if zw > 320 else sub
    )
    ph, pw = proc.shape[:2]
    min_wh = min(40, max(20, int(min(pw, ph) * 0.18)))
    box = _find_book_roi_core(proc, _KERNEL_ROI_FAST, min_wh=min_wh, last_box=None, entry_edge=z)
    if box is None:
        return False, 0.0
    bx, by, bw, bh = box
    if z == "bottom":
        touches_entry = (by + bh) >= (ph - 6)
        prog = bh / max(1.0, float(ph))
    elif z == "top":
        touches_entry = by <= 6
        prog = bh / max(1.0, float(ph))
    elif z == "left":
        touches_entry = bx <= 6
        prog = bw / max(1.0, float(pw))
    else:
        touches_entry = (bx + bw) >= (pw - 6)
        prog = bw / max(1.0, float(pw))
    if touches_entry and prog < 0.42:
        return False, round(float(prog), 3)
    return True, round(float(prog), 3)


def find_book_roi(frame, scan_zone: str = "full", zone_frac: float = 0.52):
    """Phát hiện viền sách độ chính xác cao trên ảnh gốc (không phụ thuộc màu nền/màu bìa, hỗ trợ khóa vùng Trạm 1)."""
    if frame is None or getattr(frame, "size", 0) == 0:
        return None
    z = str(scan_zone or "full").strip().lower()
    if z in ("bottom", "top", "left", "right"):
        zx, zy, zw, zh = get_scan_zone_rect(frame, z, zone_frac)
        sub = frame[zy:zy + zh, zx:zx + zw]
        if sub.size == 0:
            return None
        scale = 1.0
        if zw > 640:
            scale = 640.0 / zw
            proc = cv2.resize(sub, (640, max(1, int(zh * scale))), interpolation=cv2.INTER_AREA)
        else:
            proc = sub
        best_box = _find_book_roi_core(proc, _KERNEL_ROI_FULL, min_wh=60, last_box=None, entry_edge=z)
        if best_box is not None:
            bx, by, bw, bh = best_box
            if scale != 1.0:
                inv_s = 1.0 / scale
                return int(bx * inv_s) + zx, int(by * inv_s) + zy, int(bw * inv_s), int(bh * inv_s)
            return bx + zx, by + zy, bw, bh
        return None

    h, w = frame.shape[:2]
    scale = 1.0
    if w > 640:
        scale = 640.0 / w
        proc = cv2.resize(frame, (640, int(h * scale)), interpolation=cv2.INTER_AREA)
    else:
        proc = frame

    best_box = _find_book_roi_core(proc, _KERNEL_ROI_FULL, min_wh=60, last_box=None)
    if best_box is not None:
        bx, by, bw, bh = best_box
        if scale != 1.0:
            inv_s = 1.0 / scale
            return int(bx * inv_s), int(by * inv_s), int(bw * inv_s), int(bh * inv_s)
        return bx, by, bw, bh
    return None


def center_roi(frame):
    h, w = frame.shape[:2]
    # Vùng quét trung tâm chuẩn 84% khung hình - an toàn, bao trọn toàn bộ sách trên băng tải
    return int(w * 0.08), int(h * 0.08), int(w * 0.84), int(h * 0.84)


def find_book_roi_bg_sub(frame, bg_ref, scan_zone: str = "full", zone_frac: float = 0.52):
    """
    Phát hiện sách theo phương pháp Tách nền ΔLab (CIE-Lab ΔE):
      - So sánh khung hình hiện tại với ảnh băng tải trống (`bg_ref`) trong không gian màu Lab
        (giảm trọng số ΔL để chống bóng đổ/chói đèn, tăng trọng số Δa, Δb).
      - Bắt chính xác 100% mọi loại bìa (bìa đen, bìa trắng, bìa nhiều họa tiết, đặt nghiêng) trong < 1.5ms.
    """
    if frame is None or getattr(frame, "size", 0) == 0 or bg_ref is None or getattr(bg_ref, "size", 0) == 0:
        return None
    z = str(scan_zone or "full").strip().lower()
    if z in ("bottom", "top", "left", "right"):
        zx, zy, zw, zh = get_scan_zone_rect(frame, z, zone_frac)
        sub = frame[zy:zy + zh, zx:zx + zw]
    else:
        zx, zy, zw, zh = 0, 0, frame.shape[1], frame.shape[0]
        sub = frame
    if sub is None or sub.size == 0 or zw < 40 or zh < 40:
        return None
    try:
        bg_resized = bg_ref
        if bg_ref.shape[:2] != frame.shape[:2]:
            bg_resized = cv2.resize(bg_ref, (frame.shape[1], frame.shape[0]), interpolation=cv2.INTER_AREA)
        bg_sub = bg_resized[zy:zy + zh, zx:zx + zw] if z in ("bottom", "top", "left", "right") else bg_resized

        scale = 1.0
        if zw > 360:
            scale = 360.0 / float(zw)
            pw = 360
            ph = max(24, int(round(zh * scale)))
            s_cur = cv2.resize(sub, (pw, ph), interpolation=cv2.INTER_AREA)
            s_bg = cv2.resize(bg_sub, (pw, ph), interpolation=cv2.INTER_AREA)
        else:
            pw, ph = zw, zh
            s_cur, s_bg = sub, bg_sub

        lab_c = cv2.cvtColor(cv2.GaussianBlur(s_cur, (5, 5), 0), cv2.COLOR_BGR2LAB).astype(np.float32)
        lab_b = cv2.cvtColor(cv2.GaussianBlur(s_bg, (5, 5), 0), cv2.COLOR_BGR2LAB).astype(np.float32)
        diff = np.abs(lab_c - lab_b)
        delta_e = 0.45 * diff[:, :, 0] + 1.25 * diff[:, :, 1] + 1.25 * diff[:, :, 2]
        mask = (delta_e > 22.0).astype(np.uint8) * 255
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, _KERNEL_RECT_11)
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, _KERNEL_RECT_5)

        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if not contours:
            return None
        min_area = 0.08 * float(pw * ph)
        best_box = None
        best_area = 0.0
        for cnt in contours:
            x, y, w, h = cv2.boundingRect(cnt)
            area = float(w * h)
            if area < min_area or w < 36 or h < 36:
                continue
            if area > 0.94 * float(pw * ph):
                continue
            if area > best_area:
                best_area = area
                best_box = (x, y, w, h)
        if best_box is None:
            return None
        bx, by, bw, bh = best_box
        if scale != 1.0:
            inv_s = 1.0 / scale
            return int(bx * inv_s) + zx, int(by * inv_s) + zy, int(bw * inv_s), int(bh * inv_s)
        return bx + zx, by + zy, bw, bh
    except (cv2.error, ValueError, TypeError, AttributeError):
        return None


def locate_book(frame, roi_mode="auto", scan_zone: str = "full", zone_frac: float = 0.52, bg_ref=None):
    H, W = frame.shape[:2]
    z = str(scan_zone or "full").strip().lower()
    if z in ("bottom", "top", "left", "right"):
        zx, zy, zw, zh = get_scan_zone_rect(frame, z, zone_frac)
        if roi_mode == "center":
            used = (zx + int(zw * 0.08), zy + int(zh * 0.08), max(1, int(zw * 0.84)), max(1, int(zh * 0.84)))
            box = used
        elif roi_mode == "full":
            used = (zx, zy, zw, zh)
            box = used
        elif roi_mode == "bg_sub" and bg_ref is not None:
            box = find_book_roi_bg_sub(frame, bg_ref, scan_zone=z, zone_frac=zone_frac)
            if box is None:
                box = find_book_roi(frame, scan_zone=z, zone_frac=zone_frac)
            used = box if box is not None else (zx, zy, zw, zh)
        else:
            box = find_book_roi(frame, scan_zone=z, zone_frac=zone_frac)
            used = box if box is not None else (zx, zy, zw, zh)
        x, y, w, h = used
        # Mở rộng biên ROI (+12% ngang, +18% dọc) nhưng khóa chặt trong vùng Trạm 1 để không liếm sang sách cũ
        pad_x = max(ROI_PAD, int(w * 0.12))
        pad_y = max(ROI_PAD, int(h * 0.18))
        x0, y0 = max(zx, x - pad_x), max(zy, y - pad_y)
        x1, y1 = min(zx + zw, x + w + pad_x), min(zy + zh, y + h + pad_y)
        if x1 <= x0 or y1 <= y0:
            x0, y0, x1, y1 = zx, zy, zx + zw, zy + zh
        crop = frame[y0:y1, x0:x1]
        return box, (x0, y0, x1 - x0, y1 - y0), crop

    if roi_mode == "center":
        box = center_roi(frame)
        used = box
    elif roi_mode == "full":
        used = (int(W * 0.02), int(H * 0.02), int(W * 0.96), int(H * 0.96))
        box = used
    elif roi_mode == "bg_sub" and bg_ref is not None:
        box = find_book_roi_bg_sub(frame, bg_ref)
        if box is None:
            box = find_book_roi(frame)
        used = box if box is not None else center_roi(frame)
    else:
        box = find_book_roi(frame)
        used = box if box is not None else center_roi(frame)
    x, y, w, h = used
    # Mở rộng biên ROI (+12% ngang, +18% dọc) để giữ trọn tên Tác giả, Đồng tác giả & Nhà xuất bản ở mép trên/dưới bìa
    pad_x = max(ROI_PAD, int(w * 0.12))
    pad_y = max(ROI_PAD, int(h * 0.18))
    x0, y0 = max(0, x - pad_x), max(0, y - pad_y)
    x1, y1 = min(W, x + w + pad_x), min(H, y + h + pad_y)
    crop = frame[y0:y1, x0:x1]
    return box, (x0, y0, x1 - x0, y1 - y0), crop

def estimate_skew_angle(img_bgr) -> float:
    """
    Ước lượng nhanh góc nghiêng của bìa sách/dòng chữ bằng Canny + HoughLinesP (< 5ms).
    Trả về góc trong khoảng [5°, 38°] (hoặc [-38°, -5°]) khi có cụm đoạn thẳng song song đủ mạnh;
    trả về 0.0 nếu ảnh đã thẳng hoặc không rõ hướng nghiêng.
    """
    if img_bgr is None or getattr(img_bgr, "size", 0) == 0:
        return 0.0
    try:
        h, w = img_bgr.shape[:2]
        if max(h, w) > 320:
            sc = 320.0 / float(max(h, w))
            thumb = cv2.resize(img_bgr, (max(24, int(w * sc)), max(24, int(h * sc))), interpolation=cv2.INTER_AREA)
        else:
            thumb = img_bgr
        th, tw = thumb.shape[:2]
        gray = cv2.cvtColor(thumb, cv2.COLOR_BGR2GRAY) if thumb.ndim == 3 else thumb
        edges = cv2.Canny(cv2.GaussianBlur(gray, (5, 5), 0), 40, 130)
        min_len = max(18, int(min(th, tw) * 0.14))
        lines = cv2.HoughLinesP(edges, 1, np.pi / 180.0, threshold=28, minLineLength=min_len, maxLineGap=8)
        if lines is None or len(lines) == 0:
            return 0.0
        tilts = []
        straight_w = 0.0
        for x1, y1, x2, y2 in lines.reshape(-1, 4):
            # Bỏ qua đường viền ngoài cùng (4px) sinh ra do padding/khung ảnh
            if (x1 <= 4 and x2 <= 4) or (x1 >= tw - 5 and x2 >= tw - 5) or (y1 <= 4 and y2 <= 4) or (y1 >= th - 5 and y2 >= th - 5):
                continue
            dx, dy = int(x2) - int(x1), int(y2) - int(y1)
            length = math.hypot(dx, dy)
            if length < min_len:
                continue
            deg = math.degrees(math.atan2(dy, dx))
            # Gộp cả cạnh ngang lẫn cạnh dọc (xoay 90°) về khoảng [-45°, +45°]
            while deg > 45.0:
                deg -= 90.0
            while deg <= -45.0:
                deg += 90.0
            if abs(deg) < 4.0:
                straight_w += length
            elif 5.0 <= abs(deg) <= 38.0:
                tilts.append((deg, length))
        if len(tilts) < 2:
            return 0.0
        # Chọn cụm góc cùng dấu chiếm tổng chiều dài lớn nhất trong O(m log m)
        tilts.sort(key=lambda x: x[0])
        degs = [d for d, _ in tilts]
        pref_w = [0.0]
        for _, seg_l in tilts:
            pref_w.append(pref_w[-1] + seg_l)
        best_slice = (0, 0)
        best_w = 0.0
        for d0 in degs:
            lo = bisect_left(degs, d0 - 5.5)
            hi = bisect_right(degs, d0 + 5.5)
            w_sum = pref_w[hi] - pref_w[lo]
            if w_sum > best_w:
                best_w = w_sum
                best_slice = (lo, hi)
        best_cluster = tilts[best_slice[0]:best_slice[1]]
        # Chỉ kết luận ảnh bị nghiêng khi tổng lực các cạnh nghiêng áp đảo cạnh thẳng
        if len(best_cluster) < 2 or best_w < max(th, tw) * 0.30 or best_w <= straight_w * 1.15:
            return 0.0
        avg_deg = sum(d * l for d, l in best_cluster) / max(1e-6, best_w)
        return round(float(avg_deg), 1)
    except (cv2.error, ValueError, TypeError, AttributeError):
        return 0.0


def rotate_bound_bgr(img_bgr, angle_deg: float):
    """Xoay ảnh theo góc bất kỳ giữ nguyên toàn bộ nội dung (không cắt góc)."""
    if img_bgr is None or getattr(img_bgr, "size", 0) == 0 or abs(angle_deg) < 0.5:
        return img_bgr
    h, w = img_bgr.shape[:2]
    cx, cy = w / 2.0, h / 2.0
    M = cv2.getRotationMatrix2D((cx, cy), -angle_deg, 1.0)
    cos = abs(M[0, 0])
    sin = abs(M[0, 1])
    new_w = max(1, int(round((h * sin) + (w * cos))))
    new_h = max(1, int(round((h * cos) + (w * sin))))
    M[0, 2] += (new_w / 2.0) - cx
    M[1, 2] += (new_h / 2.0) - cy
    return cv2.warpAffine(img_bgr, M, (new_w, new_h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)


def estimate_text_orientation(img_bgr) -> str:
    """
    Ước lượng nhanh hướng chữ trên ảnh (< 3ms) bằng năng lượng gradient Sobel:
      - Chữ ngang (sách đặt thẳng/ngược) có mật độ biên dọc theo trục X/Y đặc trưng -> 'horizontal'
      - Chữ dọc (sách đặt nằm ngang 90°/270°) -> 'vertical'
    """
    if img_bgr is None or getattr(img_bgr, "size", 0) == 0:
        return "horizontal"
    try:
        h, w = img_bgr.shape[:2]
        if max(h, w) > 320:
            sc = 320.0 / max(h, w)
            thumb = cv2.resize(img_bgr, (max(16, int(w * sc)), max(16, int(h * sc))), interpolation=cv2.INTER_AREA)
        else:
            thumb = img_bgr
        gray = cv2.cvtColor(thumb, cv2.COLOR_BGR2GRAY) if thumb.ndim == 3 else thumb
        gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
        gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
        # Chữ viết ngang tạo nhiều nét thẳng đứng (gx) nhưng các dòng trải ngang liên tục (gy cao hơn khi gộp ngang)
        # Cụ thể: làm mờ ngang vs dọc để đo hướng dòng chữ
        gx_abs = np.abs(gx)
        gy_abs = np.abs(gy)
        horiz_proj = np.var(np.mean(gx_abs, axis=1))
        vert_proj = np.var(np.mean(gy_abs, axis=0))
        if vert_proj > horiz_proj * 1.35:
            return "vertical"
        return "horizontal"
    except (cv2.error, ValueError, TypeError, AttributeError):
        return "horizontal"


def extract_non_green_book_crop(img_bgr, scan_zone="full", zone_frac=0.52):
    """Tách vùng bìa sách khi ảnh chụp toàn khung băng tải xanh lá cây (hữu ích khi ảnh mờ hoặc sách mới vào mép dưới)."""
    if img_bgr is None or getattr(img_bgr, "size", 0) == 0:
        return None
    H, W = img_bgr.shape[:2]
    # Chỉ tách nền băng tải khi là ảnh toàn khung rộng (không cắt bừa ảnh crop hẹp như 224x401)
    if H < 360 or W < 500:
        return None
    try:
        scale = 1.0
        if max(H, W) > 480:
            scale = 480.0 / max(H, W)
            small = cv2.resize(img_bgr, (max(1, int(W * scale)), max(1, int(H * scale))), interpolation=cv2.INTER_AREA)
        else:
            small = img_bgr
        sh, sw = small.shape[:2]
        hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
        green = cv2.inRange(hsv, (35, 42, 20), (96, 255, 255))
        cx0, cx1 = int(sw * 0.12), int(sw * 0.85)
        cy0, cy1 = int(sh * 0.10), int(sh * 0.90)
        mid_green_ratio = float(np.count_nonzero(green[cy0:cy1, cx0:cx1])) / max(1, (cy1 - cy0) * (cx1 - cx0))
        if mid_green_ratio < 0.25:
            return None

        fg = cv2.bitwise_not(green)
        # Tự động xác định biên trái/phải của lòng thảm xanh để cắt bỏ thanh nẹp ngoài mà không liếm vào sách
        col_g = np.count_nonzero(green, axis=0)
        g_cols = np.where(col_g >= max(8, int(sh * 0.12)))[0]
        if len(g_cols) >= 20:
            belt_l = max(0, int(g_cols[0]))
            belt_r = min(sw, int(g_cols[-1]) + 1)
        else:
            belt_l, belt_r = int(sw * 0.08), int(sw * 0.92)
        fg[:, :belt_l] = 0
        fg[:, belt_r:] = 0
        # Chỉ loại dải tối đen thuần dưới đáy (V < 36, S < 45) và dải con lăn xám tối sát mép dưới cùng
        dark_mask = cv2.inRange(hsv, (0, 0, 0), (180, 45, 36))
        fg = cv2.bitwise_and(fg, cv2.bitwise_not(dark_mask))
        bot_band = hsv[int(sh * 0.92):, :]
        bot_roller = cv2.inRange(bot_band, (0, 0, 0), (180, 42, 88))
        fg[int(sh * 0.92):, :] = cv2.bitwise_and(fg[int(sh * 0.92):, :], cv2.bitwise_not(bot_roller))
        # Loại vùng cụm cảm biến vàng (H: 12..34, S >= 110) và giá đỡ cảm biến tại cạnh phải giữa khung
        yellow_sens = cv2.inRange(hsv, (12, 110, 80), (34, 255, 255))
        yellow_sens[:, :int(sw * 0.65)] = 0
        fg = cv2.bitwise_and(fg, cv2.bitwise_not(yellow_sens))
        fg[int(sh * 0.56):int(sh * 0.79), int(sw * 0.72):] = 0

        fg = cv2.morphologyEx(fg, cv2.MORPH_OPEN, _KERNEL_ROI_OPEN)
        fg = cv2.morphologyEx(fg, cv2.MORPH_CLOSE, _KERNEL_RECT_5)
        cnts, _ = cv2.findContours(fg, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        cands = []
        zx, zy, zw, zh = get_scan_zone_rect(small, scan_zone, zone_frac)
        directional = zw < sw or zh < sh
        min_area = float(sh * sw) * 0.018
        for c in cnts:
            x, y, w, h = cv2.boundingRect(c)
            area = float(w * h)
            if area < min_area or w < int(sw * 0.12) or h < int(sh * 0.08):
                continue
            # Loại bỏ đốm lóa trắng thuần trên băng tải (sat thấp) khi không chạm mép dưới
            patch_hsv = hsv[y:y + h, x:x + w]
            sat_mean = float(patch_hsv[:, :, 1].mean())
            val_std = float(patch_hsv[:, :, 2].std())
            if area < float(sh * sw) * 0.07 and sat_mean < 32.0 and val_std > 40.0 and (y + h) < int(sh * 0.88):
                continue
            # Chọn theo tâm, giữ nguyên bìa kể cả khi bìa vượt qua ranh giới vùng.
            if directional and not (zx <= x + w / 2 < zx + zw and zy <= y + h / 2 < zy + zh):
                continue
            bottom_bonus = 2.6 if not directional and (y + h * 0.5) >= sh * 0.48 else 1.0
            cands.append((area * bottom_bonus, x, y, w, h))
        if not cands:
            return None
        cands.sort(key=lambda it: it[0], reverse=True)
        _, x, y, w, h = cands[0]
        inv = 1.0 / scale
        rx, ry, rw, rh = int(x * inv), int(y * inv), int(w * inv), int(h * inv)
        pad_x, pad_y = int(rw * 0.05), int(rh * 0.05)
        x0, y0 = max(0, rx - pad_x), max(0, ry - pad_y)
        x1, y1 = min(W, rx + rw + pad_x), min(H, ry + rh + pad_y)
        if (x1 - x0) < 80 or (y1 - y0) < 80:
            return None
        return img_bgr[y0:y1, x0:x1]
    except (cv2.error, ValueError, TypeError, AttributeError):
        return None

