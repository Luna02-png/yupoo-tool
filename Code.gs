/*******************************************************
 * YUPOO → EXCEL WORKFLOW (SMART + FAST + STABLE 2026)
 * - Chỉ xử lý dòng CHƯA CÓ ẢNH ở cột E
 * - Tiếp tục từ dòng cuối đã xử lý
 * - RUNNER_URL & TOKEN chỉ update 1 lần, lưu mãi mãi
 *
 * V2 FINAL:
 * ✅ GIỮ NGUYÊN logic/menu cũ tối đa
 * ✅ Giữ LINK 2: cột G → chèn ảnh vào cột H, ghi trạng thái vào cột I
 * ✅ Dùng được với RUNNER_URL dạng local hoặc ngrok
 * ✅ RUN PYTHON gọi /run
 * ✅ Retry ALL Failed Rows quét trực tiếp trên SHEET
 * ✅ Thêm menu: Update ảnh dòng đang chọn
 * ✅ Retry được vá để chờ Drive sync + rebuild index nhiều pass
 *
 * PATCH STORE/DIRECT:
 * ✅ Store/direct đã được Python upload bằng MD5 URL → Apps Script tìm file MD5 trong Drive trước
 * ✅ Retry nhận thêm lỗi "Không insert được URL"
 *******************************************************/

// Columns
const COL_NAME   = 1; // A
const COL_LINK   = 2; // B (Link 1)
const COL_IMAGE  = 5; // E (Image 1)
const COL_LOG    = 6; // F (Status 1)

const COL_LINK2  = 7; // G (Link 2)
const COL_IMAGE2 = 8; // H (Image 2)
const COL_LOG2   = 9; // I (Status 2)

// TEMP folder chứa ảnh python upload lên
const TEMP_FOLDER_ID = "1T0zMEoni8-IS-zBnR2ADq0suONuRTsoQ";

// Size
const TARGET_COL_WIDTH_PX = 140;
const TARGET_ROW_HEIGHT_PX = 140;
const IMAGE_PADDING_PX = 6;

// Ảnh quá nhỏ thường là placeholder / ảnh lỗi
// Chỉ dùng làm ngưỡng an toàn cực thấp. Ảnh hợp lệ còn được kiểm tra MIME + kích thước thật.
// Không dùng 3000 bytes nữa vì ảnh WebP/JPEG nén mạnh có thể nhỏ hơn nhưng vẫn hợp lệ.
const MIN_VALID_IMAGE_BYTES = 600;
const MIN_VALID_IMAGE_WIDTH = 120;
const MIN_VALID_IMAGE_HEIGHT = 120;

// Script Properties keys
const BATCH_LAST_SIZE_PROP = "YPU_BATCH_LAST_SIZE";
const FAILED_ROWS_PROP     = "YPU_FAILED_ROWS";
const LAST_PROCESSED_PROP  = "YPU_LAST_PROCESSED_ROW";
const RUNNER_URL_PROP      = "YPU_RUNNER_URL";
const RUNNER_TOKEN_PROP    = "YPU_RUNNER_TOKEN";

// Default values
const RUNNER_URL_DEFAULT   = "http://127.0.0.1:8787/run";
const RUNNER_TOKEN_DEFAULT = "DOPE_TOKEN_123";

// Runtime cache for speed (per Apps Script execution)
// Giúp tránh gọi sheet.getImages() lặp lại từng dòng.
let __IMAGE_CACHE = null;
let __IMAGE_CACHE_SHEET_ID = null;

// Retry config
const ENABLE_AUTO_RETRY_MISSING = true;
const RETRY_WAIT_MS = 12000;

/* ================= MENU ================= */
function onOpen() {
  SpreadsheetApp.getUi()
    .createMenu("🧩 YUPOO → EXCEL (FAST 2026)")
    .addItem("♻️ Reset ALL Progress", "resetAllProgress")
    .addSeparator()
    .addItem("🟩 RUN PYTHON", "runPythonNow")
    .addItem("⚙️ Đổi RUNNER_URL (nếu cần)", "updateRunnerUrl")
    .addItem("🔐 Đổi RUNNER_TOKEN (nếu cần)", "updateRunnerToken")
    .addSeparator()
    .addItem("🚀 Smart Batch 100", "batch100")
    .addItem("🚀 Smart Batch 200", "batch200")
    .addItem("🚀 Smart Batch 300", "batch300")
    .addSeparator()
    .addItem("🔁 Auto Retry (đến khi đủ ảnh)", "autoRetryStart")
    .addItem("📊 Trạng thái Auto Retry", "autoRetryShowStatus")
    .addItem("⏹ Dừng Auto Retry", "autoRetryStop")
    .addItem("🔄 Retry ALL Failed Rows (1 lần, kiểu cũ)", "retryAllFailed")
    .addItem("🎯 Update ảnh dòng đang chọn", "updateSelectedRowsNow")
    .addItem("🔍 Show Failed Count", "showFailedCount")
    .addSeparator()
    .addItem("🧹 Clear images col E", "clearImages")
    .addItem("🧽 Clear logs col F", "clearLogs")
    .addItem("🧼 Clear Link2 outputs (H & I)", "clearLink2Outputs")
    .addSeparator()
    .addItem("📤 Export Excel (.xlsx)", "showExportExcelLink")
    .addItem("🗑️ Trash ALL TEMP files", "trashAllTempFiles")
    .addToUi();

  checkRunnerConfigFirstTime_();
}

/* ================= CHECK CONFIG LẦN ĐẦU ================= */
function checkRunnerConfigFirstTime_() {
  const props = PropertiesService.getScriptProperties();
  const url = props.getProperty(RUNNER_URL_PROP);
  const token = props.getProperty(RUNNER_TOKEN_PROP);

  if (!url || !token) {
    const ui = SpreadsheetApp.getUi();
    ui.alert(
      "⚠️ CẤU HÌNH RUNNER CHƯA HOÀN TẤT\n\n" +
      "Vui lòng vào Menu →\n" +
      "⚙️ Đổi RUNNER_URL\n" +
      "🔐 Đổi RUNNER_TOKEN\n\n" +
      "Chỉ cần làm 1 lần duy nhất!"
    );
  }
}

/* ================= RESET ================= */
function resetAllProgress() {
  const ui = SpreadsheetApp.getUi();
  if (ui.alert("Reset TOÀN BỘ progress? (bắt đầu lại từ đầu)", ui.ButtonSet.OK_CANCEL) !== ui.Button.OK) return;

  const keepProps = [RUNNER_URL_PROP, RUNNER_TOKEN_PROP];
  const allProps = PropertiesService.getScriptProperties().getProperties();
  for (let key in allProps) {
    if (!keepProps.includes(key)) {
      PropertiesService.getScriptProperties().deleteProperty(key);
    }
  }

  ui.alert("♻️ Reset progress hoàn tất.\nURL & Token vẫn được giữ nguyên!");
}

/* ================= RUNNER CONFIG ================= */
function getRunnerUrl_() {
  let url = PropertiesService.getScriptProperties().getProperty(RUNNER_URL_PROP);
  if (!url) {
    PropertiesService.getScriptProperties().setProperty(RUNNER_URL_PROP, RUNNER_URL_DEFAULT);
    url = RUNNER_URL_DEFAULT;
  }
  return url;
}

function getRunnerToken_() {
  let token = PropertiesService.getScriptProperties().getProperty(RUNNER_TOKEN_PROP);
  if (!token) {
    PropertiesService.getScriptProperties().setProperty(RUNNER_TOKEN_PROP, RUNNER_TOKEN_DEFAULT);
    token = RUNNER_TOKEN_DEFAULT;
  }
  return token;
}

function normalizeRunnerBaseUrl_(url) {
  return (url || "").trim().replace(/\/+$/, "").replace(/\/run$/i, "");
}

function buildRunnerUrl_(path) {
  const raw = getRunnerUrl_();
  if (/\/run$/i.test(raw)) {
    return normalizeRunnerBaseUrl_(raw) + path;
  }
  return normalizeRunnerBaseUrl_(raw) + path;
}

function callRunnerPath_(path, payloadObj) {
  const url = buildRunnerUrl_(path);
  const token = getRunnerToken_();

  const res = UrlFetchApp.fetch(url, {
    method: "post",
    contentType: "application/json",
    payload: JSON.stringify(Object.assign({ token }, payloadObj || {})),
    muteHttpExceptions: true
  });

  const code = res.getResponseCode();
  const text = res.getContentText();

  if (code >= 300) {
    throw new Error("HTTP " + code + " - " + text);
  }

  try {
    return JSON.parse(text);
  } catch (e) {
    return { raw: text };
  }
}

function updateRunnerUrl() {
  const ui = SpreadsheetApp.getUi();
  const cur = getRunnerUrl_();

  const res = ui.prompt(
    "Cập nhật RUNNER_URL",
    "Hiện tại:\n" + cur + "\n\nDán URL mới (có thể là /run hoặc base ngrok):",
    ui.ButtonSet.OK_CANCEL
  );

  if (res.getSelectedButton() !== ui.Button.OK) return;
  const v = (res.getResponseText() || "").trim();

  if (!v) return ui.alert("URL không được để trống.");

  PropertiesService.getScriptProperties().setProperty(RUNNER_URL_PROP, v);
  ui.alert("✅ Đã lưu RUNNER_URL mới:\n" + v + "\n(Lần sau mở vẫn giữ nguyên!)");
}

function updateRunnerToken() {
  const ui = SpreadsheetApp.getUi();
  const curToken = getRunnerToken_();
  const cur = curToken.substring(0, 4) + "..." + curToken.slice(-4);

  const res = ui.prompt(
    "Cập nhật RUNNER_TOKEN",
    "Token hiện tại (ẩn bớt): " + cur + "\n\nDán token mới:",
    ui.ButtonSet.OK_CANCEL
  );

  if (res.getSelectedButton() !== ui.Button.OK) return;
  const v = (res.getResponseText() || "").trim();

  if (!v) return ui.alert("Token không được để trống.");

  PropertiesService.getScriptProperties().setProperty(RUNNER_TOKEN_PROP, v);
  ui.alert("✅ Token mới đã được lưu!\n(Lần sau mở vẫn giữ nguyên)");
}

/* ================= HELPER ================= */
function logToCol_(sheet, row, col, msg) {
  sheet.getRange(row, col).setValue(msg || "");
}

function log_(sheet, row, msg) {
  logToCol_(sheet, row, COL_LOG, msg);
}

function md5Text_(text) {
  const raw = Utilities.computeDigest(
    Utilities.DigestAlgorithm.MD5,
    text,
    Utilities.Charset.UTF_8
  );

  return raw.map(b => {
    const v = (b < 0 ? b + 256 : b).toString(16);
    return v.length === 1 ? "0" + v : v;
  }).join("");
}

function isFailedStatus_(s) {
  s = String(s || "").toLowerCase();
  return (
    s.includes("thiếu ảnh") ||
    s.includes("không insert được url") ||
    s.includes("ảnh lỗi") ||
    s.includes("placeholder") ||
    s.includes("lỗi insert") ||
    s.includes("insert fail")
  );
}

function getLastProcessed_() {
  return Number(PropertiesService.getScriptProperties().getProperty(LAST_PROCESSED_PROP)) || 1;
}

function updateLastProcessed_(row) {
  const current = getLastProcessed_();
  if (row > current) {
    PropertiesService.getScriptProperties().setProperty(LAST_PROCESSED_PROP, String(row));
  }
}

/* ================= FAILED ROWS ================= */
function getFailedRows_() {
  const json = PropertiesService.getScriptProperties().getProperty(FAILED_ROWS_PROP);
  return json ? JSON.parse(json) : [];
}

function addFailedRow_(row) {
  const failed = getFailedRows_();
  if (!failed.includes(row)) {
    failed.push(row);
    PropertiesService.getScriptProperties().setProperty(FAILED_ROWS_PROP, JSON.stringify(failed));
  }
}

function removeFailedRow_(row) {
  let failed = getFailedRows_();
  failed = failed.filter(r => r !== row);
  PropertiesService.getScriptProperties().setProperty(FAILED_ROWS_PROP, JSON.stringify(failed));
}

function showFailedCount() {
  const sheet = SpreadsheetApp.getActiveSheet();
  const lastRow = sheet.getLastRow();
  if (lastRow < 2) {
    SpreadsheetApp.getUi().alert("Không có dữ liệu.");
    return;
  }

  const values = sheet.getRange(2, 1, lastRow - 1, 9).getDisplayValues();
  let rows = [];

  for (let i = 0; i < values.length; i++) {
    const rowNum = i + 2;
    const statusF = ((values[i][5] || "") + "").toLowerCase();
    const statusI = ((values[i][8] || "") + "").toLowerCase();

    if (isFailedStatus_(statusF) || isFailedStatus_(statusI)) {
      rows.push(rowNum);
    }
  }

  const count = rows.length;
  if (!count) {
    SpreadsheetApp.getUi().alert("✅ Không có dòng lỗi.");
    return;
  }

  const preview = rows.slice(0, 20).join(", ");
  const more = count > 20 ? ` ... và ${count - 20} dòng nữa` : "";

  SpreadsheetApp.getUi().alert(`❌ Failed rows trên sheet: ${count}\n${preview}${more}`);
}

/* ================= IMAGE CACHE SPEED HELPERS ================= */
function imageCacheKey_(row, col) {
  return row + ":" + col;
}

function buildImageCache_(sheet) {
  const cache = {};
  const images = sheet.getImages();

  for (let img of images) {
    try {
      const anchor = img.getAnchorCell();
      const key = imageCacheKey_(anchor.getRow(), anchor.getColumn());
      if (!cache[key]) cache[key] = [];
      cache[key].push(img);
    } catch (e) {}
  }

  return cache;
}

function setImageCache_(sheet) {
  __IMAGE_CACHE = buildImageCache_(sheet);
  try {
    __IMAGE_CACHE_SHEET_ID = sheet.getSheetId();
  } catch (e) {
    __IMAGE_CACHE_SHEET_ID = null;
  }
  return __IMAGE_CACHE;
}

function clearImageCache_() {
  __IMAGE_CACHE = null;
  __IMAGE_CACHE_SHEET_ID = null;
}

function getCachedImagesAt_(sheet, row, col) {
  try {
    if (!__IMAGE_CACHE) return null;
    if (__IMAGE_CACHE_SHEET_ID !== null && sheet.getSheetId && sheet.getSheetId() !== __IMAGE_CACHE_SHEET_ID) return null;
    return __IMAGE_CACHE[imageCacheKey_(row, col)] || [];
  } catch (e) {
    return null;
  }
}

function setCachedImagesAt_(sheet, row, col, images) {
  try {
    if (!__IMAGE_CACHE) return;
    if (__IMAGE_CACHE_SHEET_ID !== null && sheet.getSheetId && sheet.getSheetId() !== __IMAGE_CACHE_SHEET_ID) return;
    const key = imageCacheKey_(row, col);
    if (images && images.length) {
      __IMAGE_CACHE[key] = images;
    } else {
      delete __IMAGE_CACHE[key];
    }
  } catch (e) {}
}

/* ================= CHECK IMAGE ================= */
function hasImageInRow_(sheet, row, imageCol) {
  const col = imageCol || COL_IMAGE;

  const cachedImages = getCachedImagesAt_(sheet, row, col);
  if (cachedImages !== null) {
    return cachedImages.length > 0;
  }

  const images = sheet.getImages();
  for (let img of images) {
    try {
      const anchor = img.getAnchorCell();
      if (anchor.getColumn() === col && anchor.getRow() === row) return true;
    } catch (e) {}
  }
  return false;
}

/* ================= TEMP FOLDER INDEX ================= */
function buildTempFolderIndex_() {
  const folder = DriveApp.getFolderById(TEMP_FOLDER_ID);
  const files = folder.getFiles();
  const index = {};

  while (files.hasNext()) {
    const f = files.next();
    const originalName = f.getName() || "";
    const name = originalName.toLowerCase();
    if (!/\.(jpg|jpeg|png|webp)$/i.test(name)) continue;

    const key = name
      .replace(/\.(jpg|jpeg|png|webp)$/i, "")
      .replace(/\s*\(\d+\)\s*$/, "")
      .trim();

    if (!key) continue;

    const item = {
      id: f.getId(),
      name: originalName,
      size: Number(f.getSize() || 0),
      mime: String(f.getMimeType() || ""),
      updated: f.getLastUpdated() ? f.getLastUpdated().getTime() : 0
    };

    // Nếu Drive có file trùng tên hoặc dạng "(1)", ưu tiên file cập nhật mới nhất.
    if (!index[key] || item.updated >= index[key].updated) {
      index[key] = item;
    }
  }

  return index;
}

function getIndexedFileId_(tempIndex, key) {
  const item = tempIndex[String(key || "").toLowerCase()];
  if (!item) return null;
  return typeof item === "string" ? item : item.id;
}

function _byte_(bytes, i) {
  const v = bytes[i];
  return v < 0 ? v + 256 : v;
}

function readImageDimensions_(bytes, mime) {
  try {
    if (!bytes || bytes.length < 10) return null;
    mime = String(mime || "").toLowerCase();

    // PNG
    if (_byte_(bytes, 0) === 0x89 && _byte_(bytes, 1) === 0x50 &&
        _byte_(bytes, 2) === 0x4E && _byte_(bytes, 3) === 0x47 && bytes.length >= 24) {
      const w = (_byte_(bytes,16) << 24) | (_byte_(bytes,17) << 16) | (_byte_(bytes,18) << 8) | _byte_(bytes,19);
      const h = (_byte_(bytes,20) << 24) | (_byte_(bytes,21) << 16) | (_byte_(bytes,22) << 8) | _byte_(bytes,23);
      return { width: w >>> 0, height: h >>> 0, format: "png" };
    }

    // GIF
    if (bytes.length >= 10) {
      const sig = String.fromCharCode(_byte_(bytes,0),_byte_(bytes,1),_byte_(bytes,2));
      if (sig === "GIF") {
        const w = _byte_(bytes,6) | (_byte_(bytes,7) << 8);
        const h = _byte_(bytes,8) | (_byte_(bytes,9) << 8);
        return { width: w, height: h, format: "gif" };
      }
    }

    // JPEG: tìm SOF marker
    if (_byte_(bytes,0) === 0xFF && _byte_(bytes,1) === 0xD8) {
      let i = 2;
      while (i + 9 < bytes.length) {
        if (_byte_(bytes,i) !== 0xFF) { i++; continue; }
        const marker = _byte_(bytes,i + 1);
        if (marker === 0xD8 || marker === 0xD9) { i += 2; continue; }
        if (i + 3 >= bytes.length) break;
        const len = (_byte_(bytes,i + 2) << 8) + _byte_(bytes,i + 3);
        if (len < 2) break;
        if ([0xC0,0xC1,0xC2,0xC3,0xC5,0xC6,0xC7,0xC9,0xCA,0xCB,0xCD,0xCE,0xCF].includes(marker)) {
          const h = (_byte_(bytes,i + 5) << 8) + _byte_(bytes,i + 6);
          const w = (_byte_(bytes,i + 7) << 8) + _byte_(bytes,i + 8);
          return { width: w, height: h, format: "jpeg" };
        }
        i += 2 + len;
      }
    }

    // WebP: VP8X / VP8 / VP8L
    if (bytes.length >= 30 &&
        String.fromCharCode(_byte_(bytes,0),_byte_(bytes,1),_byte_(bytes,2),_byte_(bytes,3)) === "RIFF" &&
        String.fromCharCode(_byte_(bytes,8),_byte_(bytes,9),_byte_(bytes,10),_byte_(bytes,11)) === "WEBP") {
      const type = String.fromCharCode(_byte_(bytes,12),_byte_(bytes,13),_byte_(bytes,14),_byte_(bytes,15));
      if (type === "VP8X" && bytes.length >= 30) {
        const w = 1 + _byte_(bytes,24) + (_byte_(bytes,25) << 8) + (_byte_(bytes,26) << 16);
        const h = 1 + _byte_(bytes,27) + (_byte_(bytes,28) << 8) + (_byte_(bytes,29) << 16);
        return { width: w, height: h, format: "webp" };
      }
    }
  } catch (e) {}
  return null;
}

function inspectDriveImageFile_(file) {
  try {
    const blob = file.getBlob();
    const bytes = blob.getBytes();
    const size = bytes.length;
    const mime = String(blob.getContentType() || file.getMimeType() || "").toLowerCase();
    const name = String(file.getName() || "");

    if (size < MIN_VALID_IMAGE_BYTES) {
      return { ok: false, reason: `file_too_small:${size}B`, blob, size, mime, name };
    }

    const extOk = /\.(jpg|jpeg|png|webp|gif)$/i.test(name);
    const mimeOk = mime.indexOf("image/") === 0 || extOk;
    if (!mimeOk) {
      return { ok: false, reason: `invalid_mime:${mime || "blank"}`, blob, size, mime, name };
    }

    const dims = readImageDimensions_(bytes, mime);
    if (dims && (dims.width < MIN_VALID_IMAGE_WIDTH || dims.height < MIN_VALID_IMAGE_HEIGHT)) {
      return {
        ok: false,
        reason: `dimensions_too_small:${dims.width}x${dims.height}`,
        blob, size, mime, name, width: dims.width, height: dims.height
      };
    }

    return {
      ok: true,
      reason: "ok",
      blob, size, mime, name,
      width: dims ? dims.width : null,
      height: dims ? dims.height : null,
      format: dims ? dims.format : null
    };
  } catch (e) {
    return { ok: false, reason: "inspect_error:" + e.message };
  }
}

function formatImageInspectError_(info) {
  if (!info) return "unknown";
  const parts = [info.reason || "invalid_image"];
  if (info.size != null) parts.push(info.size + "B");
  if (info.mime) parts.push(info.mime);
  if (info.width && info.height) parts.push(info.width + "x" + info.height);
  return parts.join(" | ");
}

/* ================= IMAGE INSERT ================= */
function removeImageAtRow_(sheet, row, imageCol) {
  const col = imageCol || COL_IMAGE;

  const cachedImages = getCachedImagesAt_(sheet, row, col);
  if (cachedImages !== null) {
    cachedImages.forEach(img => {
      try { img.remove(); } catch (e) {}
    });
    setCachedImagesAt_(sheet, row, col, []);
    return;
  }

  sheet.getImages().forEach(img => {
    try {
      const a = img.getAnchorCell();
      if (a.getColumn() === col && a.getRow() === row) img.remove();
    } catch (e) {}
  });
}

function insertImageByBlob_(sheet, row, blob, imageCol) {
  const col = imageCol || COL_IMAGE;
  removeImageAtRow_(sheet, row, col);
  const img = sheet.insertImage(blob, col, row);
  img
    .setWidth(TARGET_COL_WIDTH_PX - IMAGE_PADDING_PX * 2)
    .setHeight(TARGET_ROW_HEIGHT_PX - IMAGE_PADDING_PX * 2);
  setCachedImagesAt_(sheet, row, col, [img]);
}

function proxyToPng_(url) {
  const cleanUrl = url.replace(/^https?:\/\//, "");

  return "https://images.weserv.nl/?url=" +
    encodeURIComponent(cleanUrl) +
    "&output=png&w=800&h=800&fit=inside";
}

function insertImageByUrl_(sheet, row, url, imageCol) {
  const col = imageCol || COL_IMAGE;
  removeImageAtRow_(sheet, row, col);
  const img = sheet.insertImage(url, col, row);
  img
    .setWidth(TARGET_COL_WIDTH_PX - IMAGE_PADDING_PX * 2)
    .setHeight(TARGET_ROW_HEIGHT_PX - IMAGE_PADDING_PX * 2);
  setCachedImagesAt_(sheet, row, col, [img]);
}

/* ================= URL PARSER ================= */
function extractUrlFromCell_(cell) {
  try {
    const rt = cell.getRichTextValue();
    if (rt && rt.getLinkUrl()) return rt.getLinkUrl();
  } catch (e) {}

  const formula = (cell.getFormula() || "").trim();
  if (formula.toUpperCase().startsWith("=HYPERLINK(")) {
    const match = formula.match(/=HYPERLINK\("([^"]+)"/i);
    if (match) return match[1];
  }

  const text = (cell.getDisplayValue() || "").trim();
  const match = text.match(/https?:\/\/[^\s"]+/i);
  return match ? match[0] : null;
}

function isYupoo_(url) {
  return /yupoo\.com/i.test(url);
}

function parseKeyFromYupoo_(url) {
  const clean = url.split("?")[0];

  const albumMatch = clean.match(/\/albums\/(\d+)/i);
  if (albumMatch) return albumMatch[1];

  const fileName = clean.split("/").pop() || "";
  if (!fileName) return null;

  return fileName.replace(/\.(jpg|jpeg|png|webp)$/i, "");
}

/* ================= RUN PYTHON ================= */
function runPythonNow() {
  try {
    const res = callRunnerPath_("/run", { command: "yupoo_download_missing" });
    SpreadsheetApp.getUi().alert(
      "✅ Đã gửi lệnh chạy Python thành công!\n\n" +
      (res && res.total != null
        ? `OK: ${res.ok || 0} | Fail: ${res.fail || 0} | Total: ${res.total}`
        : "Chờ 10-30s rồi chạy batch tiếp.")
    );
  } catch (e) {
    SpreadsheetApp.getUi().alert("❌ Không kết nối được runner:\n" + e.message + "\n\nKiểm tra lại URL & Token trong menu.");
  }
}

/* ================= PROCESS (GENERIC) ================= */
function processLinkToImage_(sheet, row, linkCol, imageCol, logCol, tempIndex, label) {
  if (hasImageInRow_(sheet, row, imageCol)) {
    logToCol_(sheet, row, logCol, "⏭️ Đã có ảnh → skip");
    return { ok: true, skipped: true };
  }

  const linkCell = sheet.getRange(row, linkCol);
  const rawText = (linkCell.getDisplayValue() || "").trim();
  const url = extractUrlFromCell_(linkCell);

  if (!url) {
    if (!rawText) {
      logToCol_(sheet, row, logCol, "");
      return { ok: true, skipped: true, empty: true };
    }
    logToCol_(sheet, row, logCol, `❌ Không có link ở cột ${String.fromCharCode(64 + linkCol)}`);
    return { ok: false, reason: "no_url" };
  }

  const name = (sheet.getRange(row, COL_NAME).getDisplayValue() || "").trim();

  if (isYupoo_(url)) {
    const key = parseKeyFromYupoo_(url);
    if (!key) {
      logToCol_(sheet, row, logCol, "❌ Link yupoo không parse được key");
      return { ok: false, reason: "bad_key" };
    }

    const fileId = getIndexedFileId_(tempIndex, key);
    if (!fileId) {
      removeImageAtRow_(sheet, row, imageCol);
      logToCol_(sheet, row, logCol, `❌ Thiếu ảnh (key: ${key})`);
      return { ok: false, reason: "missing", key };
    }

    let file = null;
    let info = null;

    try {
      file = DriveApp.getFileById(fileId);
      info = inspectDriveImageFile_(file);

      if (!info.ok) {
        removeImageAtRow_(sheet, row, imageCol);
        logToCol_(sheet, row, logCol, `❌ Ảnh Drive không hợp lệ (key: ${key}) — ${formatImageInspectError_(info)}`);
        return { ok: false, reason: "bad_image", key, detail: info.reason };
      }

      const safeName = name ? name + ".jpg" : file.getName();
      const blob = Utilities.newBlob(
        info.blob.getBytes(),
        "image/jpeg",
        safeName
      );

      insertImageByBlob_(sheet, row, blob, imageCol);
      const dimText = info.width && info.height ? ` | ${info.width}x${info.height}` : "";
      logToCol_(sheet, row, logCol, `✅ OK (key: ${key} | ${info.size}B${dimText})`);
      return { ok: true };
    } catch (e) {
      removeImageAtRow_(sheet, row, imageCol);

      const debugMsg =
        `❌ INSERT FAIL | row=${row}` +
        ` | file=${typeof file !== "undefined" ? file.getName() : "?"}` +
        ` | fileId=${fileId}` +
        ` | mime=${typeof info !== "undefined" && info.mime ? info.mime : "?"}` +
        ` | format=${typeof info !== "undefined" && info.format ? info.format : "?"}` +
        ` | size=${typeof info !== "undefined" && info.size != null ? info.size : "?"}B` +
        ` | dim=${typeof info !== "undefined" && info.width ? info.width : "?"}x${typeof info !== "undefined" && info.height ? info.height : "?"}` +
        ` | error=${e.message}`;

      Logger.log(debugMsg);
      logToCol_(
        sheet,
        row,
        logCol,
        `⚠ CẦN EXPORT | Ảnh đã tải vào TEMP Drive nhưng Google Sheets không insert được | key=${key} | ${info && info.size != null ? info.size : "?"}B`
      );

      return { ok: false, reason: "needs_export", needsExport: true };
    }
  }

  // Store/Product page hoặc direct: ưu tiên flow URL cũ trước.
  // Nếu proxy/direct URL đều fail thì mới fallback sang file MD5 trên TEMP Drive.
  try {
    insertImageByUrl_(sheet, row, proxyToPng_(url), imageCol);
    logToCol_(sheet, row, logCol, "✅ OK (proxy)");
    return { ok: true };
  } catch (e) {
    try {
      insertImageByUrl_(sheet, row, url, imageCol);
      logToCol_(sheet, row, logCol, "✅ OK (direct)");
      return { ok: true };
    } catch (e2) {
      // Giữ nguyên fallback Drive MD5 nếu URL không insert được.
    }
  }

  const md5Key = md5Text_(url);
  const md5FileId = getIndexedFileId_(tempIndex, md5Key);

  if (md5FileId) {
    let file = null;
    let info = null;

    try {
      file = DriveApp.getFileById(md5FileId);
      info = inspectDriveImageFile_(file);

      if (!info.ok) {
        removeImageAtRow_(sheet, row, imageCol);
        logToCol_(sheet, row, logCol, `❌ Ảnh Drive không hợp lệ (md5: ${md5Key}) — ${formatImageInspectError_(info)}`);
        return { ok: false, reason: "bad_image", key: md5Key, detail: info.reason };
      }

      const safeName = name ? name + ".jpg" : file.getName();
      const blob = Utilities.newBlob(
        info.blob.getBytes(),
        "image/jpeg",
        safeName
      );

      insertImageByBlob_(sheet, row, blob, imageCol);
      const dimText = info.width && info.height ? ` | ${info.width}x${info.height}` : "";
      logToCol_(sheet, row, logCol, `✅ OK (md5 fallback: ${md5Key} | ${info.size}B${dimText})`);
      return { ok: true };
    } catch (e) {
      removeImageAtRow_(sheet, row, imageCol);

      const debugMsg =
        `❌ INSERT FAIL | row=${row}` +
        ` | file=${typeof file !== "undefined" && file ? file.getName() : "?"}` +
        ` | fileId=${md5FileId}` +
        ` | mime=${typeof info !== "undefined" && info && info.mime ? info.mime : "?"}` +
        ` | format=${typeof info !== "undefined" && info && info.format ? info.format : "?"}` +
        ` | size=${typeof info !== "undefined" && info && info.size != null ? info.size : "?"}B` +
        ` | dim=${typeof info !== "undefined" && info && info.width ? info.width : "?"}x${typeof info !== "undefined" && info && info.height ? info.height : "?"}` +
        ` | error=${e.message}`;

      Logger.log(debugMsg);
      logToCol_(
        sheet,
        row,
        logCol,
        `⚠ CẦN EXPORT | Ảnh đã tải vào TEMP Drive nhưng Google Sheets không insert được | md5=${md5Key} | ${info && info.size != null ? info.size : "?"}B`
      );

      return { ok: false, reason: "needs_export", needsExport: true };
    }
  }

  removeImageAtRow_(sheet, row, imageCol);
  logToCol_(sheet, row, logCol, "❌ Không insert được URL");
  return { ok: false, reason: "url_fail" };
}

/* ================= PROCESS SINGLE ROW ================= */
function processRow_(sheet, row, tempIndex) {
  const r1 = processLinkToImage_(sheet, row, COL_LINK, COL_IMAGE, COL_LOG, tempIndex, "L1");
  const r2 = processLinkToImage_(sheet, row, COL_LINK2, COL_IMAGE2, COL_LOG2, tempIndex, "L2");

  const fail1 = !r1.ok && !r1.skipped;
  const fail2 = !r2.ok && !r2.skipped && !r2.empty;

  if (fail1 || fail2) {
    return { ok: false, reason: fail1 ? r1.reason : r2.reason, skipped: false };
  }
  return { ok: true, skipped: (r1.skipped && r2.skipped) };
}

/* ================= SMART BATCH ================= */
function runBatch_(batchSize) {
  const sheet = SpreadsheetApp.getActiveSheet();
  const lastRow = sheet.getLastRow();

  if (lastRow < 2) {
    SpreadsheetApp.getUi().alert("Không có dữ liệu.");
    return;
  }

  sheet.setColumnWidth(COL_IMAGE, TARGET_COL_WIDTH_PX);
  sheet.setColumnWidth(COL_IMAGE2, TARGET_COL_WIDTH_PX);
  sheet.setRowHeights(2, lastRow - 1, TARGET_ROW_HEIGHT_PX);

  // Build image cache once per batch instead of sheet.getImages() per row.
  setImageCache_(sheet);

  const tempIndex = buildTempFolderIndex_();

  let processed = 0, ok = 0, fail = 0, skipped = 0;
  const startRow = Math.max(2, getLastProcessed_() + 1);

  for (let r = startRow; r <= lastRow && processed < batchSize; r++) {
    const result = processRow_(sheet, r, tempIndex);

    if (result.ok) {
      ok++;
      removeFailedRow_(r);
    } else if (!result.skipped) {
      fail++;
      addFailedRow_(r);
    } else {
      skipped++;
    }

    processed++;
    updateLastProcessed_(r);

    if (processed % 100 === 0) SpreadsheetApp.flush();
  }

  SpreadsheetApp.flush();
  PropertiesService.getScriptProperties().setProperty(BATCH_LAST_SIZE_PROP, String(batchSize));
  const totalFailed = getFailedRows_().length;

  SpreadsheetApp.getUi().alert(
    `Batch ${batchSize} hoàn tất\n` +
    `Từ dòng ${startRow} → xử lý ${processed} dòng\n` +
    `OK: ${ok} | Skip: ${skipped} | Fail: ${fail}\n` +
    `Last processed đến: ${getLastProcessed_()}\n` +
    `Failed rows còn lại: ${totalFailed}\n\n` +
    `Chạy lại batch để tiếp tục. Nếu cần, dùng Retry ALL Failed Rows sau.`
  );
}

/* ================= RETRY FAILED - V2 ================= */
function retryAllFailed() {
  const ui = SpreadsheetApp.getUi();
  const sheet = SpreadsheetApp.getActiveSheet();
  const lastRow = sheet.getLastRow();

  if (lastRow < 2) {
    ui.alert("Không có dữ liệu.");
    return;
  }

  const values = sheet.getRange(2, 1, lastRow - 1, 9).getDisplayValues();
  let rows = [];

  for (let i = 0; i < values.length; i++) {
    const rowNum = i + 2;
    const statusF = ((values[i][5] || "") + "").toLowerCase();
    const statusI = ((values[i][8] || "") + "").toLowerCase();

    const failF = isFailedStatus_(statusF);
    const failI = isFailedStatus_(statusI);

    if (failF || failI) rows.push(rowNum);
  }

  rows = [...new Set(rows)].sort((a, b) => a - b);

  if (!rows.length) {
    ui.alert("Không có dòng lỗi cần retry.");
    return;
  }

  if (ui.alert(
    `Retry ${rows.length} dòng fail trên sheet?\nRows: ${rows.slice(0, 20).join(", ")}${rows.length > 20 ? " ..." : ""}`,
    ui.ButtonSet.OK_CANCEL
  ) !== ui.Button.OK) return;

  try {
    const result = callRunnerPath_("/run-rows", { rows: rows });

    Utilities.sleep(RETRY_WAIT_MS);

    sheet.setColumnWidth(COL_IMAGE, TARGET_COL_WIDTH_PX);
    sheet.setColumnWidth(COL_IMAGE2, TARGET_COL_WIDTH_PX);
    sheet.setRowHeights(2, lastRow - 1, TARGET_ROW_HEIGHT_PX);

    // Build image cache once before inserting retry results.
    setImageCache_(sheet);

    let fixed = 0;
    let pendingRows = [...rows];
    const MAX_PASSES = 3;

    for (let pass = 1; pass <= MAX_PASSES; pass++) {
      if (!pendingRows.length) break;

      const tempIndex = buildTempFolderIndex_();
      const nextPending = [];

      for (let r of pendingRows) {
        const rowResult = processRow_(sheet, r, tempIndex);

        if (rowResult.ok) {
          fixed++;
          removeFailedRow_(r);
        } else {
          addFailedRow_(r);
          nextPending.push(r);
        }

        updateLastProcessed_(r);
      }

      SpreadsheetApp.flush();
      pendingRows = nextPending;

      if (pendingRows.length && pass < MAX_PASSES) {
        Utilities.sleep(7000);
      }
    }

    ui.alert(
      `Retry hoàn tất\n` +
      `Runner → OK: ${(result && result.ok) || 0} | Fail: ${(result && result.fail) || 0} | Total: ${(result && result.total) || 0}\n\n` +
      `Fixed trên sheet: ${fixed}\n` +
      `Still fail: ${pendingRows.length}`
    );

  } catch (e) {
    ui.alert("❌ Retry failed lỗi:\n" + e.message);
  }
}

/* ================= UPDATE SELECTED ROWS ================= */
function getSelectedRowNumbers_() {
  const sheet = SpreadsheetApp.getActiveSheet();
  const range = sheet.getActiveRange();
  if (!range) return [];

  const startRow = range.getRow();
  const numRows = range.getNumRows();

  const rows = [];
  for (let i = 0; i < numRows; i++) {
    const row = startRow + i;
    if (row >= 2) rows.push(row);
  }

  return [...new Set(rows)].sort((a, b) => a - b);
}

/* ================= UPDATE SELECTED ROWS (PATCH: DRIVE TRƯỚC, PYTHON SAU) =================
 * Thay TOÀN BỘ hàm updateSelectedRowsNow() cũ bằng hàm này.
 *
 * Luồng mới:
 *  1) Quét TEMP Drive, chèn ảnh đã có sẵn cho các dòng đang chọn (KHÔNG gọi Python).
 *  2) Chỉ những dòng vẫn thiếu ảnh mới gửi sang Python (/run-rows).
 *  3) Chờ Drive sync, rebuild index tối đa 3 pass cho các dòng đó.
 *
 * Ngoài ra: KHÔNG cập nhật LAST_PROCESSED nữa, để Smart Batch không bị nhảy cóc
 * qua các dòng chưa xử lý khi bạn chọn 1 dòng ở xa phía dưới.
 *******************************************************************************************/
function updateSelectedRowsNow() {
  const ui = SpreadsheetApp.getUi();
  const rows = getSelectedRowNumbers_();

  if (!rows.length) {
    ui.alert("Hãy bôi đen 1 hoặc nhiều dòng trước.");
    return;
  }

  if (ui.alert(
    `Update ảnh cho ${rows.length} dòng đang chọn?\nRows: ${rows.join(", ")}`,
    ui.ButtonSet.OK_CANCEL
  ) !== ui.Button.OK) return;

  const sheet = SpreadsheetApp.getActiveSheet();
  const lastRow = sheet.getLastRow();
  const validRows = rows.filter(r => r >= 2 && r <= lastRow);

  sheet.setColumnWidth(COL_IMAGE, TARGET_COL_WIDTH_PX);
  sheet.setColumnWidth(COL_IMAGE2, TARGET_COL_WIDTH_PX);
  sheet.setRowHeights(2, lastRow - 1, TARGET_ROW_HEIGHT_PX);

  setImageCache_(sheet);

  // ===== BƯỚC 1: Lấy ảnh đã có trong TEMP Drive, không gọi Python =====
  let fixedFromDrive = 0;
  let needPython = [];   // dòng Python có thể giúp được (thiếu ảnh / ảnh lỗi / URL fail)
  let otherFail = [];    // dòng Python không giúp được (không có link, cần export...)

  let tempIndex = buildTempFolderIndex_();

  for (let r of validRows) {
    const res = processRow_(sheet, r, tempIndex);
    if (res.ok) {
      fixedFromDrive++;
      removeFailedRow_(r);
    } else if (["missing", "bad_image", "url_fail"].includes(res.reason)) {
      needPython.push(r);
    } else {
      otherFail.push(r);
      addFailedRow_(r);
    }
  }
  SpreadsheetApp.flush();

  // ===== BƯỚC 2: Chỉ gọi Python cho dòng còn thiếu =====
  let result = null;
  let fixedAfterPython = 0;
  let pendingRows = [...needPython];

  if (pendingRows.length) {
    try {
      result = callRunnerPath_("/run-rows", { rows: pendingRows });
    } catch (e) {
      pendingRows.forEach(r => addFailedRow_(r));
      ui.alert(
        `Đã lấy từ Drive: ${fixedFromDrive} dòng.\n` +
        `❌ Không gọi được Python cho ${pendingRows.length} dòng còn thiếu:\n${e.message}`
      );
      return;
    }

    Utilities.sleep(RETRY_WAIT_MS);

    const MAX_PASSES = 3;
    for (let pass = 1; pass <= MAX_PASSES; pass++) {
      if (!pendingRows.length) break;

      tempIndex = buildTempFolderIndex_();
      const nextPending = [];

      for (let r of pendingRows) {
        const res = processRow_(sheet, r, tempIndex);
        if (res.ok) {
          fixedAfterPython++;
          removeFailedRow_(r);
        } else {
          nextPending.push(r);
        }
      }

      SpreadsheetApp.flush();
      pendingRows = nextPending;

      if (pendingRows.length && pass < MAX_PASSES) Utilities.sleep(7000);
    }

    pendingRows.forEach(r => addFailedRow_(r));
  }

  const stillFail = [...pendingRows, ...otherFail].sort((a, b) => a - b);

  ui.alert(
    `Update dòng đang chọn hoàn tất\n\n` +
    `✅ Lấy từ ảnh có sẵn trên Drive: ${fixedFromDrive}\n` +
    `🐍 Gửi Python tải mới: ${needPython.length} dòng` +
    (result ? ` (Runner OK: ${result.ok || 0} | Fail: ${result.fail || 0})` : "") + `\n` +
    `✅ Fix sau khi Python tải: ${fixedAfterPython}\n` +
    `❌ Still fail: ${stillFail.length}` +
    (stillFail.length ? `\nRows: ${stillFail.slice(0, 30).join(", ")}${stillFail.length > 30 ? " ..." : ""}` : "")
  );
}

/* ================= BATCH SHORTCUTS ================= */
function batch100() { runBatch_(100); }
function batch200() { runBatch_(200); }
function batch300() { runBatch_(300); }

/* ================= CLEAN & EXPORT ================= */
function clearImages() {
  const sheet = SpreadsheetApp.getActiveSheet();
  let count = 0;

  sheet.getImages().forEach(img => {
    try {
      const a = img.getAnchorCell();
      if (a && a.getColumn() === COL_IMAGE) {
        img.remove();
        count++;
      }
    } catch (e) {}
  });

  clearImageCache_();
  SpreadsheetApp.getUi().alert(`Đã xóa ${count} ảnh ở cột E.`);
}

function clearLogs() {
  const sheet = SpreadsheetApp.getActiveSheet();
  const lr = sheet.getLastRow();
  if (lr > 1) sheet.getRange(2, COL_LOG, lr - 1, 1).clearContent();
  SpreadsheetApp.getUi().alert("Đã xóa hết log ở cột F.");
}

function clearLink2Outputs() {
  const sheet = SpreadsheetApp.getActiveSheet();
  const lr = sheet.getLastRow();
  let countImg = 0;

  sheet.getImages().forEach(img => {
    try {
      const a = img.getAnchorCell();
      if (a && a.getColumn() === COL_IMAGE2) {
        img.remove();
        countImg++;
      }
    } catch (e) {}
  });

  if (lr > 1) sheet.getRange(2, COL_LOG2, lr - 1, 1).clearContent();
  clearImageCache_();

  SpreadsheetApp.getUi().alert(`✅ Done.\n- Removed ${countImg} images in col H\n- Cleared status in col I`);
}

function showExportExcelLink() {
  const ui = SpreadsheetApp.getUi();
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const sheet = SpreadsheetApp.getActiveSheet();

  try {
    const result = callRunnerPath_("/export-xlsx-with-images", {
      spreadsheet_id: ss.getId(),
      sheet_name: sheet.getName()
    });

    if (!result || !result.ok || !result.download_url) {
      throw new Error((result && (result.error || result.message)) || "Runner không trả về link tải Excel.");
    }

    const fileName = result.file_name || "export_with_images.xlsx";
    const inserted = Number(result.images_inserted || 0);
    const missing = Number(result.images_missing || 0);
    const url = result.download_url;

    const html =
      `<div style="padding:20px;font-family:Arial;line-height:1.5;">` +
      `<b>Excel đã tạo xong:</b><br>` +
      `<span style="font-size:13px;color:#555;">${fileName}</span><br><br>` +
      `<a href="${url}" target="_blank" style="color:#1a73e8;text-decoration:none;font-weight:bold;font-size:15px;">TẢI FILE .XLSX CÓ ẢNH</a>` +
      `<p style="margin-top:15px;color:#666;font-size:13px;">Ảnh fallback đã nhúng: ${inserted} | Không tìm thấy ảnh fallback: ${missing}</p>` +
      `</div>`;

    ui.showModalDialog(
      HtmlService.createHtmlOutput(html).setWidth(470).setHeight(220),
      "Export Excel"
    );

  } catch (e) {
    // Giữ fallback export cũ để không làm mất chức năng hiện tại nếu runner tạm thời không chạy.
    const id = ss.getId();
    const oldUrl = `https://docs.google.com/spreadsheets/d/${id}/export?format=xlsx`;
    const html =
      `<div style="padding:20px;font-family:Arial;line-height:1.5;">` +
      `<b>⚠️ Không tạo được bản Excel nhúng ảnh qua Python.</b><br>` +
      `<span style="font-size:12px;color:#b00020;">${String(e.message || e)}</span><br><br>` +
      `<a href="${oldUrl}" target="_blank" style="color:#1a73e8;text-decoration:none;font-weight:bold;">TẢI FILE .XLSX THEO CÁCH CŨ</a>` +
      `</div>`;

    ui.showModalDialog(
      HtmlService.createHtmlOutput(html).setWidth(520).setHeight(230),
      "Export Excel"
    );
  }
}

function trashAllTempFiles() {
  const ui = SpreadsheetApp.getUi();
  if (ui.alert("Trash HẾT file trong __TEMP_ACTIVE__?", ui.ButtonSet.OK_CANCEL) !== ui.Button.OK) return;

  const folder = DriveApp.getFolderById(TEMP_FOLDER_ID);
  let count = 0;
  const files = folder.getFiles();

  while (files.hasNext()) {
    files.next().setTrashed(true);
    count++;
  }

  ui.alert(`Đã trash ${count} file.`);
}