#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Ratchet check for Ruff BLE001 / S110 findings.

Fails CI if new blind-except (BLE001) or try-except-pass (S110) violations are added
above the committed baseline. Pass --update to record a lower baseline after cleanup.
"""

from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import subprocess
import sys


def collect_counts() -> dict[str, int]:
    proc = subprocess.run(
        [sys.executable, "-m", "ruff", "check", ".", "--select", "BLE,S110", "--output-format", "json"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if proc.returncode not in (0, 1):
        sys.stderr.write(f"ruff failed with exit {proc.returncode}: {proc.stderr}\n")
        raise SystemExit(proc.returncode or 2)
    items = json.loads(proc.stdout or "[]")
    counts = Counter(str(item.get("code") or "UNKNOWN") for item in items)
    return {
        "BLE001": int(counts.get("BLE001", 0)),
        "S110": int(counts.get("S110", 0)),
        "total": int(sum(counts.values())),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Enforce non-increasing BLE001/S110 baseline.")
    ap.add_argument(
        "--baseline",
        default=".ruff-ble-s110-baseline.json",
        help="Path to JSON baseline file.",
    )
    ap.add_argument(
        "--update",
        action="store_true",
        help="Write current counts to baseline file.",
    )
    args = ap.parse_args()

    baseline_path = Path(args.baseline)
    current = collect_counts()

    if args.update:
        baseline_path.write_text(json.dumps(current, indent=2) + "\n", encoding="utf-8")
        print(f"Updated {baseline_path}: {current}")
        return 0

    if not baseline_path.is_file():
        sys.stderr.write(f"Missing baseline file: {baseline_path}\n")
        return 2

    baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
    failed = False
    for key in ("BLE001", "S110", "total"):
        cur_v = int(current.get(key, 0))
        base_v = int(baseline.get(key, 0))
        status = "OK" if cur_v <= base_v else "REGRESSION"
        print(f"[{status}] {key}: current={cur_v}, baseline={base_v}")
        if cur_v > base_v:
            failed = True

    if failed:
        sys.stderr.write(
            "BLE/S110 ratchet failed: fix new blind except / try-except-pass findings.\n"
        )
        return 1

    if current["total"] < int(baseline.get("total", 0)):
        print(
            "Tip: counts improved below baseline. "
            f"Run: python scripts/check_lint_ratchet.py --baseline {baseline_path} --update"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
