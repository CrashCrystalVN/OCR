# -*- coding: utf-8 -*-
"""Bảng màu "Midnight Navy & Mint" và hằng số hiển thị dùng chung.

Nền xanh navy đêm, chữ sáng tương phản cao, điểm nhấn mint/cyan với chữ mực tối
trên các nền sáng. Các tên hằng số được giữ nguyên để tương thích ngược.
"""

# ---------------- Nền & bề mặt (Midnight Navy) ----------------
C_BG        = "#0A1120"   # Nền ứng dụng — navy đêm sâu
C_SIDEBAR   = "#0B1626"   # Thanh điều hướng bên trái
C_CARD      = "#111D31"   # Thẻ nội dung
C_SURFACE   = "#17263F"   # Ô nhập / nút phụ / bề mặt điều khiển
C_HOVER     = "#213557"   # Trạng thái hover
C_BORDER    = "#25395C"   # Viền phân tách navy
C_TEXT      = "#EDF3FF"   # Chữ chính — sáng, tương phản cao
C_MUTED     = "#93A7C7"   # Chữ phụ dịu
C_INK       = "#06131E"   # Chữ mực tối đặt trên nền sáng (mint/cyan/amber)

# ---------------- Điểm nhấn (Mint / Cyan) ----------------
C_INDIGO    = "#2DD4BF"   # Mint — thao tác chính (nền sáng → chữ mực tối)
C_INDIGO_H  = "#14B8A6"
C_INDIGO_DK = "#0F766E"   # Mint đậm — nền chọn của segmented button
C_INDIGO_DK_H = "#115E59"
C_SKY       = "#38BDF8"   # Cyan — Ngăn 1 / camera
C_SKY_H     = "#0EA5E9"
C_SKY_DK    = "#0369A1"   # Cyan đậm — nền chọn của segmented button
C_SKY_DK_H  = "#075985"
C_AMBER     = "#FBBF24"   # Hổ phách — Ngăn 2 / cảnh báo
C_AMBER_H   = "#F59E0B"
C_EMERALD   = "#34D399"   # Mint xanh — Ngăn 3 / chạy băng tải
C_EMERALD_H = "#10B981"
C_ROSE      = "#FB7185"   # Hồng đào — trả lại / dừng khẩn
C_ROSE_H    = "#F43F5E"

PREVIEW_W = 640
PREVIEW_H = 360
PREVIEW_DISP_W = 560
PREVIEW_DISP_H = 315
STALE_FRAME_SEC = 1.2
PREVIEW_STALE_SEC = 2.0
MAX_HISTORY_ITEMS = 500
