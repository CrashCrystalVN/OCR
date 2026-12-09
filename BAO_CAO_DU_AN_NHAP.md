# BÁO CÁO KẾT QUẢ THỰC HIỆN DỰ ÁN
## HỆ THỐNG PHÂN LOẠI SÁCH AI

---

## CHƯƠNG 1. TỔNG QUAN VÀ ĐẶT VẤN ĐỀ

### 1.1. Lý do chọn đề tài
Vào đầu mỗi năm học, tình trạng thiếu sách giáo khoa cục bộ đặt ra yêu cầu cấp thiết đối với công tác quản lý thư viện trường học: cán bộ thư viện phải nhanh chóng phân loại lượng lớn sách giáo khoa theo từng khối lớp, môn học và thể loại nhằm kịp thời cấp phát, điều phối cho học sinh. Song song đó, hoạt động kiểm kê định kỳ kho sách hằng năm hiện vẫn chủ yếu thực hiện thủ công, tiêu tốn nhiều thời gian và nhân lực.

Các giải pháp tự động hóa thư viện thương mại hiện nay phần lớn dựa trên mã vạch hoặc thẻ RFID, đòi hỏi chi phí đầu tư thiết bị cao và công đoạn dán nhãn thủ công lên từng bản sách. Trong bối cảnh thị giác máy tính (Computer Vision) và trí tuệ nhân tạo (AI) phát triển mạnh mẽ, việc xây dựng một hệ thống nhận diện trực tiếp thông tin in trên bìa sách kết hợp cơ cấu băng tải phân loại tự động và số hóa danh mục theo thời gian thực là hướng tiếp cận giàu tính ứng dụng và phù hợp với điều kiện triển khai tại trường học.

### 1.2. Mục tiêu nghiên cứu
Đề tài tập trung thiết kế, chế tạo và kiểm thử **mô hình mô phỏng (prototype) Hệ thống Phân loại Sách AI** với các mục tiêu kỹ thuật cốt lõi:
1. **Nhận diện thông tin bìa sách đa góc độ:** Kết hợp mô hình nhận diện ký tự quang học cục bộ (EasyOCR) với mô hình thị giác đám mây (Google Gemini Vision) theo kiến trúc lai (Hybrid 2 tầng) để cân bằng giữa tốc độ xử lý thời gian thực và khả năng nhận diện trong điều kiện ảnh khó.
2. **Phân loại linh hoạt lấy Mode 3 làm trọng tâm:** Tự động điều phối sách vào 3 ngăn (`1R`, `2R`, `PASS`) theo 4 chế độ vận hành; trong đó **Mode 3 (phân loại tùy biến theo luật người dùng)** đóng vai trò trọng tâm, cho phép cấu hình tiêu chí phân loại theo thể loại, nhà xuất bản, nội dung hoặc giá bìa, đồng thời tự động tra cứu bổ sung dữ liệu xuất bản phẩm từ Google Books API và cơ sở dữ liệu Cục Xuất bản, In và Phát hành (PPDVN) khi bìa sách thiếu thông tin giá.
3. **Điều khiển nhúng thời gian thực ổn định:** Xây dựng firmware ESP32-S3 tích hợp hai hàng đợi FIFO độc lập cho phép nhiều cuốn sách di chuyển nối tiếp trên băng tải, chống nhiễu cảm biến, tự bảo vệ quá hạn hàng đợi và phát hiện kẹt vật lý.
4. **Hỗ trợ kiểm kê và số hóa thư viện:** Tích hợp chế độ kiểm kê theo 12 nhóm môn học × 3 khối lớp (Mode 4) và bảng điều khiển web trực tiếp (Live Dashboard) cho phép theo dõi trạng thái vận hành và xuất dữ liệu danh mục, kiểm kê sang định dạng CSV.

### 1.3. Đối tượng và phạm vi nghiên cứu
- **Đối tượng nghiên cứu:** Quy trình thu nhận hình ảnh bìa sách, xử lý nhận diện văn bản – phân loại bằng AI, truyền thông nối tiếp UART và điều khiển cơ cấu chấp hành băng tải 2 servo.
- **Phạm vi mô hình:** Đề tài được triển khai ở quy mô **mô hình mô phỏng (prototype)** đặt trên bàn thử nghiệm (băng tải dài 98,5 cm, rộng 20 cm), thiết kế phù hợp với kích thước tối đa tương đương **một cuốn sách giáo khoa phổ thông tiêu chuẩn**.
- **Thời gian thực hiện:** Từ ngày 30/09/2026 đến cuối tháng 11/2026.

---

## CHƯƠNG 2. PHÂN TÍCH YÊU CẦU VÀ THIẾT KẾ HỆ THỐNG

### 2.1. Kiến trúc tổng thể hệ thống
Hệ thống được tổ chức theo kiến trúc 3 lớp rõ ràng gồm: **Lớp cảm biến & thu nhận**, **Lớp xử lý AI & điều khiển nhúng**, và **Lớp chấp hành & số hóa dữ liệu**. Khi sách đi qua cảm biến quang `S0` tại trạm quét, vi điều khiển ESP32-S3 gửi tín hiệu kích hoạt (`S`) qua giao tiếp UART (115200 bps) lên máy tính. Phần mềm điều khiển thu nhận khung hình từ camera, thực thi thuật toán định vị – nhận diện – phân loại và phản hồi lệnh điều hướng (`1R`, `2R` hoặc `PASS`) về ESP32-S3 để nạp vào hàng đợi FIFO điều khiển servo gạt đúng thời điểm sách chạm cảm biến ngăn tương ứng.

```mermaid
flowchart LR
  A[Cảm biến IR S0] --> B[ESP32-S3]
```

### 2.2. Thiết kế cơ khí và phân tích động học băng tải
Hệ thống cơ khí sử dụng khung băng tải mini DC truyền động qua hai lô kéo đường kính $D = 30\text{ mm}$ (chu vi lô $\pi D \approx 9{,}42\text{ cm}$), dẫn động bằng động cơ giảm tốc GB37 (200 rpm, kiểu 555). Các thông số hình học đo thực tế trên mô hình được tổng hợp tại Bảng 2.1.

**Bảng 2.1. Thông số kích thước hình học mô hình băng tải**

| Đại lượng cơ khí | Giá trị thiết kế | Ghi chú |
|---|---:|---|
| Tổng chiều dài băng tải | 98,5 cm | $20 + 20 + 30{,}5 + 28\text{ cm}$ |
| Bề rộng mặt băng tải | 20,0 cm | Phù hợp sách giáo khoa phổ thông |
| Khoảng cách đầu băng → Trạm quét `S0` | 20,0 cm | Vùng ổn định sách trước khi chụp |
| Khoảng cách `S0` → Tâm trục Servo 1 (`S1`) | 20,0 cm | Ngăn phân loại 1 (`1R`) |
| Khoảng cách `S0` → Tâm trục Servo 2 (`S2`) | 50,5 cm | Ngăn phân loại 2 (`2R`); `S1 → S2 = 30,5 cm` |
| Khoảng cách `S2` → Cuối băng tải | 28,0 cm | Lối đi thẳng vào Ngăn 3 (`PASS`) |
| Chiều dài cánh tay gạt servo | 26,0 cm | 28,0 cm tính đến tâm trục quay |
| Vị trí cảm biến hồng ngoại `S0`, `S1`, `S2` | Cao ≈ 15 cm | Lắp phía trên băng; `IR1/IR2` cách đầu mút tay gạt 5 cm |

**Phân tích ràng buộc thời gian thực:** Để lệnh phân loại được nạp kịp vào hàng đợi FIFO trước khi sách chạm cảm biến ngăn gạt, tổng thời gian trễ hệ thống phải thỏa mãn bất đẳng thức động học:
$$t_{\text{trễ chụp}} + t_{\text{OCR/AI}} + t_{\text{UART}} < \frac{d}{v}$$
trong đó $d$ là quãng đường từ `S0` tới cảm biến ngăn ($d_1 = 20\text{ cm}$, $d_2 = 50{,}5\text{ cm}$) và $v$ là vận tốc tịnh tiến thực tế của mặt băng. Với chu vi lô kéo $9{,}42\text{ cm}$ và động cơ 200 rpm không tải, vận tốc lý thuyết tối đa là $v_{\max} \approx 31{,}4\text{ cm/s}$ (cho phép chỉ ~0,64 s tới `S1`). Do đó, firmware điều chế xung PWM ở mức thấp (mặc định 68/255 ≈ 27%, ước lượng $v \approx 8{,}4\text{ cm/s}$, thời gian di chuyển tới `S1` khoảng ~2,4 s và tới `S2` khoảng ~6,0 s), đảm bảo đủ biên độ thời gian cho cả tầng EasyOCR cục bộ (trung vị 215 ms, P95 704 ms) lẫn tầng Gemini Vision cứu ca khó (~1,5–2,5 s). Vận tốc thực tế có tải sẽ được hiệu chuẩn trực tiếp bằng thực nghiệm bấm giờ tại Mục 3.4.

### 2.3. Thiết kế phần cứng điện – điện tử
Các thành phần điện tử chính và sơ đồ phân bổ chân GPIO (khớp mã nguồn `esp32_firmware.ino`) được trình bày tại Bảng 2.2 và Hình 2.

**Bảng 2.2. Cấu hình phần cứng và phân bổ chân GPIO ESP32-S3 N16R8**

| Khối chức năng | Linh kiện thực tế | Kết nối / Thông số kỹ thuật |
|---|---|---|
| Vi điều khiển trung tâm | ESP32-S3 N16R8 | Giao tiếp PC qua USB Serial (115200 bps) |
| Thu nhận hình ảnh | Redmi Note 13 Pro 5G | Truyền luồng 1080p Full HD 30 fps qua Camo Studio (Wi-Fi) |
| Cảm biến phát hiện vật | 3 × E18-D80NK (PNP) | `S0`: GPIO 18, `S1`: GPIO 17, `S2`: GPIO 16 |
| Mạch phối hợp mức logic | Cầu phân áp 10 kΩ / 20 kΩ | Hạ mức ngõ ra PNP 5 V xuống $V_{\text{GPIO}} = 5 \times \frac{20}{10+20} \approx 3{,}33\text{ V}$ |
| Cơ cấu gạt phân loại | 2 × TianKongRC TD-8120MG | Servo 1 (`1R`): GPIO 11; Servo 2 (`2R`): GPIO 9 (PWM 50 Hz, 14-bit LEDC) |
| Điều khiển động cơ băng tải | Driver cầu H BTS7960 | LPWM: GPIO 3, RPWM: GPIO 8; cấp lực trực tiếp 12 V cho GB37 |
| Báo hiệu trạng thái | Còi báo Buzzer | GPIO 14 (tần số 2500 Hz) |
| Khối nguồn | Adapter 12 V 10 A + XL4015 | 12 V cấp BTS7960; XL4015 hạ áp 5 V cấp ESP32, 2 servo và 3 cảm biến (chung GND) |

**Đánh giá kỹ thuật nguồn và phối hợp tín hiệu:**
- **Phối hợp mức logic cảm biến:** Mạch cầu phân áp 10 kΩ/20 kΩ đưa tín hiệu 5 V của cảm biến PNP về 3,33 V phù hợp chuẩn GPIO 3,3 V của ESP32-S3. Khi cân chỉnh thực tế cần đo kiểm mức điện áp nền ở trạng thái không có vật do chân GPIO đang cấu hình `INPUT_PULLUP`.
- **Phân tích dòng tải nguồn 5 V:** Theo thông số kỹ thuật, servo TD-8120MG hoạt động trong dải 4,8–7,2 V với dòng kẹt ~2,1–2,7 A/servo, trong khi mạch hạ áp XL4015 (IC định mức 5 A) khuyến nghị tải liên tục ≤ 3–3,5 A khi có tản nhiệt. Trong quá trình tối ưu phần cứng, việc tách riêng nhánh nguồn 5–6 V cho hai servo và bổ sung tụ lọc nguồn lớn gần servo là giải pháp quan trọng nhằm loại trừ nguy cơ sụt áp gây khởi động lại vi điều khiển khi hai servo tác động đồng thời.

### 2.4. Thiết kế Firmware nhúng ESP32-S3 (Phiên bản V2.1)
Firmware điều khiển (`esp32_firmware/esp32_firmware.ino`) vận hành hoàn toàn theo cơ chế **không chặn (non-blocking)** với 5 cơ chế kỹ thuật chính:
1. **Hai hàng đợi FIFO độc lập (`queue1R`, `queue2R`):** Mỗi ngăn quản lý tối đa 8 phần tử, cho phép nhiều cuốn sách chạy nối tiếp trên băng tải mà lệnh phân loại của cuốn sau không ghi đè cuốn trước.
2. **Bảo vệ quá hạn theo trạng thái băng tải (Pause-aware FIFO Timeout):** Mỗi phần tử trong hàng đợi tích lũy thời gian chờ riêng (`10 s` cho `1R`, `16 s` cho `2R`, cấu hình qua lệnh `FIFO_TO1:`/`FIFO_TO2:`) **chỉ khi băng tải đang chạy**. Khi tạm dừng băng tải, hàng đợi được bảo toàn; nếu một cuốn sách bị nhấc ra giữa chừng khi băng đang chạy, hệ thống tự xả đúng phần tử quá hạn và phát cảnh báo `WARN:FIFO_TIMEOUT_*`, tránh làm lệch thứ tự các cuốn phía sau.
3. **Lọc nhiễu cảm biến & phát hiện kẹt:** Áp dụng bộ lọc chống dội 20 ms kết hợp bắt sườn lên (rising edge) chống nhiễu điện từ (EMI) từ động cơ BTS7960; chống quét lặp tại `S0` (1200 ms). Nếu cảm biến bị che liên tục quá 4 giây khi băng tải đang chạy, hệ thống phát còi và gửi `WARN:SENSOR_STUCK_*`.
4. **Lưu cấu hình vĩnh viễn trên Flash NVS:** Góc đóng/mở 2 servo, cực tính cảm biến, tốc độ băng tải, thời gian giữ tay gạt và ngưỡng timeout FIFO được lưu qua thư viện `Preferences.h`, giữ ổn định góc chuẩn sau khi mất điện.
5. **Dừng khẩn cấp phần mềm (`ESTOP`):** Cắt xung PWM động cơ tức thời, xả sạch hàng đợi FIFO và đưa hai servo về góc nghỉ an toàn.

### 2.5. Thiết kế phần mềm nhận diện AI và chuyển đổi số thư viện
Phần mềm máy tính được tổ chức theo kiến trúc mô-đun (`ui_modern.py`, `app_gui_ocr.py`, `gemini_vision.py`, `book_lookup.py`, `debug_logger.py`, `dashboard_server.py`), trong đó nổi bật 4 giải pháp cốt lõi:

1. **Kiến trúc AI Hybrid 2 tầng & Circuit Breaker chống mất mạng:**
   - *Tầng 1 (Offline-first):* Khung hình được định vị vùng sách (`find_book_roi`, ngưỡng diện tích tối thiểu 30% khung hình nhằm tránh bắt nhầm hình minh họa nhỏ trên bìa) và nhận diện đa góc (`0° → 180° → 270° → 90°`) bằng EasyOCR. Nếu vùng cắt ROI bị rỗng hoặc độ tin cậy `< 45%`, hệ thống tự động quét lại toàn khung hình (`full_frame fallback`). Chuỗi nhiễu rời rạc dưới 3 chữ cái không khớp luật (như `'4'`, `'5'`, `'@'`) bị loại bỏ với mã `ERR_OCR_NOISE` để tránh tự tin ảo.
   - *Tầng 2 (Cloud Rescue):* Trong chế độ `Hybrid`, chỉ các ca mà Tầng 1 trả về rỗng, bị lọc nhiễu hoặc độ tin cậy thấp mới được tự động chuyển toàn khung sang Google Gemini Vision (`gemini-flash-lite-latest`). Nếu kết nối mạng gặp sự cố 2 lần liên tiếp, cơ chế **Circuit Breaker** tự chuyển hệ thống sang chế độ chạy thuần cục bộ trong 60 giây (`ERR_NET_OFFLINE_FALLBACK`) để băng tải không bị gián đoạn.
2. **Trọng tâm Mode 3 – Phân loại tùy biến & Tra cứu dữ liệu chính thống:**
   - Người dùng tự định nghĩa tên ngăn và luật phân loại theo thể loại, nhà xuất bản, từ khóa nội dung hoặc khoảng giá tiền.
   - Khi bìa sách không in giá hoặc thiếu thông tin nhà xuất bản, mô-đun `book_lookup.py` tự động tra cứu từ **Google Books API** (nguồn chính) kết hợp đối chiếu **Cơ sở dữ liệu Cục Xuất bản, In và Phát hành Việt Nam (PPDVN)** và lưu đệm cục bộ (`book_metadata_cache.json`) nhằm rút ngắn thời gian phản hồi cho các lần quét sau.
3. **Bộ nhớ tự học cục bộ & Kiểm kê Mode 4:**
   - Hệ thống lưu các mẫu sách đã xác nhận vào `learned_books.json` và huấn luyện bộ phân loại máy học nhẹ (`MLClassifier`) để tăng tốc độ nhận diện lặp lại; đồng thời tự động thống kê số lượng theo 12 nhóm môn × 3 khối lớp (`inventory.json`).
4. **Cổng Dashboard Thư viện số (`dashboard_server.py`):**
   - Cung cấp giao diện web trực tiếp (làm mới mỗi 3 giây) hiển thị 6 chỉ số vận hành (tổng sách số hóa, độ trễ & năng suất ước tính, độ tin cậy OCR, tồn kho kiểm kê, số lượng chuẩn hóa PPDVN/Google Books, tỷ lệ tiết kiệm Cloud), giám sát cảnh báo an toàn phần cứng/mạng và hỗ trợ xuất tệp CSV danh mục – kiểm kê chỉ bằng một thao tác.

---

## CHƯƠNG 3. TRIỂN KHAI, KIỂM THỬ VÀ ĐÁNH GIÁ KẾT QUẢ

### 3.1. Điểm mới và đóng góp kỹ thuật của đề tài
1. **Kiến trúc Hybrid 2 tầng tối ưu tốc độ và chi phí:** Xử lý đa số cuốn sách bằng EasyOCR cục bộ (~215 ms trung vị trên GPU) và chỉ gọi Gemini Vision cho các ca khó, kết hợp cơ chế tự chuyển Offline khi mất mạng.
2. **Cải tiến thuật toán OCR từ dữ liệu ảnh chụp thực tế:** Nâng ngưỡng diện tích ROI lên ≥ 30% kèm cơ chế fallback toàn khung và bộ lọc nhiễu ký tự đơn `ERR_OCR_NOISE`.
3. **Chế độ phân loại tùy biến Mode 3 tích hợp PPDVN & Google Books:** Giải quyết bài toán phân loại đa tiêu chí (thể loại, nhà xuất bản, giá tiền) ngay cả khi bìa sách không in giá.
4. **Cơ chế điều khiển nhúng tự bảo vệ:** Hàng đợi FIFO độc lập tích hợp timeout theo trạng thái chạy băng tải và phát hiện kẹt cảm biến, kết hợp Dashboard số hóa thư viện.
5. **Đối chiếu với các giải pháp liên quan:** `[CẦN BỔ SUNG – phần tổng hợp so sánh bổ sung ở Mục 4 theo kế hoạch của nhóm]`

### 3.2. Kiểm thử tự động phần mềm
Toàn bộ các mô-đun phần mềm cốt lõi được kiểm thử tự động bằng bộ `unittest` (`tests/`), đạt **29/29 ca kiểm thử thành công (100%)**, bao gồm:
- `test_gemini_vision.py` (21 ca): cấu hình, xử lý lỗi/timeout API, cô lập tiến trình, luồng giao diện.
- `test_book_lookup.py` (3 ca): giải mã dữ liệu PPDVN, hợp nhất Google Books + PPDVN có bộ nhớ đệm, đánh giá luật Mode 3 theo giá/nhà xuất bản/thể loại.
- `test_real_world_fixes.py` (4 ca): chặn ROI nhỏ `< 30%` + fallback toàn khung, lọc nhiễu 1 ký tự `ERR_OCR_NOISE`, nhánh Hybrid, Circuit Breaker Auto-Offline và xử lý cảnh báo ESP32 V2.1.
- `test_conveyor_eval.py` (2 ca): xác minh công thức ma trận nhầm lẫn 3×3, F1-score và ràng buộc thời gian thực.

### 3.3. Thực nghiệm đánh giá năng lực nhận diện trên 100 ảnh chụp thực tế đa góc độ
Để đánh giá khả năng làm việc của pipeline thị giác trong điều kiện ngoài phòng thí nghiệm (nền bàn gỗ phức tạp, sách cầm tay, góc nghiêng, ánh sáng thật), nhóm tiến hành thực nghiệm trên tập **100 ảnh chụp camera thật công khai** (95 ảnh bìa sách nhiều góc và 5 ảnh gáy sách, lưu tại `real_books_100_datasheet.csv`). Phép thử này tập trung đo **năng lực trích xuất chữ có nghĩa và độ trễ xử lý** trong điều kiện không có nhãn phân loại chuẩn cho từng ảnh.

**Bảng 3.1. Kết quả thực nghiệm cải tiến thuật toán OCR trên 100 ảnh chụp thực tế (GPU)**

| Chỉ số đánh giá | Trước cải tiến (ROI ≥ 6%, không lọc nhiễu) | Sau cải tiến (ROI ≥ 30%, fallback toàn khung, lọc `ERR_OCR_NOISE`) | Ý nghĩa kỹ thuật |
|---|---:|---:|---|
| Chất lượng nhóm `ROI_FOUND` (độ rõ ≥ 60%) | 50,0% (5/10) | **80,0% (4/5)** | Loại sạch các ca bắt nhầm ô tranh nhỏ 12%–23% |
| Đọc được chữ có nghĩa (≥ 3 chữ cái) | 80/100 *(84 gồm 4 ca rác)* | **82/100** | Cứu các ca bị cắt hụt tiêu đề (vd ảnh #29, #68) |
| Ca nhiễu 1 ký tự tự tin ảo (`'4'`, `'5'`, `'@'`) | 4 ca báo `OK` ảo (80–91%) | **0 ca báo ảo** (4 ca gắn `ERR_OCR_NOISE`) | Chuyển chính xác sang tầng Hybrid→Gemini cứu |
| Tỷ lệ rỗng hoàn toàn (`ERR_OCR_EMPTY`) | 16/100 | **14/100** | Giảm lỗi rỗng do cắt hụt ROI |
| Độ trễ xử lý TB / Trung vị (P50) / P95 | 274 / 204 / 642 ms | **302 / 215 / 704 ms** | Đáp ứng băng tải tốc độ trung bình |

**Đối chiếu tầng cứu hộ Gemini Vision:** Thử nghiệm `gemini-flash-lite-latest` trên 12 ảnh khó nhất mà EasyOCR trả kết quả rỗng cho thấy mô hình trích xuất được tên sách trên toàn bộ 7/7 cuốn có tiêu đề bị nghiêng/font khó và nhận diện đúng ngữ cảnh trên 5/5 cuốn bìa tranh không chữ (độ trễ trung bình 1.814 ms). Kết quả này khẳng định tính hiệu quả của kiến trúc Hybrid 2 tầng: tầng cục bộ giải quyết phần lớn mẫu với tốc độ cao (~215 ms), trong khi tầng đám mây đảm nhận cứu hộ nhóm ảnh khó.

### 3.4. Kế hoạch và khung thực nghiệm tích hợp trên mô hình băng tải thực tế
*(Phần số liệu đo trực tiếp trên mô hình băng tải với sách giáo khoa Việt Nam được xử lý tự động bằng công cụ `evaluate_conveyor_experiment.py` và điền sau khi hoàn tất đợt chạy mẫu.)*
- **Thực nghiệm 1 – Đo vận tốc băng tải & kiểm chứng ràng buộc thời gian thực:** `[CẦN BỔ SUNG – kết quả 5 lần bấm giờ trên đoạn 100 cm, vận tốc trung bình v (cm/s) và so sánh t_sys với d/v]`
- **Thực nghiệm 2 – Đánh giá phân loại sách giáo khoa Việt Nam trên băng tải thật:** `[CẦN BỔ SUNG – Ma trận nhầm lẫn 3×3 (1R/2R/PASS), Accuracy, Precision, Recall, F1-score, năng suất (cuốn/phút) và tỷ lệ lỗi AI so với lỗi cơ khí]`
- **Thực nghiệm 3 – Kiểm chứng nạp Firmware V2.1 và đo dòng tải thực tế:** `[CẦN BỔ SUNG – kết quả nạp thực tế lên ESP32-S3, đo điện áp chân GPIO cầu phân áp 10 kΩ/20 kΩ và đo dòng servo]`

### 3.5. Đánh giá chi phí chế tạo mô hình (BOM)
Tổng chi phí linh kiện trực tiếp để chế tạo mô hình mô phỏng là **2.817.000 đồng** (Bảng 3.2), không tính điện thoại và máy tính xách tay tận dụng từ thiết bị sẵn có; chi phí thấp hơn nhiều so với các hệ thống phân loại thư viện thương mại chuyên dụng.

**Bảng 3.2. Bảng dự toán chi phí linh kiện chế tạo mô hình**

| TT | Tên linh kiện | Số lượng | Đơn giá (VNĐ) | Thành tiền (VNĐ) |
|---:|---|---:|---:|---:|
| 1 | Vi điều khiển ESP32-S3 N16R8 | 1 | 165.000 | 165.000 |
| 2 | Mô-đun điều khiển động cơ cầu H BTS7960 | 1 | 103.000 | 103.000 |
| 3 | Mạch hạ áp Buck DC 5 A XL4015 | 1 | 32.000 | 32.000 |
| 4 | Cảm biến hồng ngoại E18-D80NK (PNP) | 3 | 34.000 | 102.000 |
| 5 | Động cơ Servo TianKongRC TD-8120MG (20 kg, full kim loại) | 2 | 365.000 | 730.000 |
| 6 | Khung băng tải mini DC 12 V / 24 V (kèm động cơ GB37) | 1 | 1.250.000 | 1.250.000 |
| 7 | Ốc vít, dây nối, điện trở, còi báo và phụ kiện cơ khí | 1 bộ | 300.000 | 300.000 |
| 8 | Nguồn Adapter 12 V 10 A | 1 | 135.000 | 135.000 |
| | **Tổng chi phí linh kiện** | | | **2.817.000** |

---

## CHƯƠNG 4. KẾT LUẬN, HẠN CHẾ VÀ HƯỚNG PHÁT TRIỂN

### 4.1. Kết luận
Đề tài đã hoàn thiện thiết kế và xây dựng mô hình mô phỏng **Hệ thống Phân loại Sách AI** kết hợp giữa điều khiển nhúng ESP32-S3 (FIFO, bảo vệ quá hạn và kẹt cảm biến) với phần mềm thị giác máy tính kiến trúc Hybrid 2 tầng (EasyOCR + Gemini Vision), lấy chế độ phân loại tùy biến Mode 3 (tích hợp Google Books & PPDVN) làm trọng tâm và hỗ trợ bảng điều khiển số hóa thư viện. `[CẦN BỔ SUNG – câu chốt độ chính xác và năng suất thực đo sau khi hoàn tất Mục 3.4]`

### 4.2. Hạn chế kỹ thuật hiện tại
- Mô hình hiện dừng ở quy mô mô phỏng 3 ngăn cho sách cỡ sách giáo khoa phổ thông (bề rộng băng 20 cm); chưa có nút dừng khẩn cấp vật lý (E-Stop cứng) và cần hoàn thiện sơ đồ mạch nguyên lý chi tiết mức linh kiện.
- Chế độ Hybrid phụ thuộc kết nối mạng cho tầng cứu hộ đám mây (tuy đã có cơ chế tự chuyển Offline 60 giây khi mất mạng); luồng hình ảnh qua Wi-Fi có thể phát sinh biến thiên độ trễ so với kết nối USB có dây.

### 4.3. Hướng phát triển
Từ nền tảng mô hình phân loại và kiểm kê hiện có, hệ thống định hướng mở rộng thành **nền tảng chuyển đổi số thư viện toàn diện**, gồm:
1. **Quản lý mượn – trả sách tự động:** Định danh từng bản sách, liên kết hồ sơ bạn đọc và theo dõi hạn trả trực tiếp trên hệ thống quản trị.
2. **Thống kê và kiểm kê thời gian thực:** Đồng bộ dữ liệu tồn kho theo từng môn học, đầu sách và phản ánh sát thực trạng kho sách.
3. **Kiểm tra tình trạng vật lý của sách trước và sau khi cho mượn:** Ứng dụng camera chụp bìa trước kết hợp thuật toán so sánh ảnh/phát hiện bất thường để nhận diện các vết cấn, tróc, rách bìa, hỗ trợ công tác bảo quản tài liệu và đối chiếu khi trả sách.

### 4.4. Khai báo sử dụng công nghệ số và trí tuệ nhân tạo
Hệ thống sử dụng **EasyOCR**, **OpenCV**, **Google Gemini Vision API**, **Google Books API** và dữ liệu **PPDVN** như các thành phần kỹ thuật cốt lõi của sản phẩm. Trong quá trình phát triển, nhóm có sử dụng công cụ AI hỗ trợ lập trình, viết ca kiểm thử tự động và chuẩn hóa cấu trúc tài liệu kỹ thuật; toàn bộ thông số phần cứng, số liệu đo đạc, quá trình kiểm chứng và trách nhiệm khoa học thuộc về nhóm tác giả (chi tiết khai báo đầy đủ tại Phụ lục 7).

---

## TÀI LIỆU THAM KHẢO
1. Espressif Systems, *ESP32-S3 Series Datasheet* và *ESP32-S3 Technical Reference Manual*.
2. Infineon Technologies, *BTN7960 / BTS7960 High Current PN Half Bridge Datasheet*.
3. XLSEMI, *XL4015 5A 180KHz 36V Buck DC to DC Converter Datasheet*.
4. TianKongRC, *TD-8120MG 20kg Digital Metal Gear Servo Specifications*.
5. *E18-D80NK Adjustable Infrared Sensor Switch Technical Specifications*.
6. Jaided AI, *EasyOCR Technical Documentation (PyTorch-based Optical Character Recognition)*.
7. OpenCV Team, *OpenCV (Open Source Computer Vision Library) Documentation*.
8. Google AI for Developers, *Gemini API Documentation – Multimodal Vision Models*.
9. Google Developers, *Google Books APIs v1 Reference*.
10. Cục Xuất bản, In và Phát hành (Bộ Thông tin và Truyền thông), *Cơ sở dữ liệu thông tin xuất bản phẩm (PPDVN)*.

---

## PHỤ LỤC KỸ THUẬT
- **Phụ lục A – Bảng mã lỗi chẩn đoán hệ thống (`debug_logger.py`):** `ERR_ROI_EMPTY`, `ERR_OCR_EMPTY`, `ERR_OCR_NOISE`, `ERR_OCR_LOW_CONF`, `ERR_CAM_NO_FRAME`, `ERR_HW_FIFO_TIMEOUT`, `ERR_HW_SENSOR_JAM`, `ERR_NET_OFFLINE_FALLBACK`.
- **Phụ lục B – Tập lệnh giao tiếp UART giữa PC và ESP32-S3:** `1R`, `2R`, `PASS`, `CONV_ON`, `CONV_OFF`, `CONV_REV`, `SPEED:<0-255>`, `SET_LIMITS:<s1c,s1o,s2c,s2o>`, `FIFO_TO1:<ms>`, `FIFO_TO2:<ms>`, `ESTOP`, `STATUS`, `RESET`.
- **Phụ lục C – Các tệp dữ liệu gốc lưu trữ minh chứng:** `scan_log.csv`, `inventory.json`, `learned_books.json`, `book_metadata_cache.json`, `real_books_100_datasheet.csv`, `debug_errors.log`.
