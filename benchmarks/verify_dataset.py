#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Kiểm chứng SHA-256 cho gói ảnh benchmark ngoài Git theo benchmarks/manifest.json."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_manifest(manifest_path: Path, images_dir: Path) -> tuple[int, int, int]:
    entries = json.loads(manifest_path.read_text(encoding="utf-8"))
    ok = missing = mismatch = 0
    for item in entries:
        rel = str(item.get("file") or "").replace("\\", "/")
        if not rel:
            continue
        p = images_dir / rel
        if not p.is_file():
            missing += 1
            continue
        expected = str(item.get("sha256") or "").strip().lower()
        if not expected:
            ok += 1
            continue
        if sha256_file(p).lower() == expected:
            ok += 1
        else:
            mismatch += 1
            print(f"[MISMATCH] {rel}")
    return ok, missing, mismatch


def main() -> int:
    ap = argparse.ArgumentParser(description="Verify external benchmark images against SHA-256 manifest.")
    ap.add_argument("--manifest", default=str(ROOT / "benchmarks" / "manifest.json"))
    ap.add_argument("--images-dir", default=str(ROOT / "benchmark_dataset"))
    args = ap.parse_args()

    mp = Path(args.manifest)
    if not mp.is_file():
        print(f"Missing manifest: {mp}", file=sys.stderr)
        return 2
    ok, missing, mismatch = verify_manifest(mp, Path(args.images_dir))
    print(f"Verified: ok={ok}, missing={missing}, mismatch={mismatch}")
    if mismatch > 0:
        return 1
    if missing > 0 and ok == 0:
        print("External image pack not installed locally (expected on fresh clones; use --dataset synthetic for CI).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
