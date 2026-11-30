/*******************************************************
 * AUTO RETRY — chèn ảnh tự động cho tới khi đủ ảnh
 *
 * Dán file này vào CÙNG project Apps Script với Code.gs (thêm file mới tên AutoRetry).
 *
 * Cách chạy:
 *  - Menu "🔁 Auto Retry (đến khi đủ ảnh)" → bật chạy ngầm, mỗi 1 phút 1 lượt:
 *      1) Chèn ảnh đã có trên Drive cho mọi ô còn thiếu (KHÔNG chờ Python).
 *      2) Hỏi Python (/status) xem còn đang tải không.
 *      3) Python còn tải → lượt sau chèn tiếp.
 *         Python xong mà còn thiếu → nhờ Python tải lại các dòng đó (1 lần).
 *      4) Đủ ảnh → ✅ tự dừng. Không tiến thêm được → ⚠️ tự dừng + liệt kê dòng lỗi.
 *  - Trạng thái: ô AR_STATUS_CELL (mặc định A1) + bảng bên phải "📊 Trạng thái Auto Retry".
 *  - "⏹ Dừng Auto Retry" để tắt bất cứ lúc nào.
 *
 * Chạy ngầm bằng trigger thời gian nên KHÔNG mở hộp thoại nào trong lúc chạy.
 *******************************************************/

const AR_STATE_PROP = "YPU_AUTO_RETRY_STATE";
const AR_TICK_FN = "autoRetryTick";
const AR_TICK_MINUTES = 1;
const AR_TIME_BUDGET_MS = 4.5 * 60 * 1000;   // Apps Script cắt mỗi lượt ở 6 phút
const AR_IDLE_ROUNDS_TO_STOP = 2;             // Python xong + 2 lượt không chèn thêm được → dừng
const AR_PYTHON_RETRY_MAX = 1;                // số lần nhờ Python tải lại dòng thiếu sau khi Python xong
const AR_MAX_HOURS = 6;                       // an toàn: tự dừng sau 6 giờ
const AR_STATUS_CELL = "A1";
const AR_PYTHON_FIXABLE = ["missing", "bad_image", "url_fail"];  // Python tải lại có thể sửa được

/* ================= STATE ================= */
function autoRetryNow_() {
  return Date.now();
}

function autoRetryLoadState_() {
  const raw = PropertiesService.getScriptProperties().getProperty(AR_STATE_PROP);
  if (!raw) return null;
  try { return JSON.parse(raw); } catch (e) { return null; }
}

/* Người dùng có thể bấm Dừng trong lúc một lượt đang chạy → lượt đó phải tự thoát. */
function autoRetryStillActive_() {
  const s = autoRetryLoadState_();
  return !!(s && s.active);
}

function autoRetrySaveState_(state) {
  state.updatedAt = autoRetryNow_();
  PropertiesService.getScriptProperties().setProperty(AR_STATE_PROP, JSON.stringify(state));
}

/* ================= TRIGGER ================= */
function autoRetryDeleteTriggers_() {
  ScriptApp.getProjectTriggers().forEach(t => {
    if (t.getHandlerFunction() === AR_TICK_FN) ScriptApp.deleteTrigger(t);
  });
}

function autoRetryEnsureTrigger_() {
  autoRetryDeleteTriggers_();
  ScriptApp.newTrigger(AR_TICK_FN).timeBased().everyMinutes(AR_TICK_MINUTES).create();
}

/* ================= MENU ACTIONS ================= */
function autoRetryStart() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const sheet = SpreadsheetApp.getActiveSheet();
  const old = autoRetryLoadState_();
  if (old && old.active) {
    ss.toast("Auto Retry đang chạy rồi — mở bảng trạng thái.", "🔁 Auto Retry", 5);
    autoRetryShowStatus();
    return;
  }

  const state = {
    active: true,
    sheetId: sheet.getSheetId(),
    sheetName: sheet.getName(),
    startedAt: autoRetryNow_(),
    round: 0,
    idleRounds: 0,
    pythonRetries: 0,
    fixedTotal: 0,
    lastFixed: 0,
    missing: null,
    missingRows: [],
    permanentRows: [],
    python: null,
    phase: "starting",
    result: null,
    lastError: ""
  };
  autoRetrySaveState_(state);
  autoRetryEnsureTrigger_();
  autoRetryWriteStatus_(sheet, state);
  ss.toast("Đã bật Auto Retry. Chạy ngầm mỗi phút, tự dừng khi đủ ảnh.", "🔁 Auto Retry", 6);
  autoRetryShowStatus();
  autoRetryTick();   // lượt đầu chạy ngay
}

function autoRetryStop() {
  const state = autoRetryLoadState_() || {};
  autoRetryDeleteTriggers_();
  if (state.active) {
    autoRetryFinish_(state, autoRetryGetSheet_(state), "stopped");
  }
  try {
    SpreadsheetApp.getActiveSpreadsheet().toast("Đã dừng Auto Retry.", "⏹ Auto Retry", 5);
  } catch (e) {}
}

function autoRetryShowStatus() {
  const html = HtmlService.createHtmlOutput(autoRetrySidebarHtml_()).setTitle("🔁 Auto Retry");
  SpreadsheetApp.getUi().showSidebar(html);
}

/* Gọi từ bảng bên phải (google.script.run). */
function getAutoRetryStatus() {
  const state = autoRetryLoadState_();
  return {
    state: state,
    text: state ? autoRetryStatusText_(state) : "Auto Retry chưa chạy lần nào.",
    level: state ? autoRetryLevel_(state) : "idle"
  };
}

/* ================= SHEET HELPERS ================= */
function autoRetryGetSheet_(state) {
  if (!state) return null;
  const sheets = SpreadsheetApp.getActiveSpreadsheet().getSheets();
  for (let s of sheets) {
    if (s.getSheetId() === state.sheetId) return s;
  }
  return null;
}

/* Đọc link cả cột một lần (nhanh hơn đọc từng ô). Trả về mảng url|null, index 0 = dòng 2. */
function autoRetryReadLinks_(sheet, col, lastRow) {
  if (lastRow < 2) return [];
  const range = sheet.getRange(2, col, lastRow - 1, 1);
  const rich = range.getRichTextValues();
  const formulas = range.getFormulas();
  const display = range.getDisplayValues();
  const out = [];
  for (let i = 0; i < display.length; i++) {
    let url = null;
    try {
      const rt = rich[i][0];
      if (rt) {
        url = rt.getLinkUrl();
        if (!url && rt.getRuns) {
          for (let run of rt.getRuns()) {
            if (run.getLinkUrl()) { url = run.getLinkUrl(); break; }
          }
        }
      }
    } catch (e) {}
    if (!url) {
      const f = String(formulas[i][0] || "").trim();
      const m = f.match(/^=HYPERLINK\("([^"]+)"/i);
      if (m) url = m[1];
    }
    if (!url) {
      const m = String(display[i][0] || "").trim().match(/https?:\/\/[^\s"]+/i);
      if (m) url = m[0];
    }
    out.push(url || null);
  }
  return out;
}

/*
 * Các ô cần ảnh: có link ở B mà E chưa có ảnh, hoặc có link ở G mà H chưa có ảnh.
 * Cần gọi setImageCache_(sheet) trước. Trả về [{row, linkCol, imageCol, logCol}] theo thứ tự dòng.
 */
function autoRetryFindMissing_(sheet) {
  const lastRow = sheet.getLastRow();
  const pairs = [
    { linkCol: COL_LINK, imageCol: COL_IMAGE, logCol: COL_LOG, label: "L1" },
    { linkCol: COL_LINK2, imageCol: COL_IMAGE2, logCol: COL_LOG2, label: "L2" }
  ];
  const tasks = [];
  for (let p of pairs) {
    const links = autoRetryReadLinks_(sheet, p.linkCol, lastRow);
    for (let i = 0; i < links.length; i++) {
      if (!links[i]) continue;
      const row = i + 2;
      if (hasImageInRow_(sheet, row, p.imageCol)) continue;
      tasks.push({ row: row, linkCol: p.linkCol, imageCol: p.imageCol, logCol: p.logCol, label: p.label });
    }
  }
  tasks.sort((a, b) => a.row - b.row || a.linkCol - b.linkCol);
  return tasks;
}

/* ================= PYTHON ================= */
function autoRetryRunnerStatus_() {
  try {
    const url = buildRunnerUrl_("/status") + "?token=" + encodeURIComponent(getRunnerToken_());
    const res = UrlFetchApp.fetch(url, {
      method: "get",
      muteHttpExceptions: true,
      headers: { "ngrok-skip-browser-warning": "1" }   // ngrok free: skip the HTML warning page
    });
    const code = res.getResponseCode();
    if (code !== 200) {
      return { reachable: false, error: "HTTP " + code };
    }
    const data = JSON.parse(res.getContentText());
    return {
      reachable: true,
      busy: !!(data.busy || data.running),
      done: Number(data.done || 0),
      total: Number(data.total || 0),
      ok: Number(data.ok || 0),
      fail: Number(data.fail || 0),
      currentRow: data.current_row == null ? null : Number(data.current_row)
    };
  } catch (e) {
    return { reachable: false, error: String(e.message || e) };
  }
}

/* ================= ONE ROUND ================= */
function autoRetryTick() {
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(1000)) return "locked";   // lượt trước chưa xong
  try {
    const state = autoRetryLoadState_();
    if (!state || !state.active) {
      autoRetryDeleteTriggers_();
      return "inactive";
    }

    const t0 = autoRetryNow_();
    const sheet = autoRetryGetSheet_(state);
    if (!sheet) {
      state.lastError = "Không tìm thấy sheet '" + state.sheetName + "' (đã xoá/đổi?)";
      return autoRetryFinish_(state, null, "error");
    }
    if (t0 - state.startedAt > AR_MAX_HOURS * 3600 * 1000) {
      return autoRetryFinish_(state, sheet, "timeout");
    }

    state.round++;
    state.phase = "inserting";
    state.python = autoRetryRunnerStatus_();
    autoRetrySaveState_(state);
    autoRetryWriteStatus_(sheet, state);

    const lastRow = sheet.getLastRow();
    if (lastRow >= 2) {
      sheet.setColumnWidth(COL_IMAGE, TARGET_COL_WIDTH_PX);
      sheet.setColumnWidth(COL_IMAGE2, TARGET_COL_WIDTH_PX);
      sheet.setRowHeights(2, lastRow - 1, TARGET_ROW_HEIGHT_PX);
    }

    setImageCache_(sheet);
    const tasks = autoRetryFindMissing_(sheet);
    const tempIndex = tasks.length ? buildTempFolderIndex_() : {};

    let fixed = 0;
    let timeUp = false;
    const still = [];       // task còn thiếu
    const permanent = [];   // task Python không giúp được (cần export, không có link...)
    for (let i = 0; i < tasks.length; i++) {
      const t = tasks[i];
      if (i > 0 && i % 25 === 0 && !autoRetryStillActive_()) {
        SpreadsheetApp.flush();
        return "stopped";
      }
      if (autoRetryNow_() - t0 > AR_TIME_BUDGET_MS) {
        timeUp = true;
        for (let j = i; j < tasks.length; j++) still.push(tasks[j]);
        break;
      }
      const res = processLinkToImage_(sheet, t.row, t.linkCol, t.imageCol, t.logCol, tempIndex, t.label);
      if (res.ok) {
        fixed++;
      } else {
        still.push(t);
        if (AR_PYTHON_FIXABLE.indexOf(res.reason) < 0) permanent.push(t);
      }
      if ((i + 1) % 50 === 0) SpreadsheetApp.flush();
    }
    SpreadsheetApp.flush();
    if (!autoRetryStillActive_()) return "stopped";

    const stillRows = autoRetryUniqueRows_(still);
    const permanentRows = autoRetryUniqueRows_(permanent);
    stillRows.forEach(r => addFailedRow_(r));
    tasks.filter(t => stillRows.indexOf(t.row) < 0).forEach(t => removeFailedRow_(t.row));

    state.fixedTotal += fixed;
    state.lastFixed = fixed;
    state.missing = stillRows.length;
    state.missingRows = stillRows.slice(0, 200);
    state.permanentRows = permanentRows.slice(0, 200);

    if (!stillRows.length) {
      return autoRetryFinish_(state, sheet, "done");
    }

    const py = state.python || {};
    const pythonBusy = !!(py.reachable && py.busy);
    const fixableRows = autoRetryUniqueRows_(still.filter(t => permanent.indexOf(t) < 0));

    if (timeUp || fixed > 0 || pythonBusy) {
      state.idleRounds = 0;
      state.phase = pythonBusy ? "waiting_python" : "inserting";
    } else if (fixableRows.length && py.reachable && state.pythonRetries < AR_PYTHON_RETRY_MAX) {
      // Python đã xong mà vẫn thiếu → nhờ Python tải lại đúng các dòng đó.
      state.pythonRetries++;
      state.idleRounds = 0;
      state.phase = "sent_python";
      state.sentRows = fixableRows.length;
      autoRetrySaveState_(state);
      autoRetryWriteStatus_(sheet, state);
      try {
        callRunnerPath_("/run-rows", { rows: fixableRows });
      } catch (e) {
        // Hết thời gian chờ là bình thường: Python vẫn tải tiếp, lượt sau sẽ thấy "đang tải".
        state.lastError = String(e.message || e).slice(0, 200);
      }
    } else {
      state.idleRounds++;
      state.phase = "idle_wait";
      if (state.idleRounds >= AR_IDLE_ROUNDS_TO_STOP) {
        return autoRetryFinish_(state, sheet, "stuck");
      }
    }

    autoRetrySaveState_(state);
    autoRetryWriteStatus_(sheet, state);
    return state.phase;
  } finally {
    lock.releaseLock();
  }
}

function autoRetryUniqueRows_(tasks) {
  const seen = {};
  const out = [];
  tasks.forEach(t => {
    if (!seen[t.row]) { seen[t.row] = true; out.push(t.row); }
  });
  return out.sort((a, b) => a - b);
}

function autoRetryFinish_(state, sheet, result) {
  state.active = false;
  state.result = result;
  state.phase = "finished";
  state.finishedAt = autoRetryNow_();
  autoRetrySaveState_(state);
  autoRetryDeleteTriggers_();
  if (sheet) autoRetryWriteStatus_(sheet, state);
  return result;
}

/* ================= STATUS TEXT ================= */
function autoRetryClock_(ms) {
  try {
    return Utilities.formatDate(new Date(ms || autoRetryNow_()), Session.getScriptTimeZone(), "HH:mm:ss");
  } catch (e) {
    return new Date(ms || autoRetryNow_()).toISOString().slice(11, 19);
  }
}

function autoRetryPythonText_(py) {
  if (!py) return "chưa kiểm tra";
  if (!py.reachable) return "không kết nối được (" + (py.error || "?") + ")";
  if (py.busy) {
    return py.total
      ? "đang tải " + py.done + "/" + py.total + (py.currentRow ? " (dòng " + py.currentRow + ")" : "")
      : "đang chạy";
  }
  return "đã xong";
}

function autoRetryRowsText_(rows) {
  if (!rows || !rows.length) return "";
  return rows.slice(0, 15).join(", ") + (rows.length > 15 ? " …(+" + (rows.length - 15) + ")" : "");
}

function autoRetryLevel_(state) {
  if (state.active) return "running";
  if (state.result === "done") return "done";
  if (state.result === "stopped") return "stopped";
  return "warning";
}

function autoRetryStatusText_(state) {
  const at = autoRetryClock_(state.updatedAt);
  if (state.active) {
    const phase = {
      starting: "đang khởi động",
      inserting: "đang chèn ảnh",
      waiting_python: "chờ Python tải thêm",
      sent_python: "đã nhờ Python tải lại " + (state.sentRows || 0) + " dòng thiếu",
      idle_wait: "Python xong, kiểm tra lần cuối (" + state.idleRounds + "/" + AR_IDLE_ROUNDS_TO_STOP + ")"
    }[state.phase] || state.phase;
    return "🔄 AUTO RETRY ĐANG CHẠY — lượt " + state.round + " (" + phase + ")" +
      " | đã chèn " + state.fixedTotal + " ảnh" +
      " | còn thiếu " + (state.missing == null ? "?" : state.missing) + " dòng" +
      " | Python: " + autoRetryPythonText_(state.python) +
      " | cập nhật " + at;
  }
  const end = autoRetryClock_(state.finishedAt || state.updatedAt);
  switch (state.result) {
    case "done":
      return "✅ AUTO RETRY XONG lúc " + end + " — đã chèn " + state.fixedTotal + " ảnh, không còn dòng thiếu ảnh.";
    case "stuck":
      return "⚠️ AUTO RETRY DỪNG lúc " + end + " — Python đã xong nhưng còn " + state.missing +
        " dòng không lấy được ảnh: " + autoRetryRowsText_(state.missingRows) +
        (state.permanentRows && state.permanentRows.length
          ? " (cần Export/kiểm tra link: " + autoRetryRowsText_(state.permanentRows) + ")" : "") +
        (state.python && !state.python.reachable ? " | Python không kết nối được" : "");
    case "timeout":
      return "⚠️ AUTO RETRY DỪNG lúc " + end + " — đã chạy quá " + AR_MAX_HOURS + " giờ. Còn thiếu " +
        state.missing + " dòng.";
    case "stopped":
      return "⏹ AUTO RETRY đã dừng thủ công lúc " + end + " — đã chèn " + state.fixedTotal + " ảnh.";
    case "error":
      return "❌ AUTO RETRY LỖI lúc " + end + " — " + (state.lastError || "");
    default:
      return "Auto Retry: " + (state.result || "?");
  }
}

function autoRetryWriteStatus_(sheet, state) {
  try {
    sheet.getRange(AR_STATUS_CELL).setValue(autoRetryStatusText_(state));
  } catch (e) {}
}

/* ================= SIDEBAR ================= */
function autoRetrySidebarHtml_() {
  return '<!DOCTYPE html><html><head><base target="_top"><style>' +
    'body{font-family:Arial,sans-serif;font-size:13px;padding:12px;color:#222}' +
    '#box{border-radius:8px;padding:12px;line-height:1.5;background:#f1f3f4}' +
    '.running{background:#e8f0fe!important;border-left:5px solid #1a73e8}' +
    '.done{background:#e6f4ea!important;border-left:5px solid #188038}' +
    '.warning{background:#fef7e0!important;border-left:5px solid #f9ab00}' +
    '.stopped{background:#f1f3f4!important;border-left:5px solid #5f6368}' +
    '.bar{height:8px;background:#dadce0;border-radius:4px;margin:8px 0}' +
    '.bar>div{height:8px;background:#1a73e8;border-radius:4px;width:0}' +
    'button{margin:10px 6px 0 0;padding:6px 12px;cursor:pointer}' +
    '#beat{color:#888;font-size:11px;margin-top:8px}' +
    '</style></head><body>' +
    '<div id="box">Đang tải trạng thái…</div>' +
    '<div class="bar"><div id="py"></div></div><div id="pytext"></div>' +
    '<button onclick="google.script.run.withSuccessHandler(load).autoRetryStop()">⏹ Dừng</button>' +
    '<button onclick="google.script.run.withSuccessHandler(load).autoRetryStart()">▶ Chạy lại</button>' +
    '<div id="beat"></div>' +
    '<script>' +
    'function render(s){var b=document.getElementById("box");b.className=s.level;b.textContent=s.text;' +
    'var p=(s.state&&s.state.python)||null,pct=0,t="";' +
    'if(p&&p.reachable&&p.total){pct=Math.round(100*p.done/p.total);t="Python: "+p.done+"/"+p.total+(p.busy?" (đang tải)":" (xong)");}' +
    'document.getElementById("py").style.width=pct+"%";document.getElementById("pytext").textContent=t;' +
    'document.getElementById("beat").textContent="Bảng tự cập nhật mỗi 5 giây — "+new Date().toLocaleTimeString();}' +
    'function load(){google.script.run.withSuccessHandler(render).getAutoRetryStatus();}' +
    'load();setInterval(load,5000);' +
    '</script></body></html>';
}
