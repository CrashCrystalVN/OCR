import os
import glob
import hashlib
import requests
import cv2
import numpy as np

BASE_DIR = os.path.join(os.getcwd(), "training_easyocr", "4groups")
TARGETS = {
    "sgk_vn": {
        "target": 500,
        "queries": [
            "sách giáo khoa", "toán", "ngữ văn", "tiếng việt", "lịch sử", "địa lí",
            "vật lí", "hóa học", "sinh học", "tiếng anh", "tin học", "công nghệ",
            "giáo dục công dân", "âm nhạc", "mĩ thuật", "khoa học tự nhiên",
            "lớp 1", "lớp 2", "lớp 3", "lớp 4", "lớp 5", "lớp 6",
            "lớp 7", "lớp 8", "lớp 9", "lớp 10", "lớp 11", "lớp 12",
            "textbook", "mathematics", "physics", "chemistry", "biology", "history", "geography",
        ],
    },
    "vh_vn": {
        "target": 100,
        "queries": [
            "nguyễn nhật ánh", "nam cao", "tô hoài", "vũ trọng phụng", "ngô tất tố",
            "xuân diệu", "hàn mặc tử", "nguyễn du", "truyện kiều", "truyện ngắn việt nam",
            "tiểu thuyết việt nam", "văn học việt nam", "thơ việt nam", "hồ anh thái",
            "nguyễn ngọc tư", "bảo ninh", "dương thu hương",
        ],
    },
    "tham_khao": {
        "target": 100,
        "queries": [
            "bài tập toán", "từ điển", "luyện thi", "công thức", "sổ tay",
            "sách tham khảo", "ngữ pháp tiếng anh", "english grammar", "dictionary",
            "workbook", "study guide", "exam preparation", "encyclopedia", "handbook",
        ],
    },
    "vh_nn": {
        "target": 100,
        "queries": [
            "paulo coelho", "haruki murakami", "harry potter", "little prince", "hemingway",
            "agatha christie", "stephen king", "jane austen", "charles dickens",
            "tolstoy", "dostoevsky", "george orwell", "mark twain", "victor hugo",
        ],
    },
}

seen_hashes = set()
for g in TARGETS:
    gdir = os.path.join(BASE_DIR, g)
    os.makedirs(gdir, exist_ok=True)
    for p in glob.glob(os.path.join(gdir, "*.jpg")):
        try:
            with open(p, "rb") as f:
                seen_hashes.add(hashlib.md5(f.read()).hexdigest())
        except OSError as exc:
            print(f"[WARN] Bỏ qua ảnh lỗi {p}: {exc}")

session = requests.Session()
session.headers.update({"User-Agent": "BookSortAI/1.0"})


def download_valid_image(url: str, out_path: str) -> bool:
    try:
        r = session.get(url, timeout=8)
        if r.status_code != 200 or len(r.content) < 3000:
            return False
        h = hashlib.md5(r.content).hexdigest()
        if h in seen_hashes:
            return False
        arr = np.frombuffer(r.content, dtype=np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if img is None or min(img.shape[:2]) < 90:
            return False
        seen_hashes.add(h)
        cv2.imwrite(out_path, img, [cv2.IMWRITE_JPEG_QUALITY, 95])
        return True
    except (requests.RequestException, OSError, cv2.error, ValueError, TypeError):
        return False


def main():
    for gname, cfg in TARGETS.items():
        gdir = os.path.join(BASE_DIR, gname)
        cnt = len(glob.glob(os.path.join(gdir, "*.jpg")))
        print(f"[{gname}] Bat dau (da co {cnt}/{cfg['target']})...", flush=True)
        for q in cfg["queries"]:
            if cnt >= cfg["target"]:
                break
            for page in (1, 2):
                if cnt >= cfg["target"]:
                    break
                try:
                    resp = session.get(
                        "https://openlibrary.org/search.json",
                        params={"q": q, "limit": 50, "page": page, "fields": "cover_i"},
                        timeout=10,
                    )
                    docs = resp.json().get("docs") or []
                except (requests.RequestException, ValueError, TypeError, AttributeError):
                    docs = []
                if not docs:
                    break
                for d in docs:
                    if cnt >= cfg["target"]:
                        break
                    cid = d.get("cover_i")
                    if not cid:
                        continue
                    url = f"https://covers.openlibrary.org/b/id/{cid}-L.jpg"
                    out_p = os.path.join(gdir, f"{gname}_{cnt:04d}.jpg")
                    if download_valid_image(url, out_p):
                        cnt += 1
                        if cnt % 50 == 0:
                            print(f"  [{gname}] {cnt}/{cfg['target']}", flush=True)
        print(f"[{gname}] Hoan tat OpenLibrary: {cnt}/{cfg['target']}", flush=True)


if __name__ == "__main__":
    main()
