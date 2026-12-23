"""
Tạo kho dữ liệu Offline cho BookSortAI:
1. Tải bìa SGK chuẩn (CT 2018) từ danh sách BOOKS trong train_hanhtrangso_ram.py về thư mục seed_covers/.
2. Sinh seed_covers/manifest.json gồm title, đường dẫn ảnh, nhãn Mode 1 (lớp 10/11/12/Khác) & Mode 2 (Tự nhiên/Xã hội/Khác).
3. Làm giàu book_metadata_cache.json cho Mode 3/tra cứu offline.
"""
import json
import os
import re
import sys
import requests

sys.path.insert(0, os.getcwd())
import app_gui_ocr as core
from training_easyocr.train_hanhtrangso_ram import BOOKS

SEED_DIR = os.path.join(os.getcwd(), "seed_covers")
MANIFEST_PATH = os.path.join(SEED_DIR, "manifest.json")
LABELS_4G_PATH = os.path.join(os.getcwd(), "training_easyocr", "4groups", "labels_gemma4.json")
CACHE_PATH = os.path.join(os.getcwd(), "book_metadata_cache.json")


def infer_labels(title: str, group_hint: str = ""):
    r1 = core.fast_rule_2servo(title, "mode1")
    r2 = core.fast_rule_2servo(title, "mode2")
    # Grade label: 0=Lớp 10, 1=Lớp 11, 2=Lớp 12, 3=Ngoài 10-12
    m_gr = re.search(r"\b(10|11|12)\b", title)
    if m_gr:
        gr_idx = {"10": 0, "11": 1, "12": 2}[m_gr.group(1)]
        gr_name = f"Lớp {m_gr.group(1)}"
        m1_bin = {"10": "1R", "11": "2R", "12": "PASS"}[m_gr.group(1)]
    else:
        gr_idx = 3
        gr_name = "Khác"
        m1_bin = "REJECT"

    # Subject group label: 0=Tự nhiên (1R), 1=Xã hội (2R), 2=Khác/Truyện (PASS)
    if group_hint in ("vh_vn", "vh_nn"):
        m2_idx, m2_name, m2_bin = 2, "Khác & Truyện", "PASS"
    elif r2 and r2[0] == "1R":
        m2_idx, m2_name, m2_bin = 0, "Tự nhiên", "1R"
    elif r2 and r2[0] == "2R":
        m2_idx, m2_name, m2_bin = 1, "Xã hội", "2R"
    else:
        m2_idx, m2_name, m2_bin = 2, "Khác & Truyện", "PASS"

    return {
        "grade_idx": gr_idx,
        "grade_name": gr_name,
        "mode1_bin": r1[0] if r1 else m1_bin,
        "group_idx": m2_idx,
        "group_name": m2_name,
        "mode2_bin": m2_bin,
    }


def main():
    os.makedirs(SEED_DIR, exist_ok=True)
    manifest = []
    sess = requests.Session()
    downloaded = 0

    for idx, (title, url) in enumerate(BOOKS):
        ext = ".jpg" if url.lower().endswith(".jpg") else ".png"
        fn = f"hts_{idx:03d}{ext}"
        fpath = os.path.join(SEED_DIR, fn)
        if not os.path.exists(fpath) or os.path.getsize(fpath) < 1024:
            try:
                r = sess.get(url, timeout=10)
                if r.status_code == 200 and len(r.content) >= 1024:
                    with open(fpath, "wb") as f:
                        f.write(r.content)
                    downloaded += 1
            except (requests.RequestException, OSError):
                continue
        if os.path.exists(fpath) and os.path.getsize(fpath) >= 1024:
            clean_title = title.split("(")[0].strip()
            lbl = infer_labels(clean_title)
            manifest.append({
                "title": title,
                "clean_title": clean_title,
                "path": os.path.join("seed_covers", fn),
                "source": "nxbgd",
                **lbl,
            })

    # Bổ sung từ 4groups/labels_gemma4.json nếu có
    if os.path.exists(LABELS_4G_PATH):
        try:
            with open(LABELS_4G_PATH, encoding="utf-8") as f:
                rows = json.load(f)
            for row in rows:
                if not row.get("ok") or not row.get("title"):
                    continue
                p_rel = os.path.relpath(row["path"], os.getcwd()) if os.path.isabs(row["path"]) else row["path"]
                if not os.path.exists(p_rel):
                    continue
                lbl = infer_labels(row["title"], group_hint=str(row.get("group") or ""))
                manifest.append({
                    "title": row["title"],
                    "clean_title": row["title"],
                    "path": p_rel,
                    "source": f"4groups:{row.get('group', '')}",
                    **lbl,
                })
        except (OSError, json.JSONDecodeError, ValueError, TypeError, KeyError) as e:
            print("[WARN] 4groups:", e)

    with open(MANIFEST_PATH, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)

    # Làm giàu book_metadata_cache.json cho tra cứu offline
    cache = {}
    if os.path.exists(CACHE_PATH):
        try:
            with open(CACHE_PATH, encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                cache = loaded
        except (OSError, json.JSONDecodeError, ValueError, TypeError):
            cache = {}

    added_cache = 0
    for item in manifest:
        key = core.normalize(item["clean_title"])
        if key and key not in cache:
            cache[key] = {
                "title": item["clean_title"],
                "publisher": "NXB Giáo dục Việt Nam" if item["source"] == "nxbgd" else "",
                "language": "vi",
                "categories": [item["group_name"], item["grade_name"]],
                "source": "offline_seed",
            }
            added_cache += 1

    with open(CACHE_PATH, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False, indent=2)

    print(f"[SEED] Downloaded new: {downloaded} | Total manifest covers: {len(manifest)} | Cache entries: {len(cache)} (+{added_cache})")


if __name__ == "__main__":
    main()
