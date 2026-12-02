import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import vm from "node:vm";

function loadAppContext() {
  const html = fs.readFileSync(path.resolve("app/ui/index.html"), "utf8");
  const js = fs.readFileSync(path.resolve("app/ui/app.js"), "utf8");
  assert.ok(html.includes('data-act="trash-restore-all"'));
  assert.ok(html.includes('data-act="trash-purge-all"'));
  return { html, js };
}

test("R6/R7/R8 UI contracts are wired in index.html and app.js", () => {
  const { js } = loadAppContext();

  // R6: conn-toggle busy label differentiates 连接中… vs 断开中…
  assert.ok(js.includes('button.dataset.on === "true" ? "断开中…" : "连接中…"'));
  assert.ok(js.includes('"summary-models": "识别中…"'));
  assert.ok(js.includes('"summary-test": "测试中…"'));
  assert.ok(js.includes('"settings-save": "保存中…"'));
  assert.ok(js.includes('"clear-secret": "清除中…"'));

  // R7: streamingScan + incremental merge + single batch confirm + select-visible skip disabled
  assert.ok(js.includes("const streamingScan ="));
  assert.ok(js.includes("mergeScanCandidates"));
  assert.ok(js.includes('post("/imports/bilibili/scans/confirm"'));
  assert.ok(js.includes("item.selectable !== false && (!state.onlyNew || item.duplicate_status === \"new\")"));

  // R8: trash-restore-all and trash-purge-all handlers and busy states
  assert.ok(js.includes('case "trash-restore-all":'));
  assert.ok(js.includes('case "trash-purge-all":'));
  assert.ok(js.includes('post("/trash/restore-all", {})'));
  assert.ok(js.includes('post("/trash/purge-all", {})'));
  assert.ok(js.includes('S.trashBusyAction === "restore" ? "恢复中…" : "全部恢复"'));
  assert.ok(js.includes('S.trashBusyAction === "purge" ? "删除中…" : "全部删除"'));

  // R10: 6-column CSS grid, embedding retry action, and ask index backfill status
  const css = fs.readFileSync(path.resolve("app/ui/style.css"), "utf8");
  assert.ok(css.includes(".job-stages__marks { display: grid; grid-template-columns: repeat(6, minmax(0, 1fr))"));
  assert.ok(css.includes(".job-stage-labels { display: grid; grid-template-columns: repeat(6, minmax(0, 1fr))"));
  assert.ok(js.includes('case "job-embedding-retry":'));
  assert.ok(js.includes('api("/ask/index/status")'));

  // Syntax-check via vm.Script
  new vm.Script(js, { filename: "app.js" });
});
