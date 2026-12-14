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

test("R8 unknown import reconciliation fetches the single job by id", async () => {
  const { js } = loadAppContext();
  const lockStart = js.indexOf("  function lockAccountImportCandidateRow(");
  const lockEnd = js.indexOf("\n  function renderAccountImport()", lockStart);
  const start = js.indexOf("  async function reconcileBilibiliUnknown(");
  const end = js.indexOf("\n  async function continueAccountImport(", start);
  assert.ok(lockStart >= 0 && lockEnd > lockStart && start >= 0 && end > start);
  const requests = [];
  const state = { source: "favorite", selected: new Set(["candidate-1"]), candidateNodeById: new Map() };
  const sourceItem = { candidate_id: "candidate-1" };
  const item = {
    candidateId: "candidate-1",
    status: "unknown",
    uncertainJobId: "job-123",
    url: "https://example.test/source",
    sourceItem,
  };
  const batch = { state, items: [item], created: 0, reason: "", phase: "processing", failures: [] };
  const context = {
    S: { accountImportBatches: new Map([["source", batch]]) },
    accountImportCandidateKey: (_state, candidate) => candidate.candidate_id || candidate.id || candidate.url || "",
    api: async (path) => {
      requests.push(path);
      return { id: "job-123", source_url: item.url };
    },
    renderAccountImportProgress() {},
    syncJobsAfterMutation: async () => {},
    encodeURIComponent,
    String,
  };
  vm.createContext(context);
  vm.runInContext(`${js.slice(lockStart, lockEnd)}\n${js.slice(start, end)}`, context);
  await context.reconcileBilibiliUnknown("source", "candidate-1");
  assert.deepEqual(requests, ["/jobs/job-123"]);
  assert.equal(item.status, "queued");
  assert.equal(batch.created, 1);
  assert.equal(sourceItem.selectable, false);
  assert.equal(state.selected.has("candidate-1"), false);
});
