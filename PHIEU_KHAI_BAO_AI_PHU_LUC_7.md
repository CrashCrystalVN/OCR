# KHUNG PHIẾU KHAI BÁO SỬ DỤNG CÔNG NGHỆ SỐ VÀ TRÍ TUỆ NHÂN TẠO (PHỤ LỤC 7)

> **Hướng dẫn:** Chép nội dung dưới đây vào đúng biểu mẫu Phụ lục 7 do Sở GD&ĐT ban hành, điền đầy đủ họ tên tác giả, lớp, trường và chữ ký xác nhận của học sinh cùng giáo viên hướng dẫn trước khi nộp hồ sơ (Hồ sơ 1).

## 1. Thông tin chung của dự án
- **Tên dự án:** Hệ Thống Phân Loại Sách AI
- **Lĩnh vực dự thi:** Kỹ thuật điện, điện tử và viễn thông
- **Nhóm tác giả:** `[CẦN BỔ SUNG – Họ và tên 2 học sinh, lớp 10/3 và 11/5]`
- **Cơ sở giáo dục:** `[CẦN BỔ SUNG – Tên trường]`
- **Người hướng dẫn nghiên cứu:** `[CẦN BỔ SUNG – Họ tên, chức vụ giáo viên hướng dẫn]`
- **Thời gian áp dụng khai báo:** Từ ngày 30/09/2026 đến ngày kết thúc nghiên cứu `[CẦN BỔ SUNG ngày cụ thể]`

---

## 2. Khai báo công nghệ số và trí tuệ nhân tạo là thành phần kỹ thuật của sản phẩm

| TT | Tên công cụ / thư viện / API | Vai trò trong sản phẩm | Mức độ sử dụng & dữ liệu xử lý |
|---:|---|---|---|
| 1 | **EasyOCR** (chạy cục bộ) | Nhận diện văn bản tiếng Việt và tiếng Anh trên ảnh bìa sách | Xử lý trực tiếp trên máy tính cục bộ (không gửi ảnh ra ngoài). |
| 2 | **Google Gemini Vision API** (`gemini-flash-lite-latest`) | Tầng nhận diện & phân loại dự phòng trong chế độ Hybrid / Cloud khi ảnh bìa mờ, nghiêng hoặc EasyOCR đọc không đạt | Chỉ gửi khung hình bìa sách (không chứa mặt người) qua API khi kích hoạt chế độ Hybrid/Cloud; tự động ngắt chuyển sang Offline nếu lỗi mạng 2 lần liên tiếp. |
| 3 | **OpenCV** | Tiền xử lý ảnh, cắt vùng quan tâm (ROI), xoay đa góc, đo độ mờ/độ sáng | Xử lý cục bộ trên máy tính. |
| 4 | **Google Books API** & **Cơ sở dữ liệu xuất bản Việt Nam (PPDVN)** | Tra cứu bổ sung thông tin xuất bản phẩm (nhà xuất bản, ISBN, giá bìa khi sách không in giá) phục vụ chế độ phân loại tùy biến (Mode 3) | Chỉ gửi từ khóa tên sách dạng văn bản để tra cứu siêu dữ liệu công khai và lưu đệm cục bộ (`book_metadata_cache.json`). |
| 5 | **Camo Studio** | Truyền luồng hình ảnh 1080p 30 fps từ điện thoại sang máy tính qua mạng cục bộ | Truyền hình ảnh bìa sách trên mô hình băng tải. |
| 6 | **Thư viện giao diện & biểu đồ** (`CustomTkinter`, `Chart.js`, `Matplotlib`) | Xây dựng ứng dụng điều khiển, bảng điều khiển quản trị thư viện và vẽ sơ đồ/biểu đồ | Hiển thị số liệu thực từ hệ thống và dữ liệu đo đạc của nhóm. |

---

## 3. Khai báo công cụ AI hỗ trợ quá trình thực hiện nghiên cứu

| TT | Hạng mục có sử dụng AI hỗ trợ | Phạm vi hỗ trợ cụ thể | Phần học sinh trực tiếp thực hiện & kiểm chứng |
|---:|---|---|---|
| 1 | Hỗ trợ lập trình & gỡ lỗi phần mềm / firmware | Đề xuất cấu trúc mã nguồn Python, firmware ESP32-S3, viết ca kiểm thử tự động (`tests/`), rà soát lỗi logic OCR và tối ưu giao diện Dashboard | Học sinh xác định yêu cầu bài toán, chọn kiến trúc hệ thống, chạy kiểm thử trên máy, kiểm tra thực tế, hiểu rõ nguyên lý hoạt động từng module và nạp/vận hành trên phần cứng thật. |
| 2 | Hỗ trợ phân tích dữ liệu & cấu trúc tài liệu | Tổng hợp thống kê từ tệp dữ liệu thực (`real_books_100_datasheet.csv`), rà soát tuân thủ thể thức hồ sơ KHKT, lập dàn ý báo cáo và khung nhật ký | Học sinh cung cấp toàn bộ thông số phần cứng, kích thước đo đạc, bảng chi phí thực tế, định hướng phát triển; trực tiếp đo đạc vận tốc, thực nghiệm băng tải thật và hoàn thiện hồ sơ cuối cùng. |
| 3 | Hỗ trợ vẽ sơ đồ kỹ thuật | Viết mã Python (`Matplotlib`) sinh sơ đồ khối và sơ đồ nối dây từ thông số chân GPIO và kích thước do nhóm cung cấp | Học sinh đối chiếu từng chân GPIO, điện trở 10 kΩ/20 kΩ, kích thước băng tải thật và chịu trách nhiệm tính chính xác của hình vẽ. |

---

## 4. Cam kết liêm chính khoa học
Nhóm tác giả cam kết:
1. Không sử dụng AI để bịa đặt, chỉnh sửa gian lận dữ liệu đo đạc, kết quả thực nghiệm hay tài liệu tham khảo.
2. Mọi thông số kỹ thuật, kết quả thực nghiệm chưa thực hiện đều được đánh dấu rõ ràng và chỉ đưa vào báo cáo chính thức sau khi nhóm tự đo đạc, kiểm chứng thực tế.
3. Các thành viên nhóm nắm vững nguyên lý phần cứng, thuật toán phần mềm và sẵn sàng trực tiếp giải thích, vận hành mô hình trước Ban Giám khảo.

**Xác nhận của nhóm tác giả** *(ký, ghi rõ họ tên)*: `[CẦN BỔ SUNG]`  
**Xác nhận của người hướng dẫn nghiên cứu** *(ký, ghi rõ họ tên)*: `[CẦN BỔ SUNG]`
