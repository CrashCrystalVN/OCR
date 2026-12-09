import os
import sys
import glob
import json
import cv2

sys.path.insert(0, os.getcwd())
import gemini_vision as gv

with open("secrets.local.json", encoding="utf-8") as f:
    api_key = json.load(f)["openrouter_api_key"]

BASE_DIR = os.path.join(os.getcwd(), "training_easyocr", "4groups")
OUT_JSON = os.path.join(BASE_DIR, "labels_gemma4.json")

all_imgs = []
for g in ("sgk_vn", "vh_vn", "tham_khao", "vh_nn"):
    for p in sorted(glob.glob(os.path.join(BASE_DIR, g, "*.jpg"))):
        all_imgs.append((g, p))

print(f"[1/1] Bat dau gan nhan {len(all_imgs)} anh bang google/gemma-4-26b-a4b-it...")
results = []
for i, (grp, p) in enumerate(all_imgs):
    img = cv2.imread(p)
    if img is None:
        continue
    res = gv.classify_image_with_openrouter(
        img,
        api_key=api_key,
        mode_key="mode1",
        model_name="google/gemma-4-26b-a4b-it",
        timeout=12.0,
        roi_mode="full",
    )
    results.append({
        "group": grp,
        "path": p,
        "ok": bool(res.get("ok")),
        "title": res.get("title", ""),
        "category": res.get("category", ""),
        "subject": res.get("subject", ""),
        "grade": res.get("grade", ""),
        "bin": res.get("bin", ""),
        "confidence": res.get("confidence", 0.0),
        "via": res.get("via", ""),
    })
    if (i + 1) % 20 == 0 or (i + 1) == len(all_imgs):
        print(f"  Tien do: {i+1}/{len(all_imgs)}")

with open(OUT_JSON, "w", encoding="utf-8") as f:
    json.dump(results, f, ensure_ascii=False, indent=2)

ok_cnt = sum(1 for r in results if r["ok"] and r["title"])
print(f"HOAN TAT GAN NHAN: {ok_cnt}/{len(results)} anh co nhan sach -> {OUT_JSON}")
