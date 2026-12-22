# Giấy phép Mã nguồn, Mô hình AI & Dữ liệu (LICENSES)

## 1. Mã nguồn BookSort AI

Mã nguồn của dự án BookSort AI được phát hành theo giấy phép **MIT** — xem [LICENSE](LICENSE).

## 2. Mô hình AI & Trọng số cục bộ

| Tệp / Thành phần | Nguồn gốc | Giấy phép | Ghi chú |
| :--- | :--- | :--- | :--- |
| `EasyOCR` (`latin_g2` base) | JaidedAI / EasyOCR | Apache-2.0 | Tự tải hoặc đóng gói từ cache EasyOCR |
| `RapidOCR` / `PP-OCR` (ONNX) | RapidAI / PaddleOCR | Apache-2.0 | Chạy CPU thông qua `rapidocr-onnxruntime` |
| `training_easyocr/latin_g2_finetuned.pth` | Fine-tuned từ `EasyOCR latin_g2` | Apache-2.0 (thành phần gốc) | Lưu bằng Git LFS |
| `exported_ocr_model/latin_g2_finetuned_ts.pt` | Bản TorchScript xuất từ `latin_g2_finetuned.pth` | Apache-2.0 (thành phần gốc) | Lưu bằng Git LFS |
| `training_easyocr/cover_mobilenetv3.pth` | Fine-tuned từ `torchvision` MobileNetV3 | BSD-3-Clause (`torchvision`) / MIT (code huấn luyện) | Lưu bằng Git LFS |
| `scripts/mode1_replay/badge.pth` | Trọng số nội bộ huấn luyện cho replay Mode 1 | MIT (nội bộ dự án) | Lưu bằng Git LFS |

## 3. Dữ liệu & Ảnh bìa sách

> **Lưu ý quan trọng:** Ảnh bìa sách thực tế và sách giáo khoa **KHÔNG** thuộc giấy phép MIT và **KHÔNG** được phân phối trong kho Git này (`.gitignore` chặn `*.jpg`, `*.png`, ...).

| Tập dữ liệu | Vị trí mô tả | Trạng thái trong Git | Giấy phép / Quyền sử dụng |
| :--- | :--- | :--- | :--- |
| `seed_covers/` | `seed_covers/manifest.json` | Chỉ manifest (không kèm ảnh) | Bản quyền ảnh thuộc NXB / nguồn gốc; chỉ dùng nội bộ để nghiên cứu/nhận diện |
| `benchmark_dataset/` | `benchmarks/manifest.json` | Chỉ manifest + SHA-256 | Bản quyền ảnh thuộc chủ sở hữu tương ứng; người dùng tự cung cấp cục bộ để tái lập benchmark |
| Bộ synthetic mini (`benchmarks/synthetic_gen.py`) | Sinh bằng code Pillow/OpenCV | Mã nguồn sinh ảnh theo MIT | Không chứa ảnh bìa hay thương hiệu thật có bản quyền |

## 4. Dịch vụ & API bên ngoài

Khi bật chế độ Cloud (`hybrid`, `gemini`, `openrouter`, tra cứu web):
- Google Gemini API, OpenRouter API, Serper.dev, Google Books API, Tiki API, OpenLibrary, PPDVN chịu điều khoản dịch vụ (ToS) riêng của từng nhà cung cấp.
- Chủ sở hữu hệ thống chịu trách nhiệm tuân thủ điều khoản sử dụng và quyền riêng tư khi gửi ảnh bìa hoặc truy vấn ra ngoài.
