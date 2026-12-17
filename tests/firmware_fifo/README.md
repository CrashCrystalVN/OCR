# Kiểm thử hàng đợi ESP32-S3

Chạy từ thư mục dự án với Python, unicorn 2.1.4 và trình biên dịch RISC-V của Espressif.

    python tests/firmware_fifo/run_fifo.py --compiler "D:/duong_dan/riscv32-esp-elf-g++.exe"

Mỗi ca biên dịch lại mã .ino trong thư mục tạm, thay GPIO, đồng hồ và cổng nối tiếp bằng bộ mô phỏng. Giá trị 0 nghĩa là đạt. Có thể chọn thư mục mã nguồn khác qua --firmware. Trình mô phỏng dùng RISC-V 32 bit để kiểm tra logic và số học thời gian, khác kiến trúc Xtensa của ESP32-S3. Bản cho thiết bị phải biên dịch riêng.

    arduino-cli compile --fqbn esp32:esp32:esp32s3:CDCOnBoot=cdc esp32_firmware

Các ca kiểm tra lệnh 1R, 2R và PASS khi sách chưa qua CB17, ở giữa hai cảm biến và đã qua CB15, lệnh lặp, hai cuốn liên tiếp, lệnh tay, CANCEL, RESET, cảm biến nhiễu và thời hạn chờ AI. Giả định quyết định tự động về theo thứ tự. Sự kiện CANCEL không mang mã cuốn. Nếu phản hồi sai thứ tự, thiếu xung cảm biến hoặc đến sau khi hết hạn chờ AI 12 giây, không thể xác định chắc chắn cuốn tương ứng chỉ bằng bộ đếm. Cần đối chiếu trên băng tải thật.
