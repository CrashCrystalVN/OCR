# Chuẩn định dạng Benchmark BookSort AI (`schema v1.0`)

Mọi kết quả đo (offline, synthetic, hay cloud) đều phải xuất theo **1 schema JSON thống nhất** để so sánh công bằng giữa các phiên bản và model.

## 1. Metadata bắt buộc

| Trường | Kiểu | Ý nghĩa |
| :--- | :--- | :--- |
| `schema_version` | `str` | `"1.0"` |
| `run_id` | `str` | Mã lần chạy duy nhất (UTC timestamp + suffix) |
| `timestamp` | `str` | Thời gian UTC ISO-8601 |
| `git_commit` | `str` | SHA commit ngắn (hoặc `"unknown"`) |
| `dataset_id` | `str` | Ví dụ `"synthetic-v1"`, `"benchmark-external-v1"` |
| `dataset_sha256` | `str` | SHA-256 của file manifest đầu vào |
| `n` | `int` | Tổng số mẫu đánh giá (tối thiểu ghi rõ mẫu số thực tế) |
| `model_id` | `str` | `"offline"`, `"gemini-flash-lite-latest"`, ... |
| `provider` | `str` | `"local"`, `"gemini"`, `"openrouter"`, `"hybrid"` |
| `mode_key` | `str` | `"mode1"`, `"mode2"`, `"mode7"`, ... |
| `cache_mode` | `str` | `"cold"` hoặc `"warm"` |
| `pipeline_version` | `str` | Phiên bản gói / tag |

## 2. Hai chỉ số nhận diện tách bạch tuyệt đối

> **Cấm trộn lẫn** giữa "đọc được >= 4 ký tự" và "đúng thông tin sách".

1. **`metrics.exact_match`** (độ chính xác biên mục/phân loại thật):
   - `bin_exact_rate`: tỷ lệ đoán đúng ngăn (`1R`/`2R`/`PASS`/`REJECT`).
   - `title_norm_exact_rate`: tỷ lệ trùng khớp tên sách sau chuẩn hóa dấu/khoảng trắng.
   - `curriculum_exact_rate`: tỷ lệ đúng chương trình (`ct2006` vs `ct2018`).
   - `series_exact_rate`: tỷ lệ đúng bộ sách (`kntt` / `ctst` / `canh_dieu`).
   - `isbn_exact_rate`: tỷ lệ đúng ISBN-13 (tính trên các mẫu có ground truth ISBN).
   - `price_exact_rate`: tỷ lệ đúng giá bìa đơn cuốn (tính trên các mẫu có ground truth giá).
   - `all_core_fields_exact_rate`: tỷ lệ đúng **đồng thời** mọi trường ground truth có mặt ở mẫu đó.
2. **`metrics.ocr_readability`** (chỉ đo khả năng OCR thô):
   - `readable_ge4_rate`: tỷ lệ mẫu trích được `>= 4` ký tự chữ/số có nghĩa.

## 3. Hiệu năng & Chi phí

- `metrics.latency_ms`: `avg`, `p50`, `p95`, `min`, `max`
- `metrics.error_rate`: tỷ lệ lỗi/timeout
- `metrics.estimated_cost_usd_per_book`: chi phí ước tính / cuốn (`0.0` cho offline/synthetic)
