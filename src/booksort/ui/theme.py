# -*- coding: utf-8 -*-
"""Bảng màu "Midnight Navy & Mint" và hằng số hiển thị dùng chung (đồng bộ với web_templates/_theme_tokens.css).

Nền xanh navy đêm, chữ sáng tương phản cao (AA/AAA), điểm nhấn mint/cyan với chữ mực tối
trên các nền sáng. Các tên hằng số cũ được giữ nguyên để tương thích ngược.
"""

# ---------------- Nền & bề mặt (Midnight Navy) ----------------
C_BG        = "#081220"   # Nền ứng dụng — navy đêm sâu (khớp --nm-bg dark)
C_SIDEBAR   = "#0B1626"   # Thanh điều hướng bên trái (khớp --nm-sidebar dark)
C_CARD      = "#101E33"   # Thẻ nội dung (khớp --nm-surface dark)
C_SURFACE   = "#162640"   # Ô nhập / nút phụ / bề mặt điều khiển (khớp --nm-surface-2 dark)
C_HOVER     = "#203556"   # Trạng thái hover (khớp --nm-surface-hover dark)
C_BORDER    = "#25395C"   # Viền phân tách navy (khớp --nm-border dark)
C_TEXT      = "#EDF3FF"   # Chữ chính — sáng, tương phản cao (16.9:1)
C_TEXT_2    = "#C8D7EE"   # Chữ phụ sáng (11.5:1)
C_MUTED     = "#93A7C7"   # Chữ phụ dịu (6.9:1 trên card)
C_INK       = "#06131E"   # Chữ mực tối đặt trên nền sáng (mint/cyan/amber/rose)

# ---------------- Điểm nhấn (Mint / Cyan) ----------------
C_INDIGO    = "#2DD4BF"   # Mint — thao tác chính (nền sáng → chữ mực tối C_INK, 10.1:1)
C_INDIGO_H  = "#5EEAD4"
C_INDIGO_DK = "#0F766E"   # Mint đậm — nền chọn của segmented button / nút phụ (chữ C_TEXT, 4.9:1)
C_INDIGO_DK_H = "#115E59"
C_SKY       = "#38BDF8"   # Cyan — Ngăn 1 / camera (chữ C_INK, 8.8:1)
C_SKY_H     = "#0EA5E9"
C_SKY_DK    = "#0369A1"   # Cyan đậm — nền chọn của segmented button
C_SKY_DK_H  = "#075985"
C_AMBER     = "#FBBF24"   # Hổ phách — Ngăn 2 / cảnh báo (chữ C_INK, 11.2:1)
C_AMBER_H   = "#F59E0B"
C_EMERALD   = "#34D399"   # Mint xanh — Ngăn 3 / chạy băng tải (chữ C_INK, 9.6:1)
C_EMERALD_H = "#10B981"
C_ROSE      = "#FB7185"   # Hồng đào — trả lại / dừng khẩn (chữ C_INK, 7.0:1)
C_ROSE_H    = "#F43F5E"

# ---------------- Nút phụ & bề mặt semantic dùng chung ----------------
C_BTN_SOFT     = "#1B2E4B"   # Nút hành động phụ (thay cho #1D3556 / #1E3050 cứng)
C_BTN_SOFT_H   = "#25406A"   # Hover nút phụ — giữ chữ C_TEXT/C_TEXT_2 luôn đạt AAA
C_TEAL_SOFT    = "#0F2A28"   # Nền nhấn dịu kiểu Mint (BGK / thẻ trạng thái OK)
C_TEAL_SOFT_H  = "#16413C"
C_TEAL_BORDER  = "#1E4A44"
C_TEAL_TEXT    = "#7FF0D3"   # Chữ mint dịu trên C_TEAL_SOFT (11.5:1)
C_TEAL_SEL     = "#12332F"   # Nền chọn hàng/tab/đồ thị kiểu Mint đậm
C_PANEL_DEEP   = "#0A1424"   # Nền khung nhật ký / thẻ tối sâu
C_VIEWPORT_BG  = "#070E1A"   # Nền khung hiển thị camera trực tiếp
C_DANGER_SOFT  = "#2E1520"   # Nền cảnh báo lỗi dịu trên thẻ tối
C_AMBER_SOFT   = "#2A2211"
C_SKY_SOFT     = "#0E2740"
C_EMERALD_SOFT = "#0D2E26"
C_PURPLE_SOFT  = "#201738"
C_PURPLE_TEXT  = "#C4B5FD"

# ---------------- Cỡ chữ chuẩn (dễ đọc từ xa cạnh băng tải) ----------------
FONT_FAMILY = "Segoe UI"
FONT_MONO   = "Consolas"

PREVIEW_W = 640
PREVIEW_H = 360
PREVIEW_DISP_W = 560
PREVIEW_DISP_H = 315
STALE_FRAME_SEC = 1.2
PREVIEW_STALE_SEC = 2.0
MAX_HISTORY_ITEMS = 500
