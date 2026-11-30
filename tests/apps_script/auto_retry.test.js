"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { createEnv, yupooRow } = require("./gas_sim");

/* Sheet like the user's: header row 2, Yupoo links from row 3. */
function setup(n = 5, opts) {
  const env = createEnv(opts);
  for (let i = 0; i < n; i++) yupooRow(env, 3 + i, 264518200 + i);
  return env;
}
const key = i => String(264518200 + i);
const upload = (env, i) => env.addDriveFile(key(i) + ".jpg");
const tick = env => env.run("autoRetryTick()");
const start = env => env.run("autoRetryStart()");
function nextTick(env) { env.minute(); env.triggerMode = true; return tick(env); }

/* ------------------------------------------------------------ menu + trigger */
test("menu has Auto Retry, status and stop items, old retry kept", () => {
  const env = setup(0);
  const items = [];
  env.ctx.SpreadsheetApp.getUi = () => ({
    createMenu: () => { const m = { addItem: (l, f) => { items.push([l, f]); return m; }, addSeparator: () => m, addToUi: () => {} }; return m; },
    alert: () => "OK",
  });
  env.run("onOpen()");
  const fns = items.map(x => x[1]);
  for (const f of ["autoRetryStart", "autoRetryShowStatus", "autoRetryStop", "retryAllFailed", "updateSelectedRowsNow"]) {
    assert.ok(fns.includes(f), f);
    assert.equal(typeof env.ctx[f], "function", f + " defined");
  }
});

test("start: one 1-minute trigger, first round runs immediately, sidebar opened", () => {
  const env = setup(3);
  upload(env, 0);
  start(env);
  assert.equal(env.triggers.length, 1);
  assert.equal(env.triggers[0].spec.fn, "autoRetryTick");
  assert.equal(env.triggers[0].spec.minutes, 1);
  assert.ok(env.sheet.hasImage(3, 5), "row 3 inserted in the first round");
  assert.equal(env.sidebars.length, 1);
  assert.match(env.status(), /AUTO RETRY ĐANG CHẠY/);
});

test("start twice does not create a second trigger", () => {
  const env = setup(2);
  start(env);
  start(env);
  assert.equal(env.triggers.length, 1);
  assert.ok(env.toasts.some(t => /đang chạy rồi/.test(t.msg)));
});

test("stop deletes the trigger and writes the stopped status", () => {
  const env = setup(2);
  start(env);
  env.run("autoRetryStop()");
  assert.equal(env.triggers.length, 0);
  assert.equal(env.state().active, false);
  assert.match(env.status(), /đã dừng thủ công/);
  // a late trigger run does nothing
  env.triggerMode = true;
  assert.equal(tick(env), "inactive");
});

/* ------------------------------------------------------------ the user's workflow */
test("python still downloading: insert what exists, keep going, show python progress", () => {
  const env = setup(5);
  env.python = { reachable: true, running: true, busy: true, done: 2, total: 5, current_row: 5 };
  upload(env, 0); upload(env, 1);
  start(env);
  assert.ok(env.sheet.hasImage(3, 5) && env.sheet.hasImage(4, 5));
  assert.ok(!env.sheet.hasImage(5, 5));
  const s = env.state();
  assert.equal(s.active, true);
  assert.equal(s.missing, 3);
  assert.equal(s.phase, "waiting_python");
  assert.match(env.status(), /đang tải 2\/5 \(dòng 5\)/);
  assert.match(env.status(), /còn thiếu 3 dòng/);
  assert.equal(env.runRowsCalls, undefined, "never calls /run-rows while python is busy");
});

test("rounds follow python until everything is filled, then DONE and trigger removed", () => {
  const env = setup(4);
  env.python = { reachable: true, running: true, busy: true, done: 1, total: 4 };
  upload(env, 0);
  start(env);
  upload(env, 1); env.python.done = 2;
  assert.equal(nextTick(env), "waiting_python");
  upload(env, 2); upload(env, 3); env.python = { reachable: true, running: false, busy: false, done: 4, total: 4 };
  assert.equal(nextTick(env), "done");
  for (let r = 3; r <= 6; r++) assert.ok(env.sheet.hasImage(r, 5), "row " + r);
  assert.equal(env.triggers.length, 0);
  assert.match(env.status(), /✅ AUTO RETRY XONG .* đã chèn 4 ảnh/);
});

test("python finished with gaps: sends missing rows to /run-rows once, python fixes them -> DONE", () => {
  const env = setup(3);
  upload(env, 0);
  env.onRunRows = rows => { rows.forEach(r => upload(env, r - 3)); };
  start(env);   // python idle, rows 4,5 missing, nothing new inserted? row 3 inserted (fixed>0) -> continue
  assert.equal(env.state().phase, "inserting");
  assert.equal(nextTick(env), "sent_python");
  assert.deepEqual(env.runRowsCalls, [[4, 5]]);
  assert.equal(nextTick(env), "done");
  assert.ok(env.sheet.hasImage(4, 5) && env.sheet.hasImage(5, 5));
});

test("python finished and cannot fix: stop after idle rounds, list the rows", () => {
  const env = setup(3);
  upload(env, 0);
  start(env);
  assert.equal(nextTick(env), "sent_python");
  assert.equal(nextTick(env), "idle_wait");
  assert.equal(nextTick(env), "stuck");
  assert.equal(env.triggers.length, 0);
  assert.equal(env.state().active, false);
  assert.match(env.status(), /⚠️ AUTO RETRY DỪNG .* còn 2 dòng không lấy được ảnh: 4, 5/);
  assert.equal(env.runRowsCalls.length, 1, "python asked only once");
});

test("/run-rows timing out counts as sent; python busy next round keeps the loop alive", () => {
  const env = setup(2);
  env.runRowsThrows = "Timeout: request took too long";
  start(env);
  assert.equal(env.state().phase, "sent_python");
  assert.match(env.state().lastError, /Timeout/);
  env.python = { reachable: true, running: true, busy: true, done: 0, total: 2 };
  assert.equal(nextTick(env), "waiting_python");
  upload(env, 0); upload(env, 1); env.python.busy = false; env.python.running = false;
  assert.equal(nextTick(env), "done");
});

test("drive sync delay: file appears after python finished -> idle round then inserted", () => {
  const env = setup(1);
  env.runRowsThrows = null;
  start(env);                    // nothing yet -> sends to python
  assert.equal(env.state().phase, "sent_python");
  assert.equal(nextTick(env), "idle_wait");
  upload(env, 0);               // Drive listing caught up
  assert.equal(nextTick(env), "done");
});

test("runner unreachable: still inserts from Drive, then stops with connection note", () => {
  const env = setup(2);
  env.python.reachable = false;
  upload(env, 0);
  start(env);
  assert.ok(env.sheet.hasImage(3, 5));
  assert.match(env.status(), /không kết nối được/);
  assert.equal(nextTick(env), "idle_wait");
  assert.equal(nextTick(env), "stuck");
  assert.match(env.status(), /Python không kết nối được/);
});

test("wrong token on /status is reported, not crashing", () => {
  const env = setup(1);
  env.props.YPU_RUNNER_TOKEN = "WRONG";
  start(env);
  assert.match(env.status(), /HTTP 403/);
});

/* ------------------------------------------------------------ correctness details */
test("rows that already have images are not touched (OK log kept)", () => {
  const env = setup(2);
  env.sheet.insertImage("old", 5, 3);
  env.sheet.set(3, 6, { text: "✅ OK (key: x)" });
  upload(env, 1);
  start(env);
  assert.equal(env.sheet.cell(3, 6).text, "✅ OK (key: x)");
  assert.equal(env.sheet.inserts.filter(i => i.row === 3).length, 1);
  assert.equal(nextTick(env) === "done" || env.state().result === "done", true);
});

test("header row and text-without-link rows are ignored", () => {
  const env = setup(0);
  env.sheet.set(3, 2, { text: "no link here" });
  yupooRow(env, 4, 1);
  env.addDriveFile("1.jpg");
  start(env);
  assert.equal(env.state().result, "done");
  assert.equal(env.sheet.cell(2, 6).text, "", "header log untouched");
  assert.equal(env.sheet.cell(3, 6).text, "");
});

test("hyperlink formula and plain-text URLs are detected", () => {
  const env = setup(0);
  env.sheet.set(3, 2, { text: "album", formula: '=HYPERLINK("https://a.x.yupoo.com/albums/777?uid=1","album")' });
  env.sheet.set(4, 2, { text: "see https://a.x.yupoo.com/albums/888?uid=1" });
  env.addDriveFile("777.jpg"); env.addDriveFile("888.jpg");
  start(env);
  assert.ok(env.sheet.hasImage(3, 5) && env.sheet.hasImage(4, 5));
});

test("link 2 column: only the missing image column is filled, link-1 log kept", () => {
  const env = setup(1);
  upload(env, 0);
  env.sheet.insertImage("old", 5, 3);
  env.sheet.set(3, 6, { text: "✅ OK" });
  env.sheet.link(3, 7, "https://b.x.yupoo.com/albums/555?uid=1");
  env.addDriveFile("555.jpg");
  start(env);
  assert.ok(env.sheet.hasImage(3, 8));
  assert.equal(env.sheet.cell(3, 6).text, "✅ OK");
  assert.match(env.sheet.cell(3, 9).text, /OK \(key: 555/);
});

test("store links are inserted by URL without Drive", () => {
  const env = setup(0);
  env.sheet.link(3, 2, "https://dopekicksworld.com/products/x");
  start(env);
  assert.ok(env.sheet.hasImage(3, 5));
  assert.equal(env.state().result, "done");
});

test("Sheets refuses the image (needs export): not sent to python, reported", () => {
  const env = setup(2);
  upload(env, 0); upload(env, 1);
  env.insertFails = row => row === 4;
  start(env);
  assert.equal(nextTick(env), "idle_wait");
  assert.equal(nextTick(env), "stuck");
  assert.equal(env.runRowsCalls, undefined);
  assert.match(env.status(), /cần Export\/kiểm tra link: 4/);
});

test("small/broken Drive image is fixable by python and retried", () => {
  const env = setup(1);
  env.addDriveFile(key(0) + ".jpg", 50, 50);         // too small -> bad_image
  env.onRunRows = () => { env.files = []; upload(env, 0); };
  start(env);
  assert.equal(env.state().phase, "sent_python");
  assert.equal(nextTick(env), "done");
});

test("failed-rows list is kept in sync", () => {
  const env = setup(2);
  upload(env, 0);
  start(env);
  assert.deepEqual(JSON.parse(env.props.YPU_FAILED_ROWS), [4]);
  upload(env, 1);
  nextTick(env);
  assert.deepEqual(JSON.parse(env.props.YPU_FAILED_ROWS), []);
});

/* ------------------------------------------------------------ limits + safety */
test("time budget: long rounds stop early and continue next round (not idle)", () => {
  const env = setup(10);
  for (let i = 0; i < 10; i++) upload(env, i);
  env.timePerInsertMs = 60000;   // each insert "takes" 1 min -> only ~5 per round
  start(env);
  const s = env.state();
  assert.equal(s.active, true);
  assert.ok(s.missing > 0 && s.missing < 10);
  assert.equal(s.idleRounds, 0);
  let guard = 0;
  while (env.state().active && guard++ < 10) nextTick(env);
  assert.equal(env.state().result, "done");
  for (let r = 3; r <= 12; r++) assert.ok(env.sheet.hasImage(r, 5));
});

test("overlapping trigger run is skipped by the lock", () => {
  const env = setup(1);
  start(env);
  env.lockFree = false;
  assert.equal(nextTick(env), "locked");
});

test("stop pressed during a round: the round exits and does not re-activate", () => {
  const env = setup(60);
  for (let i = 0; i < 60; i++) upload(env, i);
  start(env);                              // finished in first round anyway -> restart scenario
  const env2 = setup(60);
  for (let i = 0; i < 60; i++) upload(env2, i);
  env2.props.YPU_AUTO_RETRY_STATE = JSON.stringify({ active: true, sheetId: 111, sheetName: "Sheet1", startedAt: env2.now, round: 0, idleRounds: 0, pythonRetries: 0, fixedTotal: 0 });
  let n = 0;
  const realInsert = env2.sheet.insertImage;
  env2.sheet.insertImage = (s, c, r) => {
    if (++n === 30) { const st = env2.state(); st.active = false; st.result = "stopped"; env2.props.YPU_AUTO_RETRY_STATE = JSON.stringify(st); }
    return realInsert(s, c, r);
  };
  env2.triggerMode = true;
  assert.equal(tick(env2), "stopped");
  assert.equal(env2.state().active, false);
  assert.ok(n < 60, "stopped before finishing all rows");
});

test("safety: stops after max hours", () => {
  const env = setup(1);
  env.python.busy = true;
  start(env);
  env.minute(6 * 60 + 1);
  env.triggerMode = true;
  assert.equal(tick(env), "timeout");
  assert.equal(env.triggers.length, 0);
});

test("sheet deleted while running -> error, trigger removed", () => {
  const env = setup(1);
  env.python.busy = true;
  start(env);
  env.sheets = [];
  assert.equal(nextTick(env), "error");
  assert.equal(env.triggers.length, 0);
});

test("trigger rounds never touch the UI (no dialogs in background)", () => {
  const env = setup(3);
  env.python = { reachable: true, running: true, busy: true, done: 0, total: 3 };
  start(env);
  env.alerts = [];
  for (let i = 0; i < 3; i++) { upload(env, i); env.python.done++; nextTick(env); }
  env.python.busy = false; nextTick(env);
  assert.deepEqual(env.alerts, []);
  assert.equal(env.state().result, "done");
});

test("status API for the sidebar", () => {
  const env = setup(2);
  let s = env.run("getAutoRetryStatus()");
  assert.equal(s.level, "idle");
  env.python = { reachable: true, running: true, busy: true, done: 1, total: 2 };
  start(env);
  s = env.run("getAutoRetryStatus()");
  assert.equal(s.level, "running");
  assert.match(s.text, /lượt 1/);
  assert.equal(s.state.python.total, 2);
  assert.match(env.sidebars[0].html, /setInterval\(load,5000\)/);
  assert.match(env.sidebars[0].html, /autoRetryStop/);
});

test("status texts for every outcome", () => {
  const env = setup(0);
  const T = st => env.ctx.autoRetryStatusText_(Object.assign({ fixedTotal: 3, missing: 2, missingRows: [4, 5], updatedAt: env.now, finishedAt: env.now }, st));
  assert.match(T({ active: true, round: 2, phase: "idle_wait", idleRounds: 1, python: { reachable: true, busy: false } }), /kiểm tra lần cuối \(1\/2\).*Python: đã xong/);
  assert.match(T({ active: false, result: "done" }), /✅/);
  assert.match(T({ active: false, result: "stuck", permanentRows: [] }), /⚠️.*4, 5/);
  assert.match(T({ active: false, result: "timeout" }), /quá 6 giờ/);
  assert.match(T({ active: false, result: "stopped" }), /⏹/);
  assert.match(T({ active: false, result: "error", lastError: "boom" }), /❌.*boom/);
  const many = Array.from({ length: 20 }, (_, i) => i + 3);
  assert.match(env.ctx.autoRetryRowsText_(many), /…\(\+5\)/);
});

test("old retryAllFailed and other functions still load and work", () => {
  const env = setup(1);
  assert.equal(typeof env.ctx.retryAllFailed, "function");
  assert.equal(env.ctx.md5Text_("abc"), "900150983cd24fb0d6963f7d28e17f72");
  assert.equal(env.ctx.parseKeyFromYupoo_("https://a.x.yupoo.com/albums/264518247?uid=1"), "264518247");
});
