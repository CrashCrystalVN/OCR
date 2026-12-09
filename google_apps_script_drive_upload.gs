/**
 * BookSort AI — Google Apps Script Web App nhận ảnh quét & nhãn metadata lưu Google Drive
 * Dùng làm kho Training Data thật cho hệ thống phân loại sách (không lo hết hạn OAuth token).
 *
 * Cách cài đặt 1 lần (2 phút):
 *   1. Tạo 1 thư mục trên Google Drive (VD: "BookSortAI_Training_Data"), mở thư mục đó và copy
 *      chuỗi ID trên thanh địa chỉ sau ".../folders/<ROOT_FOLDER_ID>".
 *   2. Truy cập https://script.google.com -> Dự án mới -> Dán toàn bộ code này vào Code.gs.
 *   3. Thay ROOT_FOLDER_ID bằng ID thư mục Drive của bạn (có thể đặt SHARED_TOKEN nếu muốn).
 *   4. Bấm Triển khai (Deploy) -> Triển khai mới -> Ứng dụng web (Web app):
 *        - Thực thi với tư cách (Execute as): Tôi (Me)
 *        - Ai có quyền truy cập (Who has access): Bất kỳ ai (Anyone)
 *   5. Copy đường dẫn Web App (.../exec) dán vào mục "Drive Webhook" trong BookSort AI -> Lưu -> Test!
 */

const ROOT_FOLDER_ID = "DAN_ID_THU_MUC_DRIVE_VAO_DAY";
const SHARED_TOKEN = "DAT_MA_BI_MAT_TAI_DAY"; // Bắt buộc đổi chuỗi bí mật này khớp với "drive_webhook_token" trong BookSort AI

function _jsonOut(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj))
    .setMimeType(ContentService.MimeType.JSON);
}

function _getOrCreatePath(rootFolder, subfolderPath) {
  let cur = rootFolder;
  const parts = String(subfolderPath || "").split(/[\\/]+/).filter(Boolean);
  for (let i = 0; i < parts.length; i++) {
    const name = parts[i].trim().slice(0, 80);
    if (!name || name === "." || name === "..") continue;
    const it = cur.getFoldersByName(name);
    cur = it.hasNext() ? it.next() : cur.createFolder(name);
  }
  return cur;
}

function doPost(e) {
  try {
    if (!e || !e.postData || !e.postData.contents) {
      return _jsonOut({ ok: false, error: "Empty request body" });
    }
    const data = JSON.parse(e.postData.contents);

    if (!SHARED_TOKEN || SHARED_TOKEN === "DAT_MA_BI_MAT_TAI_DAY") {
      return _jsonOut({ ok: false, error: "Vui long dat SHARED_TOKEN trong Code.gs de bao ve webhook Drive" });
    }
    if (String(data.token || "") !== SHARED_TOKEN) {
      return _jsonOut({ ok: false, error: "Invalid token" });
    }

    if (!ROOT_FOLDER_ID || ROOT_FOLDER_ID === "DAN_ID_THU_MUC_DRIVE_VAO_DAY") {
      return _jsonOut({ ok: false, error: "Chua cau hinh ROOT_FOLDER_ID trong Apps Script" });
    }

    const rootFolder = DriveApp.getFolderById(ROOT_FOLDER_ID);

    if (data.action === "ping") {
      return _jsonOut({
        ok: true,
        folder_id: rootFolder.getId(),
        folder_name: rootFolder.getName()
      });
    }

    if (!data.image_b64 || !data.filename) {
      return _jsonOut({ ok: false, error: "Thieu image_b64 hoac filename" });
    }

    const targetDir = _getOrCreatePath(rootFolder, data.subfolder || "");
    const safeName = String(data.filename).replace(/[\\/:*?"<>|]+/g, "_");
    const mimeType = String(data.mime_type || "image/jpeg");
    const bytes = Utilities.base64Decode(data.image_b64);
    const blob = Utilities.newBlob(bytes, mimeType, safeName);
    const imgFile = targetDir.createFile(blob);

    let metaFileId = "";
    if (data.metadata && typeof data.metadata === "object") {
      const stem = safeName.replace(/\.[^.]+$/, "");
      const metaBlob = Utilities.newBlob(
        JSON.stringify(data.metadata, null, 2),
        "application/json",
        stem + ".json"
      );
      metaFileId = targetDir.createFile(metaBlob).getId();
    }

    return _jsonOut({
      ok: true,
      file_id: imgFile.getId(),
      url: imgFile.getUrl(),
      meta_file_id: metaFileId,
      size_bytes: imgFile.getSize()
    });
  } catch (err) {
    return _jsonOut({ ok: false, error: String(err && err.message ? err.message : err) });
  }
}

function doGet(e) {
  return _jsonOut({ ok: true, service: "BookSortAI Drive Uploader Webhook" });
}
