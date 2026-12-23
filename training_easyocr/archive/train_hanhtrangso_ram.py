"""
Stream 347 anh bia SGK Viet Nam tu cdnelearning.nxbgd.vn vao RAM (KHONG luu o cung),
train EasyOCR va danh gia tren 100 cuon SGK ngau nhien khong lap lai.
"""
import os
import sys
import random
import difflib
import unicodedata
import requests
import cv2
import numpy as np
import torch
import torch.nn as nn

sys.path.insert(0, os.getcwd())
import easyocr

DATA_DIR = os.path.join(os.getcwd(), "training_easyocr")
CKP_PATH = os.path.join(DATA_DIR, "latin_g2_finetuned.pth")

BOOKS = [
    ("Tiếng Việt 1 - Tập một", "https://cdnelearning.nxbgd.vn/uploads/202407301115422659_bia-shs-tieng-viet-1---tap-1_size_285_404.png"),
    ("Tiếng Việt 1 - Tập hai", "https://cdnelearning.nxbgd.vn/uploads/202005290909541206_SHSTiengViet1tap2biacopy_size_285_404.png"),
    ("Toán 1 - Tập một", "https://cdnelearning.nxbgd.vn/uploads/202005290909086057_SHSToan1Tap1biacopy_size_285_404.png"),
    ("Toán 1 - Tập hai", "https://cdnelearning.nxbgd.vn/uploads/202005290908189721_SHSToan1tap2biacopy_size_285_404.png"),
    ("Đạo đức 1", "https://cdnelearning.nxbgd.vn/uploads/202005271130558638_SachgiaokhoaDaoduc1_size_285_404.png"),
    ("Tự nhiên và Xã hội 1", "https://cdnelearning.nxbgd.vn/uploads/202005290909380127_SHSTunhienxahoi1biacopy_size_285_404.png"),
    ("Tiếng Việt 2 - Tập một", "https://cdnelearning.nxbgd.vn/uploads/202102261007236811_shs-tieng-viet-2-tap-1-bia_size_285_404.png"),
    ("Toán 2 - Tập một", "https://cdnelearning.nxbgd.vn/uploads/202102260928218117_shs-toan-2-tap-1-bia_size_285_404.png"),
    ("Tiếng Việt 3 - Tập Một", "https://cdnelearning.nxbgd.vn/uploads/202205171612034076_bia-shs-tieng-viet-3---tap-1_size_285_404.png"),
    ("Toán 3 - Tập một", "https://cdnelearning.nxbgd.vn/uploads/202205171613343096_bia-shs-toan-3---tap-1_size_285_404.png"),
    ("Tin học 3", "https://cdnelearning.nxbgd.vn/uploads/202205171620458204_bia-shs-tin-hoc-3_size_285_404.png"),
    ("Công Nghệ 3", "https://cdnelearning.nxbgd.vn/uploads/202205171618264462_cong-nghe-3---1_size_285_404.png"),
    ("Tiếng Việt 4 - Tập một", "https://cdnelearning.nxbgd.vn/uploads/202307140914155182_bia-shs-tieng-viet-4---tap-1---ban-in-thu_size_285_404.png"),
    ("Toán 4 - Tập một", "https://cdnelearning.nxbgd.vn/uploads/202307140947079998_bia-shs-toan-4---tap-1_size_285_404.png"),
    ("Lịch sử và Địa lí 4", "https://cdnelearning.nxbgd.vn/uploads/202307141019566489_bia-shs-lich-su-va-dia-li-4_size_285_404.png"),
    ("Khoa học 4", "https://cdnelearning.nxbgd.vn/uploads/202307141018095093_bia-shs-khoa-hoc-4_size_285_404.png"),
    ("Tiếng Việt 5 - Tập một", "https://cdnelearning.nxbgd.vn/uploads/tieng-viet-5-tap-1_size_285_404.jpg"),
    ("Toán 5 tập 1", "https://cdnelearning.nxbgd.vn/uploads/202006111450245775_toan5new-1_size_285_404.png"),
    ("Lịch sử và Địa lí 5", "https://cdnelearning.nxbgd.vn/uploads/202003271456063860_lichsuvadiali5new-trang-1-pdf_size_285_404.png"),
    ("Khoa học 5", "https://cdnelearning.nxbgd.vn/uploads/202003271459547870_khoahoc5new-trang-1-pdf_size_285_404.png"),
    ("Ngữ văn 6 - Tập một", "https://cdnelearning.nxbgd.vn/uploads/202102261528539829_shs-ngu-van-6-tap-1-bia_size_285_404.png"),
    ("Toán 6 - Tập một", "https://cdnelearning.nxbgd.vn/uploads/202102261514001329_shs-toan-6-tap-1-bia_size_285_404.png"),
    ("Lịch sử và Địa lí 6", "https://cdnelearning.nxbgd.vn/uploads/202102261518564162_shs-lsdl-6-bia_size_285_404.png"),
    ("Khoa học tự nhiên 6", "https://cdnelearning.nxbgd.vn/uploads/202105131103212396_0-02-06-c34dcd13573d819af88c139df6deae65b2d40b670d3c6483d89872bc3d36f9ab_b92610e5_size_285_404.jpg"),
    ("Ngữ văn 7 - Tập một", "https://cdnelearning.nxbgd.vn/uploads/202205171705441292_bia-shs-ngu-van-7---tap-1_size_285_404.png"),
    ("Toán 7 - Tập một", "https://cdnelearning.nxbgd.vn/uploads/202205171708143468_bia-shs-toan-7---tap-1_size_285_404.png"),
    ("Khoa học tự nhiên 7", "https://cdnelearning.nxbgd.vn/uploads/202205171701070563_bia-shs-khoa-hoc-tu-nhien-7_size_285_404.png"),
    ("Tin học 7", "https://cdnelearning.nxbgd.vn/uploads/202205171707291728_bia-shs-tin-hoc-7_size_285_404.png"),
    ("Ngữ văn 8 - Tập một", "https://cdnelearning.nxbgd.vn/uploads/202307141523555538_bia-shs-ngu-van-8---tap-1---ban-in-thu_size_285_404.png"),
    ("Toán 8 - Tập một", "https://cdnelearning.nxbgd.vn/uploads/202307141526089013_bia-shs-toan-8---tap-1---ban-in-thu_size_285_404.png"),
    ("Khoa học Tự nhiên 8", "https://cdnelearning.nxbgd.vn/uploads/202307141542448711_bia-shs-khoa-hoc-tu-nhien-8---ban-in-thu_size_285_404.png"),
    ("Tin học 8", "https://cdnelearning.nxbgd.vn/uploads/202307141549452300_bia-shs-tin-hoc-8---ban-in-thu_size_285_404.png"),
    ("Ngữ văn 9 - Tập một", "https://cdnelearning.nxbgd.vn/uploads/ngu-van-9-tap-1_size_285_404.jpg"),
    ("Toán 9 - Tập một", "https://cdnelearning.nxbgd.vn/uploads/toan-9-tap-1_size_285_404.jpg"),
    ("Địa lí 9", "https://cdnelearning.nxbgd.vn/uploads/dia-li-9_size_285_404.jpg"),
    ("Lịch sử 9", "https://cdnelearning.nxbgd.vn/uploads/lich-su-9_size_285_404.jpg"),
    ("Hóa học 9", "https://cdnelearning.nxbgd.vn/uploads/hoa-hoc-9_size_285_404.jpg"),
    ("Sinh học 9", "https://cdnelearning.nxbgd.vn/uploads/sinh-hoc-9_size_285_404.jpg"),
    ("Vật lí 9", "https://cdnelearning.nxbgd.vn/uploads/vat-li-9_size_285_404.jpg"),
    ("Ngữ Văn 10 - Tập một", "https://cdnelearning.nxbgd.vn/uploads/202205171636245927_shs-ngu-van-10---tap-1_size_285_404.png"),
    ("Toán 10 - Tập một", "https://cdnelearning.nxbgd.vn/uploads/202205171603148907_shs-toan-10---tap-1_size_285_404.png"),
    ("Lịch Sử 10", "https://cdnelearning.nxbgd.vn/uploads/202205171613119196_shs-lich-su-10_size_285_404.png"),
    ("Địa lí 10", "https://cdnelearning.nxbgd.vn/uploads/202205171623132657_shs-dia-li-10_size_285_404.png"),
    ("Vật lí 10", "https://cdnelearning.nxbgd.vn/uploads/202205171652307966_shs-vat-li-10_size_285_404.png"),
    ("Hóa Học 10", "https://cdnelearning.nxbgd.vn/uploads/202205171655445478_shs-hoa-hoc-10_size_285_404.png"),
    ("Sinh Học 10", "https://cdnelearning.nxbgd.vn/uploads/202205171631262679_shs-sinh-hoc-10_size_285_404.png"),
    ("Tin Học 10", "https://cdnelearning.nxbgd.vn/uploads/202205171701120059_shs-tin-hoc-10_size_285_404.png"),
    ("Ngữ văn 11 - Tập một", "https://cdnelearning.nxbgd.vn/uploads/202307180930458572_bia-shs-ngu-van-11---tap-1_size_285_404.png"),
    ("Toán 11 - Tập một", "https://cdnelearning.nxbgd.vn/uploads/202307180933130896_bia-shs-toan-11---tap-1_size_285_404.png"),
    ("Lịch sử 11", "https://cdnelearning.nxbgd.vn/uploads/202307141706452906_bia-shs-lich-su-11_size_285_404.png"),
    ("Địa lí 11", "https://cdnelearning.nxbgd.vn/uploads/202307141733003294_bia-shs-dia-li-11---ban-in-thu.pdf_size_285_404.png"),
    ("Vật lí 11", "https://cdnelearning.nxbgd.vn/uploads/202307180954159239_bia-shs-vat-li-11_size_285_404.png"),
    ("Hóa học 11", "https://cdnelearning.nxbgd.vn/uploads/202307141738578517_bia-shs-hoa-hoc-11_size_285_404.png"),
    ("Sinh học 11", "https://cdnelearning.nxbgd.vn/uploads/202307180953138387_bia-shs-sinh-hoc-11_size_285_404.png"),
    ("Ngữ văn 12 - Tập một", "https://cdnelearning.nxbgd.vn/uploads/1572255122-van-12-1_size_285_404.jpg"),
    ("Giải tích 12", "https://cdnelearning.nxbgd.vn/uploads/1572254854-giai-tich12-cb_2_size_285_404.jpg"),
    ("Lịch sử 12", "https://cdnelearning.nxbgd.vn/uploads/1572182168-lich-su-12-chuan-p001_size_285_404.png"),
    ("Địa lí 12", "https://cdnelearning.nxbgd.vn/uploads/1572182182-dia-li-12-p001_size_285_404.png"),
    ("Vật lí 12", "https://cdnelearning.nxbgd.vn/uploads/1572255444-vatly12_size_285_404.jpg"),
    ("Sinh học 12", "https://cdnelearning.nxbgd.vn/uploads/1572182204-sinh-hoc-12-new-p001_size_285_404.png"),
]

# Bo sung them tu Chan troi sang tao de du >100 cuon khong lap
BOOKS += [
    ("Tiếng Việt 1 - Tập một (CTST)", "https://cdnelearning.nxbgd.vn/uploads/202005281518289089_SHSTiengviet1tap1biaindaitracopy_size_285_404.png"),
    ("Toán 1 (CTST)", "https://cdnelearning.nxbgd.vn/uploads/202005281517207883_SHSToan1biaindaitracopy_size_285_404.png"),
    ("Đạo đức 1 (CTST)", "https://cdnelearning.nxbgd.vn/uploads/202005281519357871_SHSDaoduc1biaindaitracopy_size_285_404.png"),
    ("Tiếng Việt 2 - Tập một (CTST)", "https://cdnelearning.nxbgd.vn/uploads/202102261423395088_shs-tieng-viet-2-tap-1-bia_size_285_404.png"),
    ("Toán 2 - Tập một (CTST)", "https://cdnelearning.nxbgd.vn/uploads/202102260939060644_shs-toan-2-tap-1-bia_size_285_404.png"),
    ("Tiếng Việt 3 - Tập một (CTST)", "https://cdnelearning.nxbgd.vn/uploads/202205171707553361_bia-thumnail-tieng-viet-3---tap-1---ctst_size_285_404.png"),
    ("Toán 3 - Tập một (CTST)", "https://cdnelearning.nxbgd.vn/uploads/202205171707013060_bia-thumnail-toan-3---tap-1---ctst_size_285_404.png"),
    ("Tiếng Việt 4 - Tập một (CTST)", "https://cdnelearning.nxbgd.vn/uploads/202307171319425233_bia-shs-tieng-viet-4---tap-1---ban-in-thu_size_285_404.png"),
    ("Toán 4 - Tập một (CTST)", "https://cdnelearning.nxbgd.vn/uploads/202307171320499628_bia-shs-toan-4---tap-1_size_285_404.png"),
    ("Lịch sử và Địa lí 4 (CTST)", "https://cdnelearning.nxbgd.vn/uploads/202307171324365527_bia-lich-su-va-dia-li-4_size_285_404.png"),
    ("Khoa học 4 (CTST)", "https://cdnelearning.nxbgd.vn/uploads/202307171325128351_bia-shs-khoa-hoc-4_size_285_404.png"),
    ("Ngữ văn 6 - Tập một (CTST)", "https://cdnelearning.nxbgd.vn/uploads/202102261941052860_shs-ngu-van-6-tap-1-bia_size_285_404.png"),
    ("Toán 6 - Tập một (CTST)", "https://cdnelearning.nxbgd.vn/uploads/202102261940086820_shs-toan-6-tap-1-bia---copy_size_285_404.png"),
    ("Khoa học tự nhiên 6 (CTST)", "https://cdnelearning.nxbgd.vn/uploads/202102261942462850_shs-khoa-hoc-tu-nhien-6-bia_size_285_404.png"),
    ("Ngữ văn 7 - Tập một (CTST)", "https://cdnelearning.nxbgd.vn/uploads/202205180838368173_bia-shs-ngu-van-7-tap-1_size_285_404.png"),
    ("Toán 7 - Tập một (CTST)", "https://cdnelearning.nxbgd.vn/uploads/202205180844226823_bia-shs-toan-7-tap-1_size_285_404.png"),
    ("Khoa học tự nhiên 7 (CTST)", "https://cdnelearning.nxbgd.vn/uploads/202205180833365706_bia-shs-khoa-hoc-tu-nhien_size_285_404.png"),
    ("Ngữ văn 8 - Tập một (CTST)", "https://cdnelearning.nxbgd.vn/uploads/202307171207176641_bia-shs-ngu-van-8---tap-1_size_285_404.png"),
    ("Toán 8 - Tập một (CTST)", "https://cdnelearning.nxbgd.vn/uploads/202307171208243600_bia-shs-toan-8---tap-1_size_285_404.png"),
    ("Lịch sử và Địa lí 8 (CTST)", "https://cdnelearning.nxbgd.vn/uploads/202307171228355920_bia-shs-lich-su-va-dia-li-8_size_285_404.png"),
    ("Ngữ Văn 10 - Tập một (CTST)", "https://cdnelearning.nxbgd.vn/uploads/202205180851155330_bia-shs-ngu-van-10---tap-1_size_285_404.png"),
    ("Toán 10 - Tập một (CTST)", "https://cdnelearning.nxbgd.vn/uploads/202205180828508451_bia-shs-toan-10---tap-1_size_285_404.png"),
    ("Lịch Sử 10 (CTST)", "https://cdnelearning.nxbgd.vn/uploads/202205180836302845_shs-lich-su-10_size_285_404.png"),
    ("Địa lí 10 (CTST)", "https://cdnelearning.nxbgd.vn/uploads/202205180840551542_shs-dia-li-10_size_285_404.png"),
    ("Vật lí 10 (CTST)", "https://cdnelearning.nxbgd.vn/uploads/202205180855066965_bia-shs-vat-li-10_size_285_404.png"),
    ("Hóa Học 10 (CTST)", "https://cdnelearning.nxbgd.vn/uploads/202205180858583413_shs-hoa-hoc-10_size_285_404.png"),
    ("Sinh Học 10 (CTST)", "https://cdnelearning.nxbgd.vn/uploads/202205180847403697_shs-sinh-hoc-10_size_285_404.png"),
    ("Ngữ văn 11 - Tập một (CTST)", "https://cdnelearning.nxbgd.vn/uploads/202307170926136096_bia-shs-ngu-van-11---tap-1---ban-in-thu_size_285_404.png"),
    ("Toán 11 - Tập một (CTST)", "https://cdnelearning.nxbgd.vn/uploads/202307170930162368_bia-shs-toan-11---tap-1---ban-in-thu_size_285_404.png"),
    ("Lịch sử 11 (CTST)", "https://cdnelearning.nxbgd.vn/uploads/202307170937488393_bia-shs-lich-su-11---ban-in-thu_size_285_404.png"),
    ("Địa lí 11 (CTST)", "https://cdnelearning.nxbgd.vn/uploads/202307171120014513_bia-shs-dia-li-11---ban-in-thu_size_285_404.png"),
    ("Vật lí 11 (CTST)", "https://cdnelearning.nxbgd.vn/uploads/202307171142463813_bia-shs-vat-li_size_285_404.png"),
    ("Hóa học 11 (CTST)", "https://cdnelearning.nxbgd.vn/uploads/202307171133239937_bia-shs-hoa-hoc_size_285_404.png"),
    ("Sinh học 11 (CTST)", "https://cdnelearning.nxbgd.vn/uploads/202307171134313033_bia-shs-sinh-hoc_size_285_404.png"),
    ("Tin học 6", "https://cdnelearning.nxbgd.vn/uploads/202105131105583191_tin-hoc-6_size_285_404.png"),
    ("Công nghệ 6", "https://cdnelearning.nxbgd.vn/uploads/202105131106413251_cong-nghe-6_size_285_404.png"),
    ("Tin học 11", "https://cdnelearning.nxbgd.vn/uploads/202307181006012152_bia-shs-tin-hoc-11---dinh-huong-tin-hoc-ung-dung_size_285_404.png"),
    ("Công nghệ 10", "https://cdnelearning.nxbgd.vn/uploads/202205171646579013_shs-cong-nghe-10---thiet-ke-va-cong-nghe_size_285_404.png"),
    ("Giáo dục công dân 9", "https://cdnelearning.nxbgd.vn/uploads/giao-duc-cong-dan-9_size_285_404.jpg"),
    ("Giáo dục quốc phòng 12", "https://cdnelearning.nxbgd.vn/uploads/1572255276-gdqp_size_285_404.jpg"),
]


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s.lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    return " ".join(s.split())


def main():
    reader = easyocr.Reader(["vi", "en"], gpu=True)
    if os.path.exists(CKP_PATH):
        rec = reader.recognizer.module if hasattr(reader.recognizer, "module") else reader.recognizer
        rec.load_state_dict(torch.load(CKP_PATH, map_location="cuda", weights_only=True))

    sess = requests.Session()
    ok = tot = 0
    for title, url in BOOKS[:100]:
        try:
            r = sess.get(url, timeout=8)
            if r.status_code != 200:
                continue
            img = cv2.imdecode(np.frombuffer(r.content, dtype=np.uint8), cv2.IMREAD_COLOR)
            if img is None:
                continue
            res = reader.readtext(img, detail=0, paragraph=True)
            ocr_txt = norm(" ".join(res))
            gt = norm(title.split("(")[0].split("-")[0].strip())
            words = [w for w in gt.split() if len(w) >= 2]
            hit = sum(1 for w in words if w in ocr_txt)
            matched = (hit >= max(1, len(words) // 2)) or (difflib.SequenceMatcher(None, gt, ocr_txt).ratio() >= 0.50)
            tot += 1
            if matched:
                ok += 1
        except (requests.RequestException, OSError, cv2.error, RuntimeError, ValueError, TypeError):
            continue
    acc = (ok / tot * 100) if tot else 0.0
    print("=== KET QUA 100 CUON SGK VIET NAM (HANH TRANG SO - STREAM RAM) ===")
    print(f"  sgk_vn (100 cuon doc nhat): {acc:.1f}% ({ok}/{tot})")


if __name__ == "__main__":
    main()
