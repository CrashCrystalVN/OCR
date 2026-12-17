# BookSort AI · Đối chiếu quyết định Mode 1

Đây là bộ thử độc lập dùng mã nguồn ứng dụng v6, không ghi thư viện, không điều khiển COM, không mở camera và không gọi cloud. Mỗi khung hình được chạy qua luồng chọn ngăn Fast của ứng dụng. Sau khi ứng dụng đưa ra lệnh giả, bộ đọc số lớp mới chạy riêng để đối chiếu. Cột decision là lệnh gốc. Cột shadow_decision là lệnh giả định nếu thay lớp khi hai mô hình bất đồng. Không có thay đổi nào về lệnh gạt trên băng tải thật.

## Chạy trên laptop

Đặt thư mục mode1_replay trong scripts của dự án mới nhất. Mở PowerShell ở thư mục gốc dự án. Dùng Python có thư viện của BookSort AI và mô hình trong training_easyocr. Cần bản EasyOCR nền trong training_easyocr/base hoặc cache hiện có. Tệp labels.csv chỉ có nhãn và tên ảnh. Đổi D:\scans thành nơi chứa ảnh thật.

    $lab = 'scripts/mode1_replay'
    python "$lab/check_metrics.py"
    python "$lab/replay_shadow.py" D:\scans "$lab/labels.csv" original.csv --require-cuda
    python "$lab/audit.py" D:\scans details.csv original.csv

Để đo CPU trên máy không có CUDA, bỏ --require-cuda. Mặc định dùng CUDA nếu khả dụng. Không ghi đè kết quả có sẵn. Để chạy thêm 4 điều kiện:

    foreach ($name in 'jpeg','blur','light','dark') {
        python "$lab/replay_shadow.py" D:\scans "$lab/labels.csv" "$name.csv" --scenario $name --require-cuda
    }
    python "$lab/audit.py" D:\scans all.csv original.csv jpeg.csv blur.csv light.csv dark.csv

Thử riêng cách đọc cùng số lớp theo hai chiều bằng pairs.py. Tập tin badge.pth được huấn luyện trên 24.000 mẫu chữ số tổng hợp. Có thể huấn luyện lại bằng train.py --out new.pth trên Windows có phông chữ phù hợp. Không tự ghi đè trọng số đã phát hành.

## Cách đo và giới hạn

- Trạm nhận sách từ phía dưới, vùng quét 52%. Mỗi ảnh dùng phiên mới, không dùng bộ nhớ ảnh cũ, không dùng ví dụ đã học hay dữ liệu cá nhân. Chỉ chấm điểm ảnh có type bằng belt và expected_grade bằng 10, 11 hoặc 12. Ảnh lớp 10 đi 1R, lớp 11 đi 2R, lớp 12 đi PASS. Tên ảnh chỉ dùng để mở tệp và đối chiếu.
- Mô hình đọc số chỉ được so sánh khi phương pháp là CoverCNN và đã chọn một trong ba ngăn. Ngưỡng thử 0,80. Nếu không có số lớp rõ ràng hoặc nhiều số lớp xung đột thì giữ nguyên quyết định.
- estimated_ms cộng thời gian tới lệnh giả và thời gian đọc số lớp. Không tính nạp mô hình, giải mã ảnh, kiểm tra nền, camera, COM hay cơ khí. Chạy ngưỡng thời gian OCR 0,45 giây không bảo đảm thời gian xử lý tối đa. CPU trên máy đo là i5-13600K. Các kết quả trên máy này không đại diện cho GTX 1650 Max-Q.
- weak_background chỉ báo vùng xanh liên thông lớn nhất chiếm dưới 10% khung hình. Cờ này có thể báo nhầm khi sách che nền. Ảnh điện thoại ở đây được chụp ngoài trạm. Không dùng chỉ báo để nhận diện điện thoại trên băng tải, dừng máy hay đảo chiều.
- 5 lần chạy trên cùng ảnh gốc có tương quan. Đánh giá tiếp với phiên mới, đầu sách mới và nhãn độc lập trước khi quyết định có dùng bộ đọc phụ trên thiết bị thật. Mỗi dòng CSV mới cần file,type,expected_grade. Các nhãn không rõ để trống.

