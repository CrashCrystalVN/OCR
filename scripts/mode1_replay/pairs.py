"""Compare a grade read with the same digit rotated 180 degrees. No device access."""

from pathlib import Path
import argparse
import csv
import time

import cv2
import numpy as np
import torch
from audit import scenario_image
from badge import normalize, badge_patches
from train import model


def read_pair(net, frame, threshold):
    images = []
    for _, patch, _ in badge_patches(frame):
        x = normalize(patch)
        if x is not None:
            images.extend([x, x[::-1, ::-1]])
    if not images:
        return ""
    with torch.inference_mode():
        p = net(torch.from_numpy(np.stack(images))[:, None]).softmax(1).reshape(-1, 2, 4)
    grades = set()
    for pair in p:
        first, second = pair.argmax(1).tolist()
        if first and first == second and pair.mean(0)[first].item() >= threshold:
            grades.add(("X", "10", "11", "12")[first])
    return next(iter(grades)) if len(grades) == 1 else ""


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("images", type=Path)
    parser.add_argument("labels", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--threshold", type=float, default=0.80)
    args = parser.parse_args()
    net = model()
    net.load_state_dict(torch.load(Path(__file__).with_name("badge.pth"), map_location="cpu", weights_only=True))
    net.eval()
    torch.set_num_threads(2)
    cv2.setNumThreads(1)
    with args.labels.open(encoding="utf-8-sig") as labels:
        rows = list(csv.DictReader(labels))
    with args.output.open("x", encoding="utf-8-sig", newline="") as output:
        w = csv.writer(output)
        w.writerow(["scenario", "file", "pair_grade", "pair_ms"])
        for scenario in ["original", "jpeg", "blur", "light", "dark"]:
            correct = found = 0
            for row in rows:
                path = (args.images / row["file"]).resolve()
                if not path.is_relative_to(args.images.resolve()) or not path.is_file():
                    raise ValueError(path)
                frame = scenario_image(cv2.imdecode(np.fromfile(path, np.uint8), 1), scenario)
                t = time.perf_counter()
                grade = read_pair(net, frame, args.threshold)
                w.writerow([scenario, row["file"], grade, round(1000 * (time.perf_counter() - t), 3)])
                if grade and row.get("type") == "belt" and row["expected_grade"] in ("10", "11", "12"):
                    found += 1
                    correct += int(row["expected_grade"] == grade)
            print(scenario, correct, found)


if __name__ == "__main__":
    main()
