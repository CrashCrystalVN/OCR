---
name: slims-book-lookup
description: "Làm việc với tra cứu metadata/giá/ảnh bìa và xuất SLiMS của BookSort AI. Dùng khi sửa book_lookup.py, slims_exporter.py, library_digitization.py, cover lookup hoặc cache tra cứu."
---

# SLiMS Book Lookup

## Ngữ cảnh dự án

- Repo: `C:\Users\vuasu\Documents\OCR`
- Các file chính: `book_lookup.py`, `library_digitization.py`, `slims_exporter.py`, `dashboard_server.py`.
- Test liên quan: `tests/test_book_lookup.py`, `tests/test_lookup_slims_optimization.py`, `tests/test_library_standards.py`, `tests/test_library_digitization.py`, `tests/test_slims_exporter.py`.

## Quyết định thiết kế cần giữ

- Ảnh bìa:
  - Sách tiếng Việt có dấu: ưu tiên Tiki -> Google Books -> OpenLibrary.
  - Sách không dấu/ngoại ngữ: ưu tiên Google Books -> OpenLibrary -> Tiki.
  - Lọc `_POISONED_COVER_MARKERS`, kiểm tra title match, chuẩn hóa HTTPS, cache 24h.
  - Luôn kiểm tra URL bằng `_safe_cover_url` / `_is_safe_external_url`: chặn localhost, loopback/private/link-local/multicast/reserved/unspecified và scheme không phải http(s).
  - `_dl_thumb` giới hạn thumbnail tối đa 2.5 MB.
- Tốc độ và độ bền:
  - Tiki circuit breaker: mở 60 giây sau 2 lỗi liên tiếp (403/429/5xx/timeout); dùng `_tiki_circuit_allows`, `_tiki_circuit_note`, `_reset_tiki_circuit`.
  - Cache dùng chung: raw Tiki search, Tiki product detail (7 ngày, single-flight, `_fetch_tiki_product_detail_uncached`), Google Books snippets, Sapo search, kết quả `lookup_slims_web_match`, metadata cache (hỗ trợ list + negative cache 300s).
  - Cache dHash bìa SLiMS bền vững trong `slims_cover_cache.json`; ghi atomic/debounce; xóa cache khi clear.
  - Timeout mọi request mạng; lookup/cover lookup không được chặn vô hạn.
  - `vietnam_book_search` có ngân sách ~1.25s và dừng sớm khi đủ kết quả; `enrich_slims_with_web_search` cache theo key title/publisher/program/author/isbn/series/year.
- SLiMS:
  - `_match_signature` dùng LRU và trả bản copy.
  - `match_scanned_book_to_invoice` giữ guard CT2006/CT2018.
  - Không tự ý bulk-scrape sàn; ưu tiên cache và nguồn chính thức.

## Kiểm thử và vệ sinh dữ liệu

```powershell
$d="C:\Users\vuasu\Documents\OCR"; $env:PYTHONPATH=$d
python -m unittest tests.test_book_lookup tests.test_lookup_slims_optimization tests.test_library_standards tests.test_library_digitization tests.test_slims_exporter
python -m ruff check "$d" --select F,E9,E722 --ignore F401 --output-format concise
```

- Sau khi test, kiểm tra `git status` và khôi phục các file bị test làm thay đổi: `inventory.json`, `book_metadata_cache.json`, `slims_cover_cache.json`.
- Khi thêm nguồn/URL mới, bổ sung test cho URL safety và thứ tự nguồn.
- Không hứa 100% ảnh không watermark với ảnh do người bán tải lên sàn; nêu rõ giới hạn này.
