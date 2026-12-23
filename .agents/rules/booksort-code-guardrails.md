---
trigger: always_on
---
# Quy chuẩn kỹ thuật BookSort AI (chống tái diễn lỗi)
- **Không viết chuỗi `if/elif` kéo dài:** Mọi bảng ánh xạ phân loại (tác giả SGK, mã DDC, 19 dãy BBK, nơi XB, đối chiếu môn) từ 3 nhánh trở lên phải dùng cấu trúc bảng dữ liệu (`tuple`/`dict`) + 1 vòng lặp duy nhất.
- **Nhận diện CT 2006 chỉ theo bằng chứng dương tính:** Tuyệt đối không suy đoán sách giáo khoa mới (CT 2018) là CT 2006 chỉ vì thiếu `bo_sach` hoặc `chuong_trinh`. Chỉ xác nhận `ct2006` khi có `chuong_trinh == "ct2006"`, môn đặc thù (`Đại số`, `Hình học`, `Giải tích`, `GDCD`, `Nâng cao`, `Cơ bản`), hoặc `nam_xb <= 2021`.
- **Thứ tự tác giả & từ khóa an toàn:** Không để phỏng đoán từ bìa trước (`cov_auth`) ghi đè Tổng Chủ biên chuẩn (`kntt_ct2018` / `ct2006_sgk`); dùng ranh giới từ (`\b...\b`) cho từ ngắn (`hoa`, `sinh`, `van`, `su`, `dia`, `co ban`) để không bắt nhầm sách văn học; sách có `la_sgk == False` hoặc từ khóa tham khảo (`học tốt`, `giải bài tập`, `tài liệu`, `luyện thi`...) không được gán vào ngăn `N11` hay khớp giá hóa đơn SGK.
- **Đồng bộ 3 luồng & 1 nguồn lưu DB:** Khi sửa luồng SLiMS/OCR/cache, phải kiểm tra đồng bộ cả 3 nơi (`src/booksort/ui/desktop_app.py`, `src/booksort/web/server_app.py`, `src/booksort/vision/slims_bg_worker.py`), dùng chung hàm lưu DB (`save_slims_book_to_db`, có fallback `isbn=None` khi trùng), không để `except Exception: pass` im lặng (`BLE001=0`, `S110=0`, `B=0` trên `src/booksort`), và chạy `pytest` toàn bộ trước khi kết thúc hoặc build `.exe`.
- **An toàn khi thu hẹp `except` & vòng lặp UI:**
  - Khi thu hẹp `except` trên parser bên thứ ba (`pypdf`, `openpyxl`, `python-docx`, `PIL`, `cv2`), luôn đưa exception gốc của thư viện (`PyPdfError`, `InvalidFileException`, `BadZipFile`, `cv2.error`...) vào tuple `ImportError`-safe và kèm test dữ liệu rác trả HTTP `400` (không phải `500`).
  - Mọi vòng lặp scheduler (`root.after`, worker loop) phải đặt lệnh reschedule trong `try/finally` (chỉ dừng khi cờ `_closing` bật) và bắt `LookupError`, `ArithmeticError`, `cv2.error`.
  - Không bỏ `.keys()` trên `sqlite3.Row` (vì `col in row` kiểm tra giá trị, không phải tên cột).
- **Cô lập test & bảo mật cứng:**
  - Mọi test sửa `os.chdir`, biến môi trường (`BOOKSORT_DATA_DIR`), hoặc global module attr (`TEMPLATES_DIR`) phải dùng `monkeypatch` (`tests/conftest.py` đã có guard `autouse=True`).
  - Kiểm tra `host_allowed()` + `origin_allowed()` **trước** `if not req_pin:` trên mọi endpoint ghi dữ liệu LAN dashboard.
  - Không dùng regex có nhóm lặp lồng nhau trên input không giới hạn (dùng hàm `O(n)` + test adversarial `50.000` ký tự `< 0.5s`).
- **Phân tầng model trong `/swarm` & giới hạn thao tác:**
  - Dùng **Gemini Helium** cho các worker thực thi & monitor, giữ **Gemini Neon (High)** cho reviewer (`verifier`).
  - Không sửa `esp32_firmware/`, không log/in API key, không tự bật web server local thường trực, không thêm decorative emoji vào `web_templates/*` hay Python.
