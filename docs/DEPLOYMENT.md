# Hướng dẫn Triển khai An toàn (LAN / Production)

## 1. WSGI Server mặc định: Waitress

Từ bản `0.2.0`, máy chủ Web (`booksort-web` / `python -m booksort.web.cli`) dùng **Waitress** thay cho Werkzeug dev server:
- Chạy đa luồng ổn định (mặc định `threads=8`).
- Chỉ dùng Werkzeug khi debug cục bộ bằng cách đặt `BOOKSORT_USE_WERKZEUG=1`.

## 2. Cấu hình PIN & Cookie phiên

- Đặt `BOOKSORT_ADMIN_PIN` (hoặc `admin_pin` trong `secrets.local.json`, xem [secrets.example.json](../secrets.example.json)).
- Server **từ chối khởi động** khi `--host` khác `127.0.0.1`/`::1` nếu chưa đặt PIN.
- Rate-limit tự động: khóa IP tạm (`HTTP 429`) sau 8 lần nhập sai PIN trong 60 giây.
- Cookie `booksort_pin` gắn cờ `HttpOnly; SameSite=Strict`, và tự gắn `Secure` khi chạy sau HTTPS hoặc khi đặt `BOOKSORT_HTTPS=1`.
- Chống CSRF & DNS rebinding (áp dụng **cả khi chưa đặt PIN**): mọi request ghi `/api/*` kiểm tra `Origin` (khớp `Host`) và `Sec-Fetch-Site != cross-site`; mọi request kiểm tra danh sách `Host` hợp lệ (`127.0.0.1`, `localhost`, `::1`, địa chỉ IP trực tiếp khi đã bật PIN, và các tên miền khai báo qua `BOOKSORT_ALLOWED_HOSTS`, phân tách bởi dấu phẩy).

## 3. Reverse Proxy HTTPS trên LAN (khuyến nghị)

Không mở HTTP thuần trực tiếp ra mạng dùng chung cho `/admin`. Khuyến nghị:
1. Chạy BookSort AI chỉ nghe loopback:
   ```powershell
   $env:BOOKSORT_ADMIN_PIN = "<pin-manh-toi-thieu-8-ky-tu>"
   $env:BOOKSORT_HTTPS = "1"
   $env:BOOKSORT_ALLOWED_HOSTS = "library.local"
   python -m booksort.web.cli --host 127.0.0.1 --port 8080
   ```
2. Đặt Caddy (xem [deploy/Caddyfile.example](../deploy/Caddyfile.example)) hoặc Nginx ở trước để kết thúc TLS và chuyển tiếp về `127.0.0.1:8080`.
3. Giới hạn tường lửa chỉ cho phép dải IP nội bộ thư viện truy cập cổng `443`.

## 4. Sao lưu & Đồng bộ

- SQLite chạy chế độ WAL; dùng nút **Backup** trên `/admin` hoặc `POST /api/db/backup` thay vì copy tay file `.db` đang mở.
- Trước khi chạy `firebase deploy`, chạy đồng bộ trong app/`firebase_sync.py` để tái tạo `firebase_hosting/catalog_snapshot.json` và `firebase_hosting_judge/judge_snapshot.json` (đã loại khỏi Git).
- Đặt `BOOKSORT_DISABLE_PREWARM=1` nếu không muốn gửi request làm ấm TLS tới Cloud AI khi khởi động.

## 5. Cài đặt tái lập

```powershell
pip install --require-hashes -r requirements.lock
pip install -e . --no-build-isolation --no-deps
```
