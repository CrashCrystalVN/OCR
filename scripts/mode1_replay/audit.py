"""Audit actual Mode 1 replay decisions against experimental badge readings."""

import argparse
import csv
from pathlib import Path
import time
import cv2
import numpy as np
from belt_check import green_fraction


def scenario_image(image, name):
    if name == "original":
        return image
    if name == "blur":
        return cv2.blur(image, (9, 3))
    if name == "jpeg":
        return cv2.imdecode(cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 42])[1], 1)
    if name == "light":
        return cv2.convertScaleAbs(image, alpha=1.24, beta=13)
    if name == "dark":
        return cv2.convertScaleAbs(image, alpha=0.68)
    raise ValueError(name)


def audit(row, score, threshold):
    before, after, expected = row["decision"], row["shadow_decision"], row["expected"]
    valid = expected in ("1R", "2R", "PASS") and row["type"] == "belt"
    changed = before != after
    ms = float(row["cmd_ms"]) + float(row["shadow_ms"])
    return {
        "weak_background": int(score < threshold),
        "changed": int(changed),
        "labeled": int(valid),
        "correct": int(valid and before == expected),
        "shadow_correct": int(valid and after == expected),
        "fixed": int(valid and changed and after == expected),
        "harmed": int(valid and changed and before == expected),
        "under_500": int(ms < 500),
        "correct_under_500": int(valid and after == expected and ms < 500),
        "estimated_ms": round(ms, 3),
    }


def run(images, reports, output, threshold):
    seen = set()
    details = []
    for file in reports:
        with file.open(encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                key = row["scenario"], row["file"]
                if key in seen:
                    raise ValueError(f"Duplicate input: {key}")
                seen.add(key)
                path = (images / row["file"]).resolve()
                if not path.is_relative_to(images.resolve()) or not path.is_file():
                    raise ValueError(path)
                image = cv2.imdecode(np.fromfile(path, dtype=np.uint8), 1)
                if image is None:
                    raise ValueError(path)
                frame = scenario_image(image, row["scenario"])
                start = time.perf_counter()
                score = green_fraction(frame)
                elapsed = (time.perf_counter() - start) * 1000
                details.append({**row, **audit(row, score, threshold), "green_fraction": round(score, 5), "check_ms": round(elapsed, 3)})
    if not details:
        raise ValueError("Empty reports")
    with output.open("x", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(details[0]))
        writer.writeheader()
        writer.writerows(details)
    print("scenario N labeled correct shadow_correct fixed harmed correct_under_500 phone_flags phones belt_flags belt P95_ms")
    for scenario in dict.fromkeys(r["scenario"] for r in details):
        rows = [r for r in details if r["scenario"] == scenario]
        counts = [sum(r[k] for r in rows) for k in ("labeled", "correct", "shadow_correct", "fixed", "harmed", "correct_under_500")]
        for kind in ["phone", "belt"]:
            group = [r for r in rows if r["type"] == kind]
            counts += [sum(r["weak_background"] for r in group), len(group)]
        print(scenario, len(rows), *counts, round(np.percentile([r["estimated_ms"] for r in rows], 95), 1))


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("images", type=Path)
    cli.add_argument("output", type=Path)
    cli.add_argument("reports", nargs="+", type=Path)
    cli.add_argument("--min-green", type=float, default=0.1)
    args = cli.parse_args()
    if not 0 <= args.min_green <= 1:
        cli.error("--min-green must be in [0, 1]")
    run(args.images, args.reports, args.output, args.min_green)
