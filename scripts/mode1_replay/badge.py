import cv2
import numpy as np


def badge_patches(frame, zone="bottom", fraction=0.52):
    h, w = frame.shape[:2]
    scale = min(1, 640 / max(h, w))
    work = cv2.resize(frame, (round(w * scale), round(h * scale)), interpolation=cv2.INTER_AREA) if scale < 1 else frame
    h, w = work.shape[:2]
    hsv = cv2.cvtColor(work, cv2.COLOR_BGR2HSV)
    hue, sat, value = cv2.split(hsv)
    candidates = []
    valid = (sat > 65) & (value > 90)
    for color in ((hue < 31) | (hue > 162), (hue > 92) & (hue < 131)):
        mask = (valid & color).astype(np.uint8)
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)))
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for c in contours:
            x, y, bw, bh = cv2.boundingRect(c)
            if not (0.03 * min(h, w) < min(bw, bh) and max(bw, bh) < 0.23 * min(h, w) and min(bw, bh) > 0.70 * max(bw, bh)):
                continue
            cx, cy = (x + bw * 0.5) / w, (y + bh * 0.5) / h
            pos = {"bottom": 1 - cy, "top": cy, "left": cx, "right": 1 - cx}.get(zone, 0)
            if pos > fraction or min(x, y, w - x - bw, h - y - bh) < 1:
                continue
            area = cv2.contourArea(c)
            circ = 4 * np.pi * area / max(1.0, cv2.arcLength(c, True) ** 2)
            if circ < 0.58 or area / (bw * bh) < 0.56:
                continue
            patch = work[y : y + bh, x : x + bw]
            candidates.append((circ * area, patch, (x, y, bw, bh)))
    candidates.sort(key=lambda z: z[0], reverse=True)
    return candidates[:3]


def normalize(patch):
    patch = cv2.resize(patch, (32, 32), interpolation=cv2.INTER_AREA).astype(np.float32)
    y, x = np.ogrid[:32, :32]
    dist = (x - 15.5) ** 2 + (y - 15.5) ** 2
    mask = dist < 13.65**2
    inside = dist < 10.5**2
    channel = patch[:, :, 1] * 0.60 + patch[:, :, 0] * 0.40
    avg = np.median(channel[(dist > 11.9**2) & (dist < 13.5**2)])
    base = channel - avg
    amplitude = np.percentile(np.abs(base[inside]), 98)
    if amplitude < 14:
        return None
    sign = 1 if np.percentile(base[inside], 95) > -np.percentile(base[inside], 5) else -1
    image = np.clip(base * (sign / amplitude), -0.1, 1.1)
    image[~mask] = 0
    return image


def read_grade(net, frame, zone="bottom", fraction=0.52, threshold=0.90, quarter_turns=0):
    """Return a single unambiguous grade. quarter_turns is clockwise camera correction."""
    import torch

    patches = []
    for _, patch, _ in badge_patches(frame, zone, fraction):
        image = normalize(np.rot90(patch, -quarter_turns))
        if image is not None:
            patches.append(image)
    if not patches:
        return ""
    with torch.inference_mode():
        probabilities = net(torch.from_numpy(np.stack(patches))[:, None]).softmax(1)
    grades = {("X", "10", "11", "12")[int(p.argmax())] for p in probabilities if int(p.argmax()) and p.max().item() >= threshold}
    return next(iter(grades)) if len(grades) == 1 else ""
