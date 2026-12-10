---
trigger: always_on
---
# Quy chuẩn kỹ thuật BookSort AI (chống tái diễn lỗi)
- **Không viết chuỗi `if/elif` kéo dài:** Mọi bảng ánh xạ phân loại (tác giả SGK, mã DDC, 19 dãy BBK, nơi XB, đối chiếu môn) từ 3 nhánh trở lên phải dùng cấu trúc bảng dữ liệu (`tuple`/`dict`) + 1 vòng lặp duy nhất.
- **Nhận diện CT 2006 chỉ theo bằng chứng dương tính:** Tuyệt đối không suy đoán sách giáo khoa mới (CT 2018) là CT 2006 chỉ vì thiếu `bo_sach` hoặc `chuong_trinh`. Chỉ xác nhận `ct2006` khi có `chuong_trinh == "ct2006"`, môn đặc thù (`Đại số`, `Hình học`, `Giải tích`, `GDCD`, `Nâng cao`, `Cơ bản`), hoặc `nam_xb <= 2021`.
- **Thứ tự tác giả & từ khóa an toàn:** Không để phỏng đoán từ bìa trước (`cov_auth`) ghi đè Tổng Chủ biên chuẩn (`kntt_ct2018` / `ct2006_sgk`); dùng ranh giới từ (`\b...\b`) cho từ ngắn (`hoa`, `sinh`, `van`, `su`, `dia`, `co ban`) để không bắt nhầm sách văn học; sách có `la_sgk == False` hoặc từ khóa tham khảo (`học tốt`, `giải bài tập`, `tài liệu`, `luyện thi`...) không được gán vào ngăn `N11` hay khớp giá hóa đơn SGK.
- **Đồng bộ 3 luồng & 1 nguồn lưu DB:** Khi sửa luồng SLiMS/OCR/cache, phải kiểm tra đồng bộ cả 3 nơi (`ui_modern.py`, `dashboard_server.py`, `booksort/vision/slims_bg_worker.py`), dùng chung hàm lưu DB (`save_slims_book_to_db`, có fallback `isbn=None` khi trùng), không để `except Exception: pass` im lặng, và chạy `unittest` toàn bộ trước khi kết thúc hoặc build `.exe`.
