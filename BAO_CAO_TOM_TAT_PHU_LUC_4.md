# BÁO CÁO TÓM TẮT KẾT QUẢ THỰC HIỆN DỰ ÁN (PHỤ LỤC 4)

> **Lưu ý nộp hồ sơ (theo Kế hoạch KHKT):** KHÔNG ghi tên trường, đơn vị dự thi, tên học sinh, không chèn logo/đường dẫn/mã QR. Phần nội dung tóm tắt dưới đây **không quá 300 chữ** (không tính tên dự án và lĩnh vực dự thi).

**Tên dự án:** Hệ Thống Phân Loại Sách AI  
**Lĩnh vực dự thi:** Kỹ thuật điện, điện tử và viễn thông  

---

Đầu năm học, tình trạng thiếu sách giáo khoa cục bộ khiến thư viện phải nhanh chóng phân loại sách theo từng lớp, môn học để cấp phát, đồng thời công tác kiểm kê hằng năm tốn nhiều thời gian. Đề tài xây dựng mô hình mô phỏng hệ thống băng tải tự động phân loại, kiểm kê và số hóa sách cỡ sách giáo khoa phổ thông (rộng 20 cm, dài 98,5 cm; chi phí linh kiện 2.817.000 đồng).

Phần cứng sử dụng ESP32-S3 điều khiển động cơ băng tải GB37 qua mạch BTS7960, hai servo TD-8120MG gạt hai ngăn, ba cảm biến hồng ngoại E18-D80NK hạ áp qua cầu phân áp 10 kΩ/20 kΩ và điện thoại truyền ảnh Full HD về máy tính. Firmware V2.1 tích hợp hai hàng đợi FIFO độc lập có bảo vệ quá hạn theo trạng thái chạy băng tải, lọc nhiễu cảm biến, phát hiện kẹt và lưu cấu hình NVS Flash.

Phần mềm lấy chế độ tùy biến theo người dùng (Mode 3) làm trọng tâm (phân loại theo thể loại, nhà xuất bản, nội dung, giá bìa), tra cứu bổ sung qua Google Books và dữ liệu xuất bản Việt Nam (PPDVN), kết hợp kiến trúc AI hai tầng (EasyOCR cục bộ, Gemini Vision dự phòng khi ảnh khó, tự chuyển offline khi mất mạng) và giao diện quản trị xuất tệp CSV.

Thử nghiệm trên 100 ảnh chụp sách thật công khai (không có nhãn chuẩn) đọc được chữ có nghĩa ở 82/100 ảnh, độ trễ trung vị 215 ms trên GPU; kiểm thử phần mềm đạt 27/27 ca. `[CẦN BỔ SUNG sau khi đo thật: vận tốc băng và độ chính xác phân loại sách Việt Nam.]`
