"""Offline check of green conveyor visibility, independent of book grade and route."""

import cv2
import numpy as np


def green_fraction(frame):
    h, w = frame.shape[:2]
    scale = min(1.0, 320 / max(h, w))
    small = cv2.resize(frame, (max(1, round(w * scale)), max(1, round(h * scale))), interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, (42, 55, 22), (95, 255, 215))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    _, _, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    return float(max(stats[1:, cv2.CC_STAT_AREA], default=0)) / mask.size
