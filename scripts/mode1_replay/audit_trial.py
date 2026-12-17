"""Validate offline combined runs and score before and after grade checks."""

import argparse
import csv
import math
from pathlib import Path

ROUTES = {"10": "1R", "11": "2R", "12": "PASS"}


def summarize(rows):
    durations = []
    fixed = lost = right = before = eligible = checked = changed_other = timely = 0
    seen = set()
    for row in rows:
        key = (row["file"], row["scenario"])
        if key in seen:
            raise ValueError(f"Duplicate row {key}")
        seen.add(key)
        elapsed = float(row["cmd_ms"])
        if not math.isfinite(elapsed) or elapsed < 0 or int(row["commands"]) != 1:
            raise ValueError(f"Invalid command sample {key}")
        durations.append(elapsed)
        actual = row["decision"]
        first = row["before_badge"]
        badge = row["badge"]
        needs_check = first in ROUTES.values() and row["via"].startswith("CoverCNN")
        if needs_check:
            if not row["badge_ms"] or not 0 <= float(row["badge_ms"]) <= elapsed + 0.01:
                raise ValueError(f"Missing or invalid grade check {key}")
            checked += 1
        if badge and (not needs_check or badge not in ROUTES):
            raise ValueError(f"Unexpected grade {key}")
        if ROUTES.get(badge, first) != actual:
            raise ValueError(f"Inconsistent decision {key}")
        expected = ROUTES.get(row["grade"], "") if row["type"] == "belt" else ""
        if row["expected"] != expected:
            raise ValueError(f"Bad label {key}")
        if not expected:
            changed_other += first != actual
            continue
        eligible += 1
        before += first == expected
        right += actual == expected
        fixed += first != expected and actual == expected
        lost += first == expected and actual != expected
        timely += actual == expected and elapsed < 500
    if not eligible:
        raise ValueError("No belt labels")
    durations.sort()
    idx = (len(durations) - 1) * 0.95
    p95 = durations[int(idx)] + (idx % 1) * (durations[math.ceil(idx)] - durations[int(idx)])
    return dict(
        n=len(durations),
        labeled=eligible,
        checks=checked,
        before=before,
        correct=right,
        fixed=fixed,
        lost=lost,
        changed_other=changed_other,
        correct_under500=timely,
        under500=sum(t < 500 for t in durations),
        p95_ms=round(p95, 2),
        max_ms=max(durations),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports", type=Path, nargs="+")
    args = parser.parse_args()
    for path in args.reports:
        with path.open(encoding="utf-8-sig", newline="") as stream:
            print(path.name, summarize(csv.DictReader(stream)))


if __name__ == "__main__":
    main()
