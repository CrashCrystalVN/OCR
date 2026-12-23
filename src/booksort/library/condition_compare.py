# -*- coding: utf-8 -*-
"""
book_condition_compare.py - Thị giác máy tính kiểm tra chất lượng ảnh, vân tay bìa sách (pHash)
và so sánh hư hại sách Lúc Mượn vs Lúc Trả trên băng tải (chống nhiễu đọng sương / mờ ống kính).

Chức năng chính:
  1. compute_cover_phash(image_path): Tính mã băm tri giác 64-bit (dHash/pHash) để phân biệt:
     - Cùng tên sách nhưng KHÁC bìa / KHÁC ấn bản (Hamming distance > 18)
     - Quét lặp cùng 1 bản sách liên tiếp (Hamming distance <= 8)
  2. detect_fog_or_blur(img_bgr): Phát hiện nhiễu đọng sương (haze/condensation) và mờ nét (blur)
     dựa trên phương sai Laplacian + độ tương phản cục bộ RMS + chỉ số kênh tối (Dark Channel).
  3. dehaze_and_normalize(img_bgr): Khử sương nhẹ bằng CLAHE trong không gian màu LAB để tránh
     báo hư hại giả khi camera bị đọng sương hoặc thay đổi ánh sáng nhẹ.
  4. compare_book_condition(before_path, after_path, out_compare_path):
     - Căn chỉnh góc chụp bằng ORB + RANSAC Homography.
     - So sánh sai khác cấu trúc + màu sắc (vết bẩn, rách, quăn góc, mất chữ).
     - Vẽ khung đỏ đánh dấu từng vùng hư hại (#1, #2, ...) và ghép ảnh 3 khung (Lúc mượn | Lúc trả đánh dấu | Bản đồ chênh lệch).
"""

import os
import cv2
import numpy as np


def compute_cover_phash_from_array(img) -> str:
    """Tính 64-bit difference hash (dHash dạng 16 ký tự hex) trực tiếp từ mảng NumPy BGR/Gray trong RAM."""
    if img is None or getattr(img, "size", 0) == 0:
        return ""
    try:
        if img.ndim == 3 and img.shape[2] == 4:
            gray = cv2.cvtColor(img, cv2.COLOR_BGRA2GRAY)
        elif img.ndim == 3:
            gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        else:
            gray = img
        small = cv2.resize(gray, (9, 8), interpolation=cv2.INTER_AREA)
        diff = small[:, 1:] > small[:, :-1]
        bits = "".join("1" if b else "0" for b in diff.flatten())
        return f"{int(bits, 2):016x}"
    except (cv2.error, ValueError, TypeError, AttributeError):
        return ""


def compute_cover_phash(image_path: str) -> str:
    """Tính 64-bit difference hash (dHash dạng 16 ký tự hex) của ảnh bìa sách từ tệp đĩa."""
    if not image_path or not os.path.isfile(image_path):
        return ""
    try:
        data = np.fromfile(image_path, dtype=np.uint8)
        img = cv2.imdecode(data, cv2.IMREAD_GRAYSCALE)
        return compute_cover_phash_from_array(img)
    except (OSError, cv2.error, ValueError, TypeError):
        return ""


def phash_distance(h1: str, h2: str) -> int:
    """Khoảng cách Hamming (0..64) giữa 2 mã pHash hex. Trả về 64 nếu thiếu 1 trong 2."""
    if not h1 or not h2 or len(h1) != len(h2):
        return 64
    try:
        x = int(h1, 16) ^ int(h2, 16)
        return x.bit_count()
    except (ValueError, TypeError):
        return 64


def _imread_unicode(path: str):
    if not path or not os.path.isfile(path):
        return None
    try:
        data = np.fromfile(path, dtype=np.uint8)
        return cv2.imdecode(data, cv2.IMREAD_COLOR)
    except (OSError, cv2.error, ValueError, TypeError):
        return None


def _imwrite_unicode(path: str, img_bgr) -> bool:
    try:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        ext = os.path.splitext(path)[1] or ".jpg"
        ok, buf = cv2.imencode(ext, img_bgr, [int(cv2.IMWRITE_JPEG_QUALITY), 90])
        if ok:
            buf.tofile(path)
            return True
        return False
    except (OSError, cv2.error, ValueError, TypeError):
        return False


def detect_fog_or_blur(img_bgr) -> dict:
    """
    Phát hiện dấu hiệu camera bị đọng sương / mờ sương (condensation/haze) hoặc rung mờ:
      - sharpness: Phương sai Laplacian (ảnh rõ thường > 65; mờ/sương < 35).
      - contrast_rms: Độ lệch chuẩn độ sáng L-channel (ảnh đọng sương bị trắng đục, contrast < 32).
      - haze_ratio: Tỷ lệ độ sáng tối thiểu (Dark Channel trung bình cao > 125 khi có lớp sương trắng phủ).
    """
    if img_bgr is None or img_bgr.size == 0:
        return {"fog_warning": False, "blur_warning": False, "sharpness": 0.0, "contrast_rms": 0.0, "haze_index": 0.0, "message": ""}

    resized = cv2.resize(img_bgr, (480, 360), interpolation=cv2.INTER_AREA)
    if resized.ndim == 2:
        gray = resized
        min_ch = resized
    elif resized.ndim == 3 and resized.shape[2] == 4:
        gray = cv2.cvtColor(resized, cv2.COLOR_BGRA2GRAY)
        min_ch = np.min(resized[:, :, :3], axis=2)
    else:
        gray = cv2.cvtColor(resized, cv2.COLOR_BGR2GRAY)
        min_ch = np.min(resized, axis=2)
    sharpness = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    contrast_rms = float(gray.std())

    # Dark channel (kênh tối nhất ở mỗi pixel, lọc min 7x7): sương phủ làm nền tối bị nâng sáng lên cao
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (7, 7))
    dark_ch = cv2.erode(min_ch, kernel)
    haze_index = float(np.mean(dark_ch))

    # Đọng sương điển hình: độ tương phản thấp + mờ nét + kênh tối bị nâng sáng (màn sương đục)
    fog_warning = bool((contrast_rms < 34.0 and sharpness < 55.0) or (haze_index > 135.0 and contrast_rms < 40.0))
    blur_warning = bool(sharpness < 28.0 and not fog_warning)

    msg = ""
    if fog_warning:
        msg = (
            f"Cảnh báo đọng sương / mờ sương ống kính (Độ nét={sharpness:.0f}, Tương phản={contrast_rms:.0f}, Chỉ số sương={haze_index:.0f}). "
            "Hệ thống đã tự bật khử sương CLAHE để chống báo hư hại giả; khuyến nghị lau nhẹ camera nếu cần."
        )
    elif blur_warning:
        msg = f"Cảnh báo ảnh hơi mờ (Độ nét={sharpness:.0f}). Kết quả so sánh có thể kém nhạy với vết xước nhỏ."

    return {
        "fog_warning": fog_warning,
        "blur_warning": blur_warning,
        "sharpness": round(sharpness, 1),
        "contrast_rms": round(contrast_rms, 1),
        "haze_index": round(haze_index, 1),
        "message": msg,
    }


def dehaze_and_normalize(img_bgr, strong: bool = False):
    """Chuẩn hóa ánh sáng và khử lớp sương mù nhẹ bằng CLAHE trên kênh L (LAB)."""
    lab = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2LAB)
    l_ch, a_ch, b_ch = cv2.split(lab)
    clip = 3.2 if strong else 2.0
    clahe = cv2.createCLAHE(clipLimit=clip, tileGridSize=(8, 8))
    l_eq = clahe.apply(l_ch)
    merged = cv2.merge((l_eq, a_ch, b_ch))
    return cv2.cvtColor(merged, cv2.COLOR_LAB2BGR)


def _is_valid_homography(H, w: int, h: int) -> bool:
    """Kiểm tra ma trận Homography hợp lệ: lồi, không lật ngược, không co/phóng quá mức (0.55x..1.60x)."""
    if H is None or getattr(H, "shape", None) != (3, 3):
        return False
    if not np.all(np.isfinite(H)):
        return False
    try:
        det = float(np.linalg.det(H[:2, :2]))
        if not (0.25 <= det <= 4.0):
            return False
        corners = np.float32([[0, 0], [w, 0], [w, h], [0, h]]).reshape(-1, 1, 2)
        warped = cv2.perspectiveTransform(corners, H)
        if warped is None or not np.all(np.isfinite(warped)):
            return False
        quad = warped.reshape(4, 2).astype(np.float32)
        if not cv2.isContourConvex(quad):
            return False
        orig_area = float(max(1, w * h))
        warped_area = float(abs(cv2.contourArea(quad)))
        area_ratio = warped_area / orig_area
        return 0.55 <= area_ratio <= 1.60
    except (cv2.error, np.linalg.LinAlgError, ValueError, TypeError):
        return False


def _align_images(before_bgr, after_bgr):
    """Căn chỉnh ảnh Lúc trả khớp hình học với ảnh Lúc mượn bằng ORB + RANSAC Homography."""
    h, w = before_bgr.shape[:2]
    after_resized = cv2.resize(after_bgr, (w, h), interpolation=cv2.INTER_AREA)
    try:
        g1 = cv2.cvtColor(before_bgr, cv2.COLOR_BGR2GRAY)
        g2 = cv2.cvtColor(after_resized, cv2.COLOR_BGR2GRAY)
        orb = cv2.ORB_create(800)
        kp1, des1 = orb.detectAndCompute(g1, None)
        kp2, des2 = orb.detectAndCompute(g2, None)
        if des1 is None or des2 is None or len(kp1) < 12 or len(kp2) < 12:
            return after_resized, False, None

        bf = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True)
        matches = sorted(bf.match(des1, des2), key=lambda m: m.distance)
        good = matches[: min(60, len(matches))]
        if len(good) < 10:
            return after_resized, False, None

        pts1 = np.float32([kp1[m.queryIdx].pt for m in good]).reshape(-1, 1, 2)
        pts2 = np.float32([kp2[m.trainIdx].pt for m in good]).reshape(-1, 1, 2)
        H, mask = cv2.findHomography(pts2, pts1, cv2.RANSAC, 5.0)
        if H is None or mask is None or int(mask.sum()) < 8 or not _is_valid_homography(H, w, h):
            return after_resized, False, None

        aligned = cv2.warpPerspective(after_resized, H, (w, h), borderMode=cv2.BORDER_REPLICATE)
        return aligned, True, H
    except (cv2.error, np.linalg.LinAlgError, ValueError, TypeError, IndexError):
        return after_resized, False, None


def compare_book_condition(before_path: str, after_path: str, out_compare_path: str = "") -> dict:
    """
    So sánh ảnh bìa sách Lúc Mượn (`before_path`) và Lúc Trả (`after_path`):
      - Chống nhiễu camera bị đọng sương / thay đổi ánh sáng bằng kiểm tra chất lượng + khử sương CLAHE.
      - Căn chỉnh góc nghiêng băng tải bằng ORB Homography.
      - Khoanh vùng màu đỏ đánh số (#1, #2, ...) các vị trí nghi ngờ rách, bẩn, gãy góc, tróc bìa.
      - Xuất ảnh so sánh 3 khung trực quan nếu cung cấp `out_compare_path`.
    """
    img_before = _imread_unicode(before_path)
    img_after = _imread_unicode(after_path)
    if img_before is None:
        return {"ok": False, "error": "Không đọc được ảnh bìa lúc mượn"}
    if img_after is None:
        return {"ok": False, "error": "Không đọc được ảnh bìa lúc trả"}

    # Chuẩn kích thước chuẩn để xử lý nhanh (< 150ms) và ổn định
    target_w = 520
    scale = target_w / max(1, img_before.shape[1])
    target_h = max(240, min(720, int(round(img_before.shape[0] * scale))))
    before_std = cv2.resize(img_before, (target_w, target_h), interpolation=cv2.INTER_AREA)

    # 1. Kiểm tra đọng sương / mờ nét ở ảnh lúc trả
    q_before = detect_fog_or_blur(before_std)
    q_after = detect_fog_or_blur(img_after)
    fog_warning = bool(q_after["fog_warning"])
    blur_warning = bool(q_after["blur_warning"])

    # 2. Khử sương & chuẩn hóa độ sáng trước khi căn chỉnh và trừ ảnh (tính Homography đúng 1 lần)
    before_norm = dehaze_and_normalize(before_std, strong=q_before["fog_warning"])
    after_norm_raw = dehaze_and_normalize(img_after, strong=fog_warning)
    after_aligned, homography_ok, H = _align_images(before_norm, after_norm_raw)
    after_display_resized = cv2.resize(img_after, (target_w, target_h), interpolation=cv2.INTER_AREA)
    if homography_ok and H is not None:
        after_display = cv2.warpPerspective(after_display_resized, H, (target_w, target_h), borderMode=cv2.BORDER_REPLICATE)
    else:
        after_display = after_display_resized

    # 3. Tính bản đồ sai khác bất biến ánh sáng (LAB + Gradient)
    b_blur = cv2.GaussianBlur(before_norm, (5, 5), 0)
    a_blur = cv2.GaussianBlur(after_aligned, (5, 5), 0)

    lab_b = cv2.cvtColor(b_blur, cv2.COLOR_BGR2LAB).astype(np.float32)
    lab_a = cv2.cvtColor(a_blur, cv2.COLOR_BGR2LAB).astype(np.float32)

    # Bỏ qua độ lệch độ sáng toàn cục bằng cách căn chỉnh trung bình kênh L
    l_diff = np.abs((lab_b[:, :, 0] - lab_b[:, :, 0].mean()) - (lab_a[:, :, 0] - lab_a[:, :, 0].mean()))
    ab_diff = np.sqrt((lab_b[:, :, 1] - lab_a[:, :, 1]) ** 2 + (lab_b[:, :, 2] - lab_a[:, :, 2]) ** 2)

    # Kết hợp sai khác màu (vết mực/bẩn/rách lộ giấy trắng) + sai khác độ sáng cục bộ
    combined = np.clip(l_diff * 0.55 + ab_diff * 1.15, 0, 255).astype(np.uint8)

    # Nếu camera đang có dấu hiệu đọng sương -> nâng ngưỡng cao hơn để tránh nhiễu nền báo giả
    thresh_val = 46 if fog_warning else (40 if blur_warning else 34)
    _, mask = cv2.threshold(combined, thresh_val, 255, cv2.THRESH_BINARY)

    # Che viền ngoài 4% để tránh sai số viền khi căn chỉnh góc băng tải
    pad_x = max(6, int(target_w * 0.04))
    pad_y = max(6, int(target_h * 0.04))
    mask[:pad_y, :] = 0
    mask[-pad_y:, :] = 0
    mask[:, :pad_x] = 0
    mask[:, -pad_x:] = 0

    # Lọc nhiễu hạt nhỏ và gom vùng hư hại liền kề
    k_open = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    k_close = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (13, 13))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, k_open)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, k_close)

    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    total_area = float(target_w * target_h)
    min_region_area = total_area * (0.008 if fog_warning else 0.004)

    regions = []
    damaged_pixels = 0
    for cnt in sorted(contours, key=cv2.contourArea, reverse=True):
        area = cv2.contourArea(cnt)
        if area < min_region_area:
            continue
        x, y, rw, rh = cv2.boundingRect(cnt)
        area_pct = round((area / total_area) * 100.0, 2)
        damaged_pixels += area
        # Phân loại sơ bộ vị trí hư hại
        is_corner = (x < target_w * 0.18 or (x + rw) > target_w * 0.82) and (y < target_h * 0.18 or (y + rh) > target_h * 0.82)
        kind = "Quăn / Cấn góc bìa" if is_corner else ("Vết bẩn / Rách / Tróc bìa" if area_pct >= 1.5 else "Vết xước / Đốm bất thường")
        regions.append({
            "index": len(regions) + 1,
            "x": int(x),
            "y": int(y),
            "w": int(rw),
            "h": int(rh),
            "area_pct": area_pct,
            "kind": kind,
        })
        if len(regions) >= 8:
            break

    damage_score = round(min(100.0, (damaged_pixels / total_area) * 100.0), 2)
    alignment_failed = not bool(homography_ok)
    if alignment_failed:
        # Không căn chỉnh được góc chụp -> không tự gắn nhãn "Rách / Hư hại" tránh báo sai do lệch góc
        if damage_score >= 0.6 or len(regions) >= 1:
            suggested = "Cần kiểm tra thủ công (chưa căn chỉnh được góc)"
        else:
            suggested = "Tốt"
    elif damage_score >= 6.0 or len(regions) >= 4:
        suggested = "Rách / Hư hại"
    elif damage_score >= 2.2:
        suggested = "Tróc bìa"
    elif damage_score >= 0.6 or len(regions) >= 1:
        suggested = "Cấn góc nhẹ"
    else:
        suggested = "Tốt"

    # 4. Vẽ ảnh so sánh trực quan 3 khung: [Lúc mượn] | [Lúc trả có đánh dấu đỏ] | [Bản đồ nhiệt sai khác]
    annotated_after = after_display.copy()
    for reg in regions:
        x, y, rw, rh = reg["x"], reg["y"], reg["w"], reg["h"]
        cv2.rectangle(annotated_after, (x, y), (x + rw, y + rh), (25, 25, 235), 3)
        tag = f"#{reg['index']}"
        cv2.rectangle(annotated_after, (x, max(0, y - 24)), (x + 36, y), (25, 25, 235), -1)
        cv2.putText(annotated_after, tag, (x + 5, max(16, y - 6)), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 2, cv2.LINE_AA)

    heatmap = cv2.applyColorMap(cv2.normalize(combined, None, 0, 255, cv2.NORM_MINMAX), cv2.COLORMAP_JET)
    heatmap_blend = cv2.addWeighted(after_display, 0.55, heatmap, 0.45, 0)

    def _add_header(panel, title_ascii, bg_bgr):
        hdr = np.full((34, panel.shape[1], 3), bg_bgr, dtype=np.uint8)
        cv2.putText(hdr, title_ascii, (10, 23), cv2.FONT_HERSHEY_SIMPLEX, 0.58, (255, 255, 255), 1, cv2.LINE_AA)
        return np.vstack([hdr, panel])

    p1 = _add_header(before_std, "1. LUC MUON (GOC)", (140, 75, 30))
    p2 = _add_header(annotated_after, f"2. LUC TRA (PHAT HIEN: {len(regions)} DIEM)", (35, 35, 195) if regions else (70, 140, 45))
    p3 = _add_header(heatmap_blend, f"3. BAN DO SAI KHAC ({damage_score:.1f}%)", (90, 70, 50))
    sep = np.full((p1.shape[0], 4, 3), (230, 230, 230), dtype=np.uint8)
    composite = np.hstack([p1, sep, p2, sep, p3])

    saved_ok = False
    if out_compare_path:
        saved_ok = _imwrite_unicode(out_compare_path, composite)

    return {
        "ok": True,
        "homography_aligned": homography_ok,
        "alignment_failed": alignment_failed,
        "damage_score": damage_score,
        "damage_count": len(regions),
        "regions": regions,
        "suggested_condition": suggested,
        "fog_warning": fog_warning,
        "blur_warning": blur_warning,
        "fog_message": q_after["message"],
        "quality_before": q_before,
        "quality_after": q_after,
        "compare_saved": saved_ok,
        "compare_path": out_compare_path if saved_ok else "",
    }
