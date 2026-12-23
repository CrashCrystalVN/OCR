import os
import hashlib
import requests
import cv2
import numpy as np

BASE_DIR = os.path.join(os.getcwd(), "training_easyocr", "4groups")
GROUPS = {
    "sgk_vn": {
        "target": 120,
        "queries": [
            "sách giáo khoa", "toán lớp 10", "ngữ văn", "lịch sử", "địa lí",
            "vật lí", "hóa học", "sinh học", "tiếng anh", "giáo dục",
        ],
    },
    "vh_vn": {
        "target": 40,
        "queries": ["nguyễn nhật ánh", "nam cao", "tô hoài", "vũ trọng phụng", "truyện ngắn việt nam"],
    },
    "tham_khao": {
        "target": 40,
        "queries": ["bài tập toán", "từ điển", "luyện thi", "công thức", "sổ tay"],
    },
    "vh_nn": {
        "target": 40,
        "queries": ["paulo coelho", "haruki murakami", "harry potter", "little prince", "hemingway"],
    },
}

seen_hashes = set()
session = requests.Session()
session.headers.update({"User-Agent": "BookSortAI/1.0"})


def download_valid_image(url: str, out_path: str) -> bool:
    try:
        r = session.get(url, timeout=10)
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
    os.makedirs(BASE_DIR, exist_ok=True)
    for gname, cfg in GROUPS.items():
        gdir = os.path.join(BASE_DIR, gname)
        os.makedirs(gdir, exist_ok=True)
        cnt = len([f for f in os.listdir(gdir) if f.endswith(".jpg")])
        print(f"[{gname}] Bat dau (da co {cnt}/{cfg['target']})...")
        for q in cfg["queries"]:
            if cnt >= cfg["target"]:
                break
            try:
                resp = session.get(
                    "https://openlibrary.org/search.json",
                    params={"q": q, "limit": 30, "fields": "cover_i,title"},
                    timeout=12,
                )
                docs = resp.json().get("docs") or []
            except (requests.RequestException, ValueError, TypeError, AttributeError):
                docs = []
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
        print(f"[{gname}] Hoan tat: {cnt} anh doc nhat.")


if __name__ == "__main__":
    main()
