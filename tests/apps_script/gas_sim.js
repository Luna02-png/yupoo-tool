/*
 * Simulated Google Apps Script environment: Sheets (over-grid images), Drive TEMP
 * folder, Script Properties, triggers, lock, UrlFetch -> fake Python runner.
 * Loads the REAL Code.gs + AutoRetry.gs into one V8 context, like Apps Script does.
 */
"use strict";
const fs = require("fs");
const path = require("path");
const vm = require("vm");
const crypto = require("crypto");

const ROOT = path.resolve(__dirname, "..", "..");

/* ---------- minimal JPEG bytes with a real SOF0 header (dimension check in Code.gs) ---------- */
function jpegBytes(w = 900, h = 900, size = 4000) {
  const b = new Array(size).fill(0);
  const head = [0xFF, 0xD8, 0xFF, 0xC0, 0x00, 0x11, 0x08, (h >> 8) & 255, h & 255, (w >> 8) & 255, w & 255, 3];
  head.forEach((v, i) => { b[i] = v; });
  b[size - 2] = 0xFF; b[size - 1] = 0xD9;
  return b.map(v => (v > 127 ? v - 256 : v));   // Apps Script bytes are signed
}

class RichText {
  constructor(text, url) { this.text = text; this.url = url; }
  getLinkUrl() { return this.url || null; }
  getRuns() { return [this]; }
  getText() { return this.text; }
}

class Image_ {
  constructor(sheet, row, col, source) { this.sheet = sheet; this.row = row; this.col = col; this.source = source; }
  getAnchorCell() { const s = this; return { getRow: () => s.row, getColumn: () => s.col }; }
  setWidth() { return this; }
  setHeight() { return this; }
  remove() { this.sheet.images = this.sheet.images.filter(i => i !== this); }
}

class Range {
  constructor(sheet, row, col, nr = 1, nc = 1) { Object.assign(this, { sheet, row, col, nr, nc }); }
  _cells(fn) {
    const out = [];
    for (let r = 0; r < this.nr; r++) {
      const line = [];
      for (let c = 0; c < this.nc; c++) line.push(fn(this.sheet.cell(this.row + r, this.col + c)));
      out.push(line);
    }
    return out;
  }
  getRichTextValues() { return this._cells(c => new RichText(c.text, c.url)); }
  getRichTextValue() { return this.getRichTextValues()[0][0]; }
  getFormulas() { return this._cells(c => c.formula || ""); }
  getFormula() { return this.getFormulas()[0][0]; }
  getDisplayValues() { return this._cells(c => c.text || ""); }
  getDisplayValue() { return this.getDisplayValues()[0][0]; }
  setValue(v) { this.sheet.set(this.row, this.col, { text: String(v), url: null, formula: "" }); return this; }
  clearContent() { return this._cells(() => 0) && this; }
  getRow() { return this.row; }
  getNumRows() { return this.nr; }
}

class Sheet {
  constructor(env, id, name) {
    this.env = env; this.id = id; this.name = name;
    this.cells = {};      // "r:c" -> {text,url,formula}
    this.images = [];
    this.inserts = [];    // (row,col,source) history
  }
  cell(r, c) { return this.cells[r + ":" + c] || { text: "", url: null, formula: "" }; }
  set(r, c, v) { this.cells[r + ":" + c] = Object.assign({ text: "", url: null, formula: "" }, v); }
  link(r, c, url, text) { this.set(r, c, { text: text == null ? url : text, url }); }
  getSheetId() { return this.id; }
  getName() { return this.name; }
  getLastRow() {
    let m = 0;
    Object.keys(this.cells).forEach(k => { const r = +k.split(":")[0]; if ((this.cells[k].text || this.cells[k].url) && r > m) m = r; });
    this.images.forEach(i => { if (i.row > m) m = i.row; });
    return m;
  }
  getRange(a, b, c, d) {
    if (typeof a === "string") {
      const m = a.match(/^([A-Z]+)(\d+)$/);
      const col = m[1].split("").reduce((s, ch) => s * 26 + ch.charCodeAt(0) - 64, 0);
      return new Range(this, +m[2], col);
    }
    return new Range(this, a, b, c || 1, d || 1);
  }
  getImages() { this.env.counters.getImages++; return this.images.slice(); }
  insertImage(src, col, row) {
    if (this.env.insertFails && this.env.insertFails(row, col, src)) throw new Error("We're sorry, a server error occurred");
    const img = new Image_(this, row, col, src);
    this.images.push(img);
    this.inserts.push({ row, col, src });
    return img;
  }
  hasImage(row, col) { return this.images.some(i => i.row === row && i.col === col); }
  setColumnWidth() { return this; }
  setRowHeights() { return this; }
}

class DriveFile {
  constructor(id, name, bytes, updated) { Object.assign(this, { id, name, bytes, updated }); }
  getId() { return this.id; }
  getName() { return this.name; }
  getSize() { return this.bytes.length; }
  getMimeType() { return "image/jpeg"; }
  getLastUpdated() { return new Date(this.updated); }
  getBlob() { const f = this; return { getBytes: () => f.bytes.slice(), getContentType: () => "image/jpeg" }; }
  setTrashed() {}
}

function iterator(list) {
  let i = 0;
  return { hasNext: () => i < list.length, next: () => list[i++] };
}

function createEnv(opts = {}) {
  const env = {
    now: Date.parse("2026-11-30T10:00:00Z"),
    props: {},
    triggers: [],
    files: [],
    toasts: [],
    alerts: [],
    sidebars: [],
    fetches: [],
    counters: { getImages: 0, flush: 0 },
    lockFree: true,
    triggerMode: false,       // true = running from a time trigger (no UI)
    insertFails: null,
    python: { reachable: true, running: false, busy: false, done: 0, total: 0, current_row: null },
    onRunRows: null,          // (rows) => {} simulate python
    runRowsThrows: null,
    timePerInsertMs: 0,
  };
  env.sheet = new Sheet(env, 111, "Sheet1");
  env.sheets = [env.sheet];
  let fileSeq = 1;

  env.addDriveFile = (name, w, h, size) => {
    env.files.push(new DriveFile("f" + fileSeq++, name, jpegBytes(w, h, size), env.now));
  };

  const SpreadsheetApp = {
    getActiveSpreadsheet: () => ss,
    getActive: () => ss,
    getActiveSheet: () => env.sheet,
    flush: () => { env.counters.flush++; },
    getUi: () => {
      if (env.triggerMode) throw new Error("Cannot call SpreadsheetApp.getUi() from this context.");
      return ui;
    },
  };
  const ss = {
    getId: () => "SSID",
    getSheets: () => env.sheets.slice(),
    toast: (msg, title) => { env.toasts.push({ msg, title }); },
  };
  const ui = {
    ButtonSet: { OK_CANCEL: "OK_CANCEL" },
    Button: { OK: "OK" },
    alert: (m) => { env.alerts.push(m); return "OK"; },
    showSidebar: (h) => { env.sidebars.push(h); },
    showModalDialog: () => {},
  };

  const props = {
    getProperty: k => (k in env.props ? env.props[k] : null),
    setProperty: (k, v) => { env.props[k] = String(v); return props; },
    deleteProperty: k => { delete env.props[k]; },
    getProperties: () => Object.assign({}, env.props),
  };

  const ScriptApp = {
    getProjectTriggers: () => env.triggers.slice(),
    deleteTrigger: t => { env.triggers = env.triggers.filter(x => x !== t); },
    newTrigger: fn => {
      const spec = { fn, minutes: null };
      const b = {
        timeBased: () => b,
        everyMinutes: n => { spec.minutes = n; return b; },
        create: () => {
          const t = { getHandlerFunction: () => fn, spec };
          env.triggers.push(t);
          return t;
        },
      };
      return b;
    },
  };

  const response = (code, obj) => ({
    getResponseCode: () => code,
    getContentText: () => (typeof obj === "string" ? obj : JSON.stringify(obj)),
  });

  const UrlFetchApp = {
    fetch: (url, o = {}) => {
      env.fetches.push({ url, o });
      if (!env.python.reachable) throw new Error("DNS error: tunnel offline");
      const p = url.replace(/\?.*$/, "");
      if (p.endsWith("/status")) {
        const tok = decodeURIComponent((url.match(/token=([^&]+)/) || [])[1] || "");
        if (tok !== "DOPE_TOKEN_123") return response(403, { error: "invalid token" });
        return response(200, env.python);
      }
      if (p.endsWith("/run-rows")) {
        const body = JSON.parse(o.payload);
        env.runRowsCalls = (env.runRowsCalls || []).concat([body.rows]);
        if (env.python.busy) return response(429, { error: "runner busy" });
        if (env.onRunRows) env.onRunRows(body.rows);
        if (env.runRowsThrows) throw new Error(env.runRowsThrows);
        return response(200, { ok: body.rows.length, fail: 0, total: body.rows.length });
      }
      return response(404, { error: "not found" });
    },
  };

  const DriveApp = {
    getFolderById: () => ({ getFiles: () => iterator(env.files.slice()) }),
    getFileById: id => {
      const f = env.files.find(x => x.id === id);
      if (!f) throw new Error("File not found");
      return f;
    },
  };

  const Utilities = {
    DigestAlgorithm: { MD5: "md5" },
    Charset: { UTF_8: "utf8" },
    computeDigest: (alg, text) => Array.from(crypto.createHash("md5").update(text, "utf8").digest()).map(v => (v > 127 ? v - 256 : v)),
    newBlob: (bytes, mime, name) => ({ getBytes: () => bytes, getContentType: () => mime, getName: () => name }),
    sleep: () => {},
    formatDate: (d) => d.toISOString().slice(11, 19),
  };

  const LockService = {
    getScriptLock: () => ({
      tryLock: () => env.lockFree,
      releaseLock: () => {},
    }),
  };

  const HtmlService = {
    createHtmlOutput: html => ({ html, setTitle() { return this; }, setWidth() { return this; }, setHeight() { return this; } }),
  };

  const context = {
    SpreadsheetApp, PropertiesService: { getScriptProperties: () => props }, ScriptApp, UrlFetchApp, DriveApp,
    Utilities, LockService, HtmlService, Session: { getScriptTimeZone: () => "UTC" },
    Logger: { log: () => {} }, console,
  };
  vm.createContext(context);
  for (const f of ["Code.gs", "AutoRetry.gs"]) {
    vm.runInContext(fs.readFileSync(path.join(ROOT, f), "utf8"), context, { filename: f });
  }
  // deterministic clock; each processed insert can cost simulated time
  context.autoRetryNow_ = () => env.now;
  const realInsert = env.sheet.insertImage.bind(env.sheet);
  env.sheet.insertImage = (src, col, row) => { env.now += env.timePerInsertMs; return realInsert(src, col, row); };
  env.ctx = context;
  env.run = code => vm.runInContext(code, context);
  env.state = () => (env.props.YPU_AUTO_RETRY_STATE ? JSON.parse(env.props.YPU_AUTO_RETRY_STATE) : null);
  env.status = () => env.sheet.cell(1, 1).text;
  env.minute = (n = 1) => { env.now += 60000 * n; };
  // configure runner like the real Sheet (ngrok base URL)
  env.props.YPU_RUNNER_URL = "https://abc.ngrok.app/run";
  env.props.YPU_RUNNER_TOKEN = "DOPE_TOKEN_123";
  if (opts.header !== false) {
    env.sheet.set(2, 2, { text: "Link 1" });
    env.sheet.set(2, 5, { text: "images" });
  }
  return env;
}

/* Yupoo row: link in B with album key; Drive file "<key>.jpg" makes it insertable. */
function yupooRow(env, row, key, col = 2) {
  env.sheet.link(row, col, `https://ggrrwf1.x.yupoo.com/albums/${key}?uid=1&isSubCate=false`, `https://ggrrwf1.x.yupoo.com/albums/${key}?uid=1`);
}

module.exports = { createEnv, yupooRow, jpegBytes };
