"""
Benchmark & Inference EasyOCR (BookSortAI)
- Mô hình: EasyOCR (CRAFT + CRNN latin_g2_finetuned.pth)
- Tối ưu: quantize=False để nạp weight fine-tuned ổn định trên cả GPU CUDA và CPU.
"""
import glob
import os
import time
import cv2
import torch
import easyocr


def run_easyocr_benchmark(scans_dir: str = "firebase_hosting/scans", weights_path: str = "training_easyocr/latin_g2_finetuned.pth"):
    scans = sorted(glob.glob(os.path.join(scans_dir, "*.jpg")) + glob.glob(os.path.join(scans_dir, "*.png")))
    use_gpu = torch.cuda.is_available()

    reader = easyocr.Reader(["vi", "en"], gpu=use_gpu, quantize=False, verbose=False)
    if os.path.exists(weights_path):
        rec = reader.recognizer.module if hasattr(reader.recognizer, "module") else reader.recognizer
        rec.load_state_dict(torch.load(weights_path, map_location=("cuda" if use_gpu else "cpu"), weights_only=True))

    ok = 0
    t0 = time.perf_counter()
    for path in scans:
        img = cv2.imread(path)
        if img is None:
            continue
        res = reader.readtext(img, detail=0, paragraph=False)
        txt = " ".join(res).strip()
        alpha = sum(c.isalpha() for c in txt)
        if alpha >= 4:
            ok += 1

    dt = time.perf_counter() - t0
    total = len(scans)
    print(f"EasyOCR ({'GPU' if use_gpu else 'CPU'}): {ok}/{total} ({(ok / total * 100) if total else 0:.1f}%) trong {dt:.2f}s ({(dt / total) if total else 0:.2f}s/anh)")


if __name__ == "__main__":
    run_easyocr_benchmark()
