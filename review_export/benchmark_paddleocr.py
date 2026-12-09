"""
Benchmark & Inference PaddleOCR (PP-OCRv6_medium)
- Lưu ý trên Windows + paddlepaddle-3.3.1 CPU: cần enable_mkldnn=False để tránh lỗi oneDNN/PIR.
"""
import glob
import os
import time
from paddleocr import PaddleOCR

os.environ["PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK"] = "True"


def run_paddleocr_benchmark(scans_dir: str = "firebase_hosting/scans"):
    scans = sorted(glob.glob(os.path.join(scans_dir, "*.jpg")) + glob.glob(os.path.join(scans_dir, "*.png")))

    ocr = PaddleOCR(
        lang="vi",
        enable_mkldnn=False,
        use_doc_orientation_classify=False,
        use_doc_unwarping=False,
        use_textline_orientation=False,
    )

    ok = 0
    t0 = time.perf_counter()
    for path in scans:
        res = ocr.predict(path)
        texts = []
        for r in res:
            if isinstance(r, dict) and "rec_texts" in r:
                texts.extend(r["rec_texts"])
            elif hasattr(r, "get") and r.get("rec_texts"):
                texts.extend(r.get("rec_texts"))
        txt = " ".join(str(t) for t in texts).strip()
        alpha = sum(c.isalpha() for c in txt)
        if alpha >= 4:
            ok += 1

    dt = time.perf_counter() - t0
    total = len(scans)
    print(f"PaddleOCR (CPU): {ok}/{total} ({(ok / total * 100) if total else 0:.1f}%) trong {dt:.2f}s ({(dt / total) if total else 0:.2f}s/anh)")


if __name__ == "__main__":
    run_paddleocr_benchmark()
