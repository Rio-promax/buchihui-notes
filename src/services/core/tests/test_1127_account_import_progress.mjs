import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import vm from "node:vm";

const source = await readFile(new URL("../app/ui/app.js", import.meta.url), "utf8");
const itemLabels = source.slice(
  source.indexOf("  const accountImportItemLabels ="),
  source.indexOf("  const accountScanPath =")
);
const snapshotter = source.slice(
  source.indexOf("  function snapshotAccountImportItems("),
  source.indexOf("  function renderAccountImport(")
);
const accountImportTierSource = source.slice(
  source.indexOf("  function accountImportTier("),
  source.indexOf("  function randomDelay(")
);

function functionSource(startMarker, endMarker) {
  const start = source.indexOf(startMarker);
  const end = source.indexOf(endMarker, start);
  assert.notEqual(start, -1, `missing ${startMarker}`);
  assert.notEqual(end, -1, `missing ${endMarker}`);
  const snippet = source.slice(start, end);
  if (!startMarker.includes("continueAccountImport")) return snippet;
  const lockStart = source.indexOf("  function lockAccountImportCandidateRow(");
  const lockEnd = source.indexOf("\n  function renderAccountImport(", lockStart);
  assert.ok(lockStart >= 0 && lockEnd > lockStart, "candidate row lock helper must remain explicit");
  return `${source.slice(lockStart, lockEnd)}\n${snippet}`;
}

function progressHarness(batch, state) {
  const button = {
    hidden: true,
    firstElementChild: { textContent: "" },
    lastElementChild: { innerHTML: "" },
    dataset: {},
    classList: { toggle() {} },
    style: { setProperty() {} },
  };
  const count = { textContent: "" };
  const nodes = {
    "#account-import-count [data-xhs-elapsed]": null,
    "#account-import-progress": button,
    "#account-import-progress-dialog": { hidden: true },
    "#account-import-count": count,
  };
  const context = {
    S: { accountImport: state, accountImportBatches: new Map([[state.source, batch]]) },
    $: (selector) => nodes[selector] || null,
    elapsedLabel: () => "00:10",
    esc: (value) => String(value ?? ""),
  };
  const render = functionSource(
    "  function renderAccountImportProgress() {",
    "  async function importXhsCandidate("
  );
  vm.runInNewContext(`(() => { ${render}; renderAccountImportProgress(); })()`, context);
  return { button, count };
}

test("filters only XHS candidates by recognized type and combines the new-only filter", () => {
  const candidates = [
    { type: "video", duplicate_status: "new" },
    { type: "normal", duplicate_status: "new" },
    { type: "normal", duplicate_status: "summarized" },
    { type: null, duplicate_status: "new" },
  ];
  const filter = vm.runInNewContext(`${functionSource("  function visibleAccountImportCandidates(", "  function renderAccountImport(")}\nvisibleAccountImportCandidates`);
  const state = { source: "xiaohongshu", step: "candidates", candidates };
  assert.deepEqual(filter(state), candidates);
  assert.deepEqual(filter({ ...state, contentType: "video" }), [candidates[0]]);
  assert.deepEqual(filter({ ...state, contentType: "normal" }), candidates.slice(1, 3));
  assert.deepEqual(filter({ ...state, contentType: "normal", onlyNew: true }), [candidates[1]]);
  assert.deepEqual(filter({ ...state, source: "favorite", contentType: "video" }), candidates);
  assert.deepEqual(filter({ ...state, step: "scanning", contentType: "video", onlyNew: true }), candidates);
});

test("XHS import submits only visible selected candidates", async () => {
  const candidates = [
    { id: "video", type: "video", duplicate_status: "new" },
    { id: "article", type: "normal", duplicate_status: "new" },
    { id: "imported", type: "video", duplicate_status: "summarized" },
  ];
  const state = {
    source: "xiaohongshu", step: "candidates", candidates,
    selected: new Set(candidates.map((item) => item.id)), contentType: "video", onlyNew: true,
  };
  const submitted = [];
  const submit = functionSource("  async function submitAccountImport() {", "  async function continueAccountImport(");
  await vm.runInNewContext(`(async () => { ${snapshotter}; ${accountImportTierSource}; ${submit}; await submitAccountImport(); })()`, {
    S: { accountImport: state, accountImportBatches: new Map() },
    performance, xhsOperationId: () => "test", accountImportCandidateKey: (_state, item) => item.id,
    async requestImportSettings() { return { summary_style: "default", strength: "quick", extra_instruction: "", vision_enabled: false }; },
    trackUsage() {}, traceXhsFavorites() {}, syncXhsTaskStatus() {}, setInterval() {},
    renderAccountImport() {}, renderAccountImportProgress() {},
    async continueAccountImport(batch) {
      for (const item of batch.items) submitted.push(item.id);
    },
  });
  assert.deepEqual(submitted, ["video"]);
});

test("account import requires a fresh confirmation after a selected link changes", async () => {
  const candidate = { candidate_id: "video:BV1", selectable: true, title: "视频一", url: "https://www.bilibili.com/video/BV1" };
  const state = { source: "favorite", step: "candidates", candidates: [candidate], selected: new Set([candidate.candidate_id]), scanId: "scan-1", submitting: false };
  const S = { accountImport: state, accountImportBatches: new Map(), route: "intake" };
  let resolveSettings;
  const settingsPrompt = new Promise((resolve) => { resolveSettings = resolve; });
  const toasts = [];
  let postCalled = false;
  const submit = functionSource("  async function submitAccountImport() {", "  async function continueAccountImport(");
  const pending = vm.runInNewContext(`(async () => { ${snapshotter}; ${accountImportTierSource}; ${submit}; await submitAccountImport(); })()`, {
    S, performance, xhsOperationId: () => "test-op", accountImportCandidateKey: (_state, item) => item.candidate_id,
    requestImportSettings: () => settingsPrompt,
    renderAccountImport() {}, renderAccountImportProgress() {}, trackUsage() {}, toast: (message) => toasts.push(message),
    async post() { postCalled = true; return {}; }, async syncJobsAfterMutation() {}, closeAccountImport() {},
  });

  candidate.url = "https://www.bilibili.com/video/CHANGED";
  resolveSettings({ summary_style: "default", strength: "standard", extra_instruction: "", vision_enabled: false });
  await pending;

  assert.equal(postCalled, false);
  assert.match(toasts.join(" "), /链接已更改，请重新确认/);
  assert.equal(state.confirming, false);
});

test("quick list hides time only for articles and retains normal video time", () => {
  const duration = functionSource("  function fmtDuration(", "  function fmtDate(");
  const item = functionSource("  function quickItemHtml(", "  function renderQuickList(");
  const render = vm.runInNewContext(`${duration}\n${item}\nquickItemHtml`, {
    thumbImg: () => "", esc: String, categoryOf: () => "分类",
  });
  assert.doesNotMatch(render({ kind: "article", duration_seconds: 0 }), /00:00/);
  assert.doesNotMatch(render({ kind: "article", duration_seconds: 95 }), /01:35/);
  assert.match(render({ kind: "video", duration_seconds: 95 }), /01:35/);
  assert.doesNotMatch(render({ kind: "video", duration_seconds: 0 }), /00:00/);
});

test("library covers keep video duration and suppress it for articles", () => {
  const duration = functionSource("  function fmtDuration(", "  function fmtDate(");
  const cover = functionSource("  function coverHtml(", "  /* C8：");
  const render = vm.runInNewContext(`${duration}\n${cover}\ncoverHtml`, {
    placeholderThumb: () => "", platformBadgeHtml: () => "",
  });
  assert.doesNotMatch(render({ kind: "article", duration_seconds: 0 }, true), /duration-badge/);
  assert.doesNotMatch(render({ kind: "article", duration_seconds: 95 }, true), /duration-badge/);
  assert.match(render({ kind: "video", duration_seconds: 95 }, true), /duration-badge">01:35/);
  assert.doesNotMatch(render({ kind: "video", duration_seconds: 95 }, false), /duration-badge/);
});

test("renders a Bilibili-only import batch without reading an XHS task", () => {
  const state = { source: "favorite", title: "B站收藏", submitting: true };
  const batch = {
    state, phase: "importing", processed: 2, total: 4, current: "当前视频",
    created: 2, reused: 0, failures: [], startedAt: Date.now(),
  };

  const { button, count } = progressHarness(batch, state);

  assert.equal(button.hidden, false);
  assert.match(button.firstElementChild.textContent, /导入中 2 \/ 4/);
  assert.match(button.firstElementChild.textContent, /当前视频/);
  assert.equal(count.textContent, "导入中 2 / 4");
});

test("uses processed counts while paused and successful counts in terminal states", () => {
  const state = { source: "favorite", title: "B站收藏", submitting: false };
  const makeBatch = (phase) => ({
    source: "favorite", state, phase, processed: 3, total: 4,
    created: 1, reused: 1, failures: [], items: [],
  });
  for (const phase of ["paused", "needs_verification", "platform_limit"]) {
    const { button } = progressHarness(makeBatch(phase), state);
    assert.match(button.lastElementChild.innerHTML, /3\/4/, `${phase} should show processed/total`);
  }
  for (const phase of ["failed", "completed"]) {
    const { button } = progressHarness(makeBatch(phase), state);
    assert.match(button.lastElementChild.innerHTML, /2\/4/, `${phase} should show queued+existing/total`);
    assert.match(button.lastElementChild.innerHTML, phase === "completed" ? /✓/ : /!/);
  }
});

test("clears submitting and retains a terminal batch after a progress exception", async () => {
  const item = { candidate_id: "video:BV1", selectable: true, title: "视频一" };
  const state = {
    source: "favorite", title: "B站收藏", candidates: [item],
    selected: new Set([item.candidate_id]), onlyNew: false, scanId: "scan-1",
    submitting: false,
  };
  const batches = new Map();
  const S = { accountImport: state, accountImportBatches: batches, route: "intake" };
  const toasts = [];
  const context = {
    S,
    performance: { now: () => 100 },
    accountImportCandidateKey: (_state, candidate) => candidate.candidate_id,
    renderAccountImport() {},
    renderAccountImportProgress() {
      throw new Error("progress render failed");
    },
    trackUsage() {},
    async requestImportSettings() { return { summary_style: "default", strength: "quick", extra_instruction: "", vision_enabled: false }; },
    async post() { throw new Error("POST must not be reached"); },
    xhsOperationId: () => "test-op",
    async syncJobsAfterMutation() {},
    closeAccountImport() {},
    toast(message) { toasts.push(message); },
    elapsedLabel: () => "00:10",
    esc: (value) => String(value ?? ""),
  };
  const submit = functionSource(
    "  async function submitAccountImport() {",
    "  async function continueAccountImport("
  );

  await vm.runInNewContext(`(async () => { ${snapshotter}; ${submit}; await submitAccountImport(); })()`, context);

  const batch = batches.get("favorite");
  assert.equal(state.submitting, false);
  assert.equal(batch.phase, "failed");
  assert.equal(batch.reason, "progress render failed");
  assert.match(toasts.join(" "), /progress render failed/);
});

async function submitBilibiliResponse(response, options = {}) {
  const candidates = options.candidates || [{
    candidate_id: "video:BV1", selectable: true, title: "原始标题",
    url: "https://www.bilibili.com/video/BV1",
  }];
  const candidate = candidates[0];
  const state = {
    source: "favorite", title: "B站收藏", candidates,
    selected: new Set(candidates.map((item) => item.candidate_id)), onlyNew: false, scanId: "scan-1",
    submitting: false,
  };
  const S = { accountImport: state, accountImportBatches: new Map(), route: "intake" };
  const postCalls = [];
  const submissionIds = [];
  const importSettings = options.importSettings || {
    summary_style: "default", strength: "quick", extra_instruction: "", vision_enabled: false,
  };
  const button = {
    hidden: true,
    firstElementChild: { textContent: "" },
    lastElementChild: { innerHTML: "" },
    dataset: {},
    classList: { toggle() {} },
    style: { setProperty() {} },
  };
  const count = { textContent: "" };
  const body = { innerHTML: "" };
  const nodes = {
    "#account-import-count [data-xhs-elapsed]": null,
    "#account-import-progress": button,
    "#account-import-progress-dialog": { hidden: false },
    "#account-import-count": count,
    "#account-import-progress-body": body,
  };
  const context = {
    S,
    $: (selector) => nodes[selector] || null,
    setTimeout: () => 1,
    clearTimeout() {},
    performance: { now: () => 100 },
    accountImportCandidateKey: (_state, item) => item.candidate_id,
    renderAccountImport() {},
    trackUsage() {},
    async post(_path, payload) {
      postCalls.push(payload.candidate_ids[0]);
      submissionIds.push(payload.submission_item_id);
      if (options.post) return options.post(payload, { S, state, candidates, postCalls });
      assert.equal(payload.candidate_ids.join(","), candidates.at(-1).candidate_id);
      candidate.title = "刷新后的标题";
      candidate.url = "https://www.bilibili.com/video/NEW";
      return response;
    },
    async requestImportSettings() { return { ...importSettings }; },
    xhsOperationId: (() => { let sequence = 0; return () => `test-op-${++sequence}`; })(),
    async syncJobsAfterMutation() {},
    closeAccountImport() {},
    toast() {},
    elapsedLabel: () => "00:10",
    esc: (value) => String(value ?? ""),
  };
  const render = functionSource(
    "  function renderAccountImportProgress() {",
    "  async function importXhsCandidate("
  );
  const submit = functionSource(
    "  async function submitAccountImport() {",
    "  async function continueAccountImport("
  );

  const retryRun = options.retryAfterFirstRun
    ? 'const batch = S.accountImportBatches.get("favorite"); batch.retryRequested = true; await submitAccountImport();'
      + (options.resumeAfterPause ? ' if (["paused", "needs_login", "needs_verification", "platform_limit"].includes(batch.phase)) await submitAccountImport();' : "")
    : "";
  await vm.runInNewContext(`(async () => { ${itemLabels}; ${snapshotter}; ${accountImportTierSource}; ${render}; ${submit}; await submitAccountImport(); ${retryRun} })()`, context);
  return { candidate, candidates, state, S, body, button, postCalls, submissionIds, importSettings };
}

test("keeps the submitted title and URL and labels an accepted job as queued", async () => {
  const { candidate, body, S } = await submitBilibiliResponse({
    accepted: [{ job: { id: "job-1", state: "queued" }, reused: false }],
    skipped: [], failed: [],
  });

  assert.equal(candidate.duplicate_status, "queued");
  assert.equal(S.accountImportBatches.get("favorite").items[0].status, "queued");
  assert.match(body.innerHTML, /原始标题/);
  assert.match(body.innerHTML, /https:\/\/www\.bilibili\.com\/video\/BV1/);
  assert.match(body.innerHTML, /已入队/);
  assert.doesNotMatch(body.innerHTML, /已导入/);
});

test("submits Bilibili candidates one at a time with one frozen settings snapshot and unique keys", async () => {
  const candidates = [
    { candidate_id: "video:BV1", selectable: true, title: "视频一", url: "https://www.bilibili.com/video/BV1" },
    { candidate_id: "video:BV2", selectable: true, title: "视频二", url: "https://www.bilibili.com/video/BV2" },
  ];
  const settings = { summary_style: "custom", strength: "deep", extra_instruction: "保留论据", vision_enabled: true };
  const { S, postCalls, submissionIds } = await submitBilibiliResponse(null, {
    candidates,
    importSettings: settings,
    post: async (payload) => ({
      accepted: [{ job: { id: `job-${payload.candidate_ids[0]}`, source_url: candidates.find((item) => item.candidate_id === payload.candidate_ids[0]).url } }],
      skipped: [], failed: [],
    }),
  });

  const batch = S.accountImportBatches.get("favorite");
  assert.deepEqual(postCalls, ["video:BV2", "video:BV1"]);
  assert.equal(new Set(submissionIds).size, 2);
  assert.equal(Object.isFrozen(batch.settings), true);
  assert.equal(JSON.stringify(batch.settings), JSON.stringify(settings));
  assert.deepEqual(batch.items.map((item) => item.status), ["queued", "queued"]);
});

test("labels a skipped item as existing instead of queued", async () => {
  const { candidate, body } = await submitBilibiliResponse({
    accepted: [], skipped: ["https://www.bilibili.com/video/BV1"], failed: [],
  });

  assert.equal(candidate.duplicate_status, "existing");
  assert.match(body.innerHTML, /data-status="existing"/);
  assert.match(body.innerHTML, /已存在/);
  assert.doesNotMatch(body.innerHTML, /<span>已入队<\/span>/);
});

test("keeps a response without an explicit item result pending reconciliation", async () => {
  const { candidate, state, S, body, button } = await submitBilibiliResponse({
    accepted: [], skipped: [], failed: [],
  });

  assert.equal(candidate.duplicate_status, "unknown");
  assert.match(body.innerHTML, /结果待核对/);
  assert.equal(state.submitting, false);
  assert.ok(S.accountImportBatches.has("favorite"));
  assert.match(button.firstElementChild.textContent, /结果待核对/);
});

test("continues after a candidate has an explicit failed response", async () => {
  const candidates = [
    { candidate_id: "video:BV1", selectable: true, title: "视频一", url: "https://www.bilibili.com/video/BV1" },
    { candidate_id: "video:BV2", selectable: true, title: "视频二", url: "https://www.bilibili.com/video/BV2" },
  ];
  const { S, postCalls } = await submitBilibiliResponse(null, {
    candidates,
    post: async (payload) => {
      const candidate = candidates.find((item) => item.candidate_id === payload.candidate_ids[0]);
      return candidate.candidate_id === "video:BV1"
        ? { accepted: [], skipped: [], failed: [{ url: candidate.url, reason: "明确失败" }] }
        : { accepted: [{ job: { id: "job-2", source_url: candidate.url, state: "queued" } }], skipped: [], failed: [] };
    },
  });

  const batch = S.accountImportBatches.get("favorite");
  assert.deepEqual(postCalls, ["video:BV2", "video:BV1"]);
  assert.deepEqual(batch.items.map((item) => item.status), ["queued", "failed"]);
  assert.equal(batch.failures[0].message, "明确失败");
});

test("retries only explicit failures and keeps the original denominator", async () => {
  const candidates = [
    { candidate_id: "video:BV1", selectable: true, title: "视频一", url: "https://www.bilibili.com/video/BV1" },
    { candidate_id: "video:BV2", selectable: true, title: "视频二", url: "https://www.bilibili.com/video/BV2" },
  ];
  const { S, postCalls } = await submitBilibiliResponse(null, {
    candidates,
    retryAfterFirstRun: true,
    post: async (payload, { postCalls: calls }) => {
      const candidate = candidates.find((item) => item.candidate_id === payload.candidate_ids[0]);
      if (candidate.candidate_id === "video:BV2" && calls.filter((id) => id === "video:BV2").length === 1) {
        return { accepted: [], skipped: [], failed: [{ url: candidate.url, reason: "第一次失败" }] };
      }
      return { accepted: [{ job: { id: `job-${calls.length}`, source_url: candidate.url, state: "queued" } }], skipped: [], failed: [] };
    },
  });

  const batch = S.accountImportBatches.get("favorite");
  assert.deepEqual(postCalls, ["video:BV2", "video:BV1", "video:BV2"]);
  assert.equal(batch.total, 2);
  assert.equal(batch.created, 2);
  assert.equal(batch.processed, 2);
  assert.equal(batch.phase, "completed");
  assert.deepEqual(batch.items.map((item) => item.status), ["queued", "queued"]);
  assert.deepEqual(Array.from(batch.items.find((item) => item.candidateId === "video:BV2").history), ["第一次失败"]);
});

test("marks the remaining per-item submissions unsubmitted when the scan expired", async () => {
  const candidates = [
    { candidate_id: "video:BV1", selectable: true, title: "视频一", url: "https://www.bilibili.com/video/BV1" },
    { candidate_id: "video:BV2", selectable: true, title: "视频二", url: "https://www.bilibili.com/video/BV2" },
    { candidate_id: "video:BV3", selectable: true, title: "视频三", url: "https://www.bilibili.com/video/BV3" },
  ];
  const { S, postCalls } = await submitBilibiliResponse(null, {
    candidates,
    post: async () => {
      const error = new Error("扫描已过期");
      error.status = 404;
      error.detail = "scan_not_found";
      throw error;
    },
  });

  const batch = S.accountImportBatches.get("favorite");
  assert.deepEqual(postCalls, ["video:BV3"]);
  assert.equal(batch.phase, "scan_expired");
  assert.deepEqual(batch.items.map((item) => item.status), ["not_submitted", "not_submitted", "not_submitted"]);
  assert.match(batch.reason, /重新扫描/);
});

test("stops before submitting the next item when a stop click races with submission", async () => {
  const candidates = [
    { candidate_id: "video:BV1", selectable: true, title: "视频一", url: "https://www.bilibili.com/video/BV1" },
    { candidate_id: "video:BV2", selectable: true, title: "视频二", url: "https://www.bilibili.com/video/BV2" },
  ];
  const { S, postCalls } = await submitBilibiliResponse(null, {
    candidates,
    post: async (payload, context) => {
      context.S.accountImportBatches.get("favorite").stopRequested = true;
      const candidate = candidates.find((item) => item.candidate_id === payload.candidate_ids[0]);
      return { accepted: [{ job: { id: "job-1", source_url: candidate.url, state: "queued" } }], skipped: [], failed: [] };
    },
  });

  const batch = S.accountImportBatches.get("favorite");
  assert.deepEqual(postCalls, ["video:BV2"]);
  assert.equal(batch.phase, "stopped");
  assert.deepEqual(batch.items.map((item) => item.status), ["queued", "not_submitted"]);
});

test("does not submit later candidates after a transport error leaves the current result unknown", async () => {
  const candidates = [
    { candidate_id: "video:BV1", selectable: true, title: "视频一", url: "https://www.bilibili.com/video/BV1" },
    { candidate_id: "video:BV2", selectable: true, title: "视频二", url: "https://www.bilibili.com/video/BV2" },
  ];
  const { S, postCalls } = await submitBilibiliResponse(null, {
    candidates,
    post: async () => { throw new TypeError("Failed to fetch"); },
  });

  const batch = S.accountImportBatches.get("favorite");
  assert.deepEqual(postCalls, ["video:BV2"]);
  assert.equal(batch.phase, "failed");
  assert.deepEqual(batch.items.map((item) => item.status), ["unknown", "not_submitted"]);
});

test("Bilibili without job ID replays the exact submission and retains uncertainty on 404", async () => {
  const payloads = [];
  const { S } = await submitBilibiliResponse(null, {
    post: async (payload) => {
      payloads.push(payload);
      throw new TypeError("Failed to fetch");
    },
  });
  const batch = S.accountImportBatches.get("favorite");
  const item = batch.items.find((entry) => entry.status === "unknown");
  batch.scanId = "later-scan";
  const reconcile = functionSource("  async function reconcileBilibiliUnknown(", "  async function continueAccountImport(");
  const context = {
    S, candidateId: item.candidateId, renderAccountImportProgress() {},
    lockAccountImportCandidateRow() {}, async syncJobsAfterMutation() {},
    async post(path, payload) {
      assert.equal(path, "/imports/bilibili/scans/confirm");
      payloads.push(payload);
      if (payloads.length === 2) throw Object.assign(new Error("扫描已过期"), { status: 404 });
      return { accepted: [{ job: { id: "original-job" } }] };
    },
  };
  const check = () => vm.runInNewContext(
    `(() => { ${reconcile}; return reconcileBilibiliUnknown("favorite", candidateId); })()`, context);
  await check();
  assert.equal(item.status, "unknown");
  await check();
  assert.equal(item.status, "queued");
  assert.equal(batch.created, 1);
  assert.equal(batch.processed, 1);
  assert.ok(payloads[0].submission_item_id);
  assert.equal(payloads[0], payloads[1]);
  assert.equal(payloads[0], payloads[2]);
});

test("never claims a task on a matching URL and timestamp alone", async () => {
  const candidate = { candidate_id: "video:BV1", title: "视频一", url: "https://www.bilibili.com/video/BV1" };
  const item = { ...candidate, candidateId: candidate.candidate_id, status: "unknown", submittedAt: 10000, sourceItem: candidate };
  const batch = {
    source: "favorite", state: { source: "favorite" }, items: [item], failures: [],
    created: 0, reused: 0, processed: 1, phase: "failed",
  };
  const S = { accountImportBatches: new Map([["favorite", batch]]) };
  const reconcile = functionSource(
    "  async function reconcileBilibiliUnknown(",
    "  async function continueAccountImport("
  );
  const context = {
    S,
    async api(path) {
      assert.fail(`Without a returned job ID, do not query ${path}`);
    },
    async syncJobsAfterMutation() {},
    renderAccountImportProgress() {},
  };

  await vm.runInNewContext(`(async () => { ${reconcile}; await reconcileBilibiliUnknown("favorite", "video:BV1"); })()`, context);

  assert.equal(item.status, "unknown");
  assert.equal(batch.created, 0);
  assert.equal(batch.processed, 1);
  assert.equal(batch.phase, "failed");
});

test("keeps unknown when another source attempted the same URL concurrently", async () => {
  const candidate = { candidate_id: "video:BV1", title: "视频一", url: "https://shared.test/1" };
  const item = { ...candidate, candidateId: candidate.candidate_id, status: "unknown", submittedAt: 10000, sourceItem: candidate };
  const batch = {
    source: "favorite", state: { source: "favorite" }, items: [item], failures: [],
    created: 0, reused: 0, processed: 1, phase: "failed",
  };
  const otherItem = { url: item.url, submittedAt: 10500, status: "queued" };
  const otherBatch = { source: "xiaohongshu", items: [otherItem] };
  const S = { accountImportBatches: new Map([["favorite", batch], ["xiaohongshu", otherBatch]]) };
  const reconcile = functionSource("  async function reconcileBilibiliUnknown(", "  async function continueAccountImport(");
  const context = {
    S,
    async api() { return [{ id: "job-1", source_url: item.url, created_at: new Date(12000).toISOString() }]; },
    async syncJobsAfterMutation() {}, renderAccountImportProgress() {},
  };

  await vm.runInNewContext(`(async () => { ${reconcile}; await reconcileBilibiliUnknown("favorite", "video:BV1"); })()`, context);

  assert.equal(item.status, "unknown");
  assert.equal(batch.created, 0);
  assert.equal(batch.processed, 1);
  assert.match(item.reason, /未收到可核对的任务编号/);
});

test("reconciles an ambiguous response by returned job ID when URL matches multiple tasks", async () => {
  const candidate = { candidate_id: "video:BV1", selectable: true, title: "视频一", url: "https://www.bilibili.com/video/BV1" };
  const { S } = await submitBilibiliResponse({
    accepted: [{ job: { id: "job-current", state: "queued" } }], skipped: [],
    failed: [{ url: candidate.url, reason: "响应结果冲突" }],
  }, { candidates: [candidate] });
  const batch = S.accountImportBatches.get("favorite");
  const item = batch.items[0];
  assert.equal(item.status, "unknown");
  assert.equal(item.uncertainJobId, "job-current");
  const reconcile = functionSource("  async function reconcileBilibiliUnknown(", "  async function continueAccountImport(");
  const context = {
    S,
    async api() { return { id: "job-current", source_url: item.url }; },
    async syncJobsAfterMutation() {}, renderAccountImportProgress() {},
  };

  await vm.runInNewContext(`(async () => { ${reconcile}; await reconcileBilibiliUnknown("favorite", "video:BV1"); })()`, context);

  assert.equal(item.status, "queued");
  assert.equal(batch.processed, 1);
});

test("keeps a Bilibili scan running in the background and records fetched and total counts", async () => {
  const state = { source: "watchlater", step: "scanning", backgrounded: true, candidates: [], selected: new Set() };
  const batch = { source: state.source, state, phase: "scanning", found: 0, processed: 0, total: 0 };
  const S = { accountImport: null, accountImportBatches: new Map([[state.source, batch]]) };
  const scans = [
    { status: "running", fetched_count: 4, total: 20 },
    { status: "completed", fetched_count: 10, total: 20, candidates: [{ candidate_id: "video:BV1" }] },
  ];
  const poll = functionSource("  async function pollAccountScan(", "  async function startFavoriteScan(");
  const candidateSignature = functionSource(
    "  function visibleAccountImportCandidates(",
    "  function renderAccountImport(",
  );
  const context = {
    S,
    accountImportCandidateKey: (_state, item) => item.candidate_id,
    accountScanPath: (source) => `/imports/bilibili/${source}-scans`,
    async api(path) { assert.match(path, /watchlater-scans\/scan-1$/); return scans.shift(); },
    del() {},
    renderAccountImport() {}, renderAccountImportProgress() {},
    setTimeout(callback) { callback(); return 1; },
  };

  await vm.runInNewContext(`(async () => { ${candidateSignature}; ${poll}; await pollAccountScan(S.accountImportBatches.get("watchlater").state, { scan_id: "scan-1", status: "running", poll_after_ms: 500 }); })()`, context);

  assert.equal(batch.phase, "scan_complete");
  assert.equal(batch.found, 10);
  assert.equal(batch.total, 20);
  assert.equal(state.step, "candidates");
  assert.equal(state.candidates.length, 1);
});

test("preserves every candidate when an item request hits a platform limit", async () => {
  const candidates = [
    { candidate_id: "video:BV1", selectable: true, title: "视频一", url: "https://www.bilibili.com/video/BV1" },
    { candidate_id: "video:BV2", selectable: true, title: "视频二", url: "https://www.bilibili.com/video/BV2" },
  ];
  const { S, postCalls, state } = await submitBilibiliResponse(null, {
    candidates,
    post: async () => {
      const error = new Error("平台限制");
      error.status = 429;
      error.detail = "rate_limit";
      throw error;
    },
  });

  const batch = S.accountImportBatches.get("favorite");
  assert.deepEqual(postCalls, ["video:BV2"]);
  assert.equal(batch.phase, "platform_limit");
  assert.equal(batch.failures.length, 0);
  assert.deepEqual(batch.items.map((item) => item.status), ["not_submitted", "not_submitted"]);
  assert.equal(state.submitting, false);
});

test("retries only explicit Bilibili failures and preserves the denominator", async () => {
  const candidates = [
    { candidate_id: "video:BV1", selectable: true, title: "视频一", url: "https://www.bilibili.com/video/BV1" },
    { candidate_id: "video:BV2", selectable: true, title: "视频二", url: "https://www.bilibili.com/video/BV2" },
    { candidate_id: "video:BV3", selectable: true, title: "视频三", url: "https://www.bilibili.com/video/BV3" },
  ];
  const { S, postCalls } = await submitBilibiliResponse(null, {
    candidates,
    retryAfterFirstRun: true,
    post: async (payload, { postCalls: calls }) => {
      const candidate = candidates.find((item) => item.candidate_id === payload.candidate_ids[0]);
      if (candidate.candidate_id === "video:BV3" && calls.filter((id) => id === "video:BV3").length === 1) {
        return { accepted: [], skipped: [], failed: [{ url: candidate.url, reason: "一次失败" }] };
      }
      return { accepted: [{ job: { id: `job-${calls.length}`, source_url: candidate.url, state: "queued" } }], skipped: [], failed: [] };
    },
  });

  const batch = S.accountImportBatches.get("favorite");
  assert.deepEqual(postCalls, ["video:BV3", "video:BV2", "video:BV1", "video:BV3"]);
  assert.equal(batch.phase, "completed");
  assert.equal(batch.total, 3);
  assert.equal(batch.created, 3);
  assert.equal(batch.processed, 3);
  assert.deepEqual(batch.items.map((item) => item.status), ["queued", "queued", "queued"]);
});

test("marks each rejected Bilibili item as failed without claiming enqueue", async () => {
  const candidates = [
    { candidate_id: "video:BV1", selectable: true, title: "视频一", url: "https://www.bilibili.com/video/BV1" },
    { candidate_id: "video:BV2", selectable: true, title: "视频二", url: "https://www.bilibili.com/video/BV2" },
  ];
  const { S, postCalls } = await submitBilibiliResponse(null, {
    candidates,
    post: async () => {
      const error = new Error("候选不可导入");
      error.status = 422;
      error.detail = "candidate_not_selectable";
      throw error;
    },
  });

  const batch = S.accountImportBatches.get("favorite");
  assert.deepEqual(postCalls, ["video:BV2", "video:BV1"]);
  assert.deepEqual(batch.items.map((item) => item.status), ["failed", "failed"]);
  assert.equal(batch.processed, 2);
  assert.equal(batch.phase, "failed");
});

test("renders source-specific controls for concurrent Bilibili and XHS imports", async () => {
  const biliState = { source: "favorite", title: "B站收藏", submitting: true };
  const xhsState = { source: "xiaohongshu", title: "小红书收藏", submitting: true };
  const biliBatch = {
    source: "favorite", state: biliState, phase: "importing", items: [],
    processed: 1, total: 2, created: 1, reused: 0, failures: [], current: "视频一",
  };
  const xhsBatch = {
    source: "xiaohongshu", state: xhsState, phase: "importing", items: [],
    processed: 1, total: 3, created: 1, reused: 0, failures: [], current: "笔记一",
  };
  const S = { accountImport: biliState, accountImportBatches: new Map([["favorite", biliBatch], ["xiaohongshu", xhsBatch]]) };
  const button = {
    hidden: true, firstElementChild: { textContent: "" }, lastElementChild: { innerHTML: "" },
    dataset: {}, classList: { toggle() {} }, style: { setProperty() {} },
  };
  const body = { innerHTML: "" };
  const nodes = {
    "#account-import-count [data-xhs-elapsed]": null,
    "#account-import-progress": button,
    "#account-import-progress-dialog": { hidden: false },
    "#account-import-progress-body": body,
    "#account-import-count": { textContent: "" },
  };
  const render = functionSource("  function renderAccountImportProgress() {", "  async function importXhsCandidate(");
  const context = { window: { chrome: { webview: {} } }, S, $: (selector) => nodes[selector] || null, elapsedLabel: () => "00:10", esc: (value) => String(value ?? "") };

  vm.runInNewContext(`(() => { ${itemLabels}; ${render}; renderAccountImportProgress(); })()`, context);

  const sections = body.innerHTML.match(/<section class="account-import-progress__batch">[\s\S]*?<\/section>/g);
  assert.equal(sections.length, 2);
  assert.doesNotMatch(sections[0], /data-act="account-import-xhs-open-browser"/);
  assert.match(sections[1], /data-act="account-import-xhs-open-browser"/);
  assert.ok(sections.every((section) => section.includes('class="account-import-progress__actions"')));
  assert.ok(sections[0].includes('class="btn btn--quiet" type="button" data-act="account-import-bili-stop"'));
  assert.ok(sections[1].includes('class="btn btn--outline" type="button" data-act="account-import-xhs-open-browser"'));
  assert.ok(sections[1].includes('class="btn btn--quiet" type="button" data-act="account-import-xhs-stop"'));
  assert.match(sections[0], /data-act="account-import-bili-stop"/);
  assert.doesNotMatch(sections[0], /data-act="account-import-task-(?:check|toggle)"/);
  assert.match(sections[1], /data-act="account-import-task-toggle"/);
  assert.match(sections[1], /data-act="account-import-xhs-stop"/);

  const action = functionSource("  async function onAction(act, target) {", "  function bindEvents() {");
  const shellCommands = [];
  const actionContext = {
    S, renderAccountImportProgress() {}, closeXhsImportReminder() {},
    findXhsImportBatch: () => xhsBatch,
    sendXhsShellCommand(action, payload) { shellCommands.push([action, payload.mode]); },
  };
  await vm.runInNewContext(`(async () => { ${action}; await onAction("account-import-xhs-open-browser", {}); })()`, actionContext);
  assert.deepEqual(shellCommands, [["set_window_mode", "full"]]);
  await vm.runInNewContext(`(async () => { ${action}; await onAction("account-import-bili-stop", { dataset: { source: "favorite" } }); })()`, actionContext);
  assert.equal(biliBatch.stopRequested, true);
  assert.equal(xhsBatch.stopRequested, undefined);
  await vm.runInNewContext(`(async () => { ${action}; await onAction("account-import-xhs-stop", { dataset: {} }); })()`, actionContext);
  assert.equal(xhsBatch.stopRequested, true);
});

test("stops an XHS batch after the current item settles", async () => {
  const state = { source: "xiaohongshu", candidates: [], selected: new Set(), submitting: true };
  const items = [
    { key: "note-1", id: "note-1", candidateId: "note-1", title: "笔记一", url: "https://xhs.test/1", status: "pending", originalDuplicateStatus: "new", sourceItem: { duplicate_status: "new" } },
    { key: "note-2", id: "note-2", candidateId: "note-2", title: "笔记二", url: "https://xhs.test/2", status: "pending", originalDuplicateStatus: "new", sourceItem: { duplicate_status: "new" } },
  ];
  const batch = { source: state.source, state, items, nextIndex: 0, total: 2, processed: 0, created: 0, reused: 0, failures: [], phase: "importing", stopRequested: false };
  const S = { accountImport: state, accountImportBatches: new Map([[state.source, batch]]), route: "intake" };
  const worker = functionSource("  async function continueAccountImport(", "  function jobTitle(");
  const context = {
    S, performance: { now: () => 100 }, accountImportCandidateKey: (_state, item) => item.key,
    syncXhsTaskStatus() {}, renderAccountImport() {}, renderAccountImportProgress() {},
    traceXhsFavorites() {}, trackUsage() {}, xhsNoteId: (url) => url.slice(-1),
    async importXhsCandidate(_state, item, _operationId, activeBatch) {
      activeBatch.stopRequested = true;
      return { reused: false, job: { id: `job-${item.id}` } };
    },
    async syncJobsAfterMutation() {}, toast() {},
    setTimeout: () => 1, clearInterval() {},
    $: () => ({ hidden: true, classList: { toggle() {} }, focus() {} }),
  };

  await vm.runInNewContext(`(async () => { ${worker}; await continueAccountImport(S.accountImportBatches.get("xiaohongshu")); })()`, context);

  assert.equal(batch.phase, "stopped");
  assert.equal(batch.items[0].status, "queued");
  assert.equal(batch.items[1].status, "not_submitted");
  assert.equal(batch.state.submitting, false);
});

test("stops XHS submissions after an enqueue result becomes unknown", async () => {
  const state = { source: "xiaohongshu", candidates: [], selected: new Set(), submitting: true };
  const items = [
    { key: "note-1", id: "note-1", candidateId: "note-1", title: "笔记一", url: "https://xhs.test/1", status: "pending", originalDuplicateStatus: "new", sourceItem: { duplicate_status: "new" } },
    { key: "note-2", id: "note-2", candidateId: "note-2", title: "笔记二", url: "https://xhs.test/2", status: "pending", originalDuplicateStatus: "new", sourceItem: { duplicate_status: "new" } },
  ];
  const batch = { source: state.source, state, items, nextIndex: 0, total: 2, processed: 0, created: 0, reused: 0, failures: [], phase: "importing" };
  const S = { accountImport: state, accountImportBatches: new Map([[state.source, batch]]), route: "intake" };
  const worker = functionSource("  async function continueAccountImport(", "  function jobTitle(");
  const submitted = [];
  const context = {
    S, performance: { now: () => 100 }, accountImportCandidateKey: (_state, item) => item.key,
    syncXhsTaskStatus() {}, renderAccountImport() {}, renderAccountImportProgress() {},
    traceXhsFavorites() {}, xhsNoteId: (url) => url.slice(-1),
    async importXhsCandidate(_state, item, _operationId, activeBatch) {
      submitted.push(item.id);
      activeBatch.backendSubmitUncertain = true;
      throw new TypeError("connection reset after submit");
    },
    async syncJobsAfterMutation() {}, toast() {},
    setTimeout: () => 1, clearInterval() {},
    $: () => ({ hidden: true, classList: { toggle() {} }, focus() {} }),
  };

  await vm.runInNewContext(`(async () => { ${worker}; await continueAccountImport(S.accountImportBatches.get("xiaohongshu")); })()`, context);

  assert.deepEqual(submitted, ["note-1"]);
  assert.deepEqual(items.map((item) => item.status), ["unknown", "not_submitted"]);
  assert.equal(batch.processed, 1);
  assert.equal(batch.phase, "partial");
});

test("current note and pasted XHS links use the dedicated shell reader and accept short text", async () => {
  const importNote = functionSource("  async function importXhsCandidate(", "  async function submitAccountImport(");
  const url = "https://www.xiaohongshu.com/explore/abc?xsec_token=example&xsec_source=pc_feed";
  const commands = [];
  const submissions = [];
  const context = {
    url, xhsNoteId: () => "abc", xhsOperationId: () => "item-" + submissions.length, traceXhsFavorites() {},
    async requestDesktopShell(platform, action, _requestId, payload) {
      commands.push([platform, action, payload.operationId, payload.currentPage, payload.url]);
      return { note: { url, text: "好看", title: "短笔记", image_urls: [] } };
    },
    async post(path, payload) {
      submissions.push([path, payload.xiaohongshu_source.url, payload.xiaohongshu_source.text, payload.strength, payload.submission_item_id]);
      return { job: { id: "job-1" } };
    },
  };
  await vm.runInNewContext(`(async () => { ${importNote}
    for (const currentPage of [true, false]) {
      await importXhsCandidate({}, { url, currentPage }, "operation", {
        linkImport: true, settings: { strength: "deep" },
      });
    }
  })()`, context);
  assert.deepEqual(commands, [
    ["xiaohongshu", "read_note_link", "operation", true, url],
    ["xiaohongshu", "read_note_link", "operation", false, url],
  ]);
  assert.deepEqual(submissions, Array.from({ length: 2 }, (_, index) => ["/imports/local", url, "好看", "deep", "item-" + index]));
});

test("shows the short XHS failure label and keeps the full message on hover", () => {
  const renderer = functionSource("  function renderAccountImport(", "  function closeAccountImport(force = false) {");
  assert.match(renderer, /esc\(item\.importError\.label \|\| item\.importError\.stage\)/);
  assert.match(renderer, /title="\$\{esc\(item\.importError\.message\)\}"/);
});

test("linkImport progress shows the short XHS failure label and full message on hover", () => {
  const startLinkImport = functionSource("  function startXhsLinkImport(", "  function xhsCandidateImported(");
  const renderer = functionSource("  function renderAccountImportProgress() {", "  async function importXhsCandidate(");
  for (const currentPage of [false, true]) {
    let batch;
    let operationSequence = 0;
    const S = { accountImportBatches: new Map() };
    const startContext = {
      S,
      window: { chrome: { webview: { postMessage() {} } } },
      xhsOperationId: () => `operation-${++operationSequence}`,
      stateImportResume(value) { batch = value; },
    };
    vm.runInNewContext(
      `(() => { ${startLinkImport}; startXhsLinkImport(["https://xhs.test/note"], { currentPage: ${currentPage} }); })()`,
      startContext,
    );
    assert.equal(batch.linkImport, true);
    assert.equal(batch.items[0].currentPage, currentPage);
    batch.phase = "partial";
    batch.processed = 1;
    batch.failures.push({ candidateId: batch.items[0].candidateId });
    batch.items[0].status = "failed";
    batch.items[0].reason = "读取正文失败详情";
    batch.items[0].importError = {
      stage: "笔记读取失败", label: "未读到正文", message: "读取正文失败详情",
    };

    const body = { innerHTML: "" };
    const button = {
      hidden: true,
      firstElementChild: { textContent: "" },
      lastElementChild: { innerHTML: "" },
      dataset: {},
      classList: { toggle() {} },
      style: { setProperty() {} },
    };
    const nodes = {
      "#account-import-count [data-xhs-elapsed]": null,
      "#account-import-progress": button,
      "#account-import-progress-dialog": { hidden: false },
      "#account-import-progress-body": body,
      "#account-import-count": { textContent: "" },
    };
    const renderContext = {
      S,
      window: startContext.window,
      $: (selector) => nodes[selector] || null,
      elapsedLabel: () => "00:10",
      esc: (value) => String(value ?? ""),
    };
    vm.runInNewContext(
      `(() => { ${itemLabels}; ${renderer}; renderAccountImportProgress(); })()`,
      renderContext,
    );

    assert.match(body.innerHTML, /<span title="读取正文失败详情">未读到正文<\/span>/);
    assert.doesNotMatch(body.innerHTML, /<span>读取正文失败详情<\/span>/);
  }
});

test("a timed-out XHS read ignores its late response after a retry starts", async () => {
  const requestSource = functionSource("  function requestDesktopShell(", "  function sendXhsShellCommand(");
  const listeners = new Set();
  const timers = new Map();
  const posted = [];
  let timerId = 0;
  const webview = {
    postMessage(message) { posted.push(message); },
    addEventListener(_type, listener) { listeners.add(listener); },
    removeEventListener(_type, listener) { listeners.delete(listener); },
  };
  const context = {
    window: { chrome: { webview } }, performance: { now: () => 100 },
    shellRequestSeq: 0, diagnosticOperation: "diagnostic-operation",
    setTimeout(callback) { const id = ++timerId; timers.set(id, callback); return id; },
    clearTimeout(id) { timers.delete(id); }, traceXhsFavorites() {},
  };
  const requestDesktopShell = vm.runInNewContext(
    `(() => { ${requestSource}; return requestDesktopShell; })()`, context,
  );
  let firstRequestId;
  const first = requestDesktopShell("xiaohongshu", "read_note_link", (id) => { firstRequestId = id; },
    { operationId: "operation-1", url: "first-url" }, { timeoutMs: 45000 });
  const firstTimer = [...timers.values()][0];
  firstTimer();
  await assert.rejects(first, (error) => error.observation === "bridge_timeout");
  assert.equal(listeners.size, 0);

  let secondRequestId;
  let secondSettled = false;
  const second = requestDesktopShell("xiaohongshu", "read_note_link", (id) => { secondRequestId = id; },
    { operationId: "operation-1", url: "retry-url" }, { timeoutMs: 45000 });
  second.then(() => { secondSettled = true; }, () => { secondSettled = true; });
  assert.equal(posted[0].operationId, "operation-1");
  assert.notEqual(firstRequestId, secondRequestId);
  for (const listener of [...listeners]) {
    listener({ data: { requestId: firstRequestId, status: "FAILED", message: "late result" } });
  }
  await Promise.resolve();
  assert.equal(secondSettled, false);
  for (const listener of [...listeners]) {
    listener({ data: { requestId: secondRequestId, status: "CONNECTED", note: { text: "new result" } } });
  }
  assert.equal((await second).note.text, "new result");
});

test("maps confirmed XHS read observations to labels without changing the control stage", async () => {
  const observations = [
    ["card_not_found", "未找到卡片"],
    ["scope_invalid", "收藏范围失效"],
    ["body_empty", "未读到正文"],
    ["bridge_timeout", "读取超时"],
    ["http_forbidden", "笔记读取失败"],
  ];
  const worker = functionSource("  async function continueAccountImport(", "  function jobTitle(");
  for (const [observation, expectedLabel] of observations) {
    const sourceItem = { duplicate_status: "new" };
    const item = {
      key: "note-1", id: "note-1", candidateId: "note-1", title: "笔记一", url: "https://xhs.test/1",
      status: "pending", reason: "", originalDuplicateStatus: "new", sourceItem,
      importError: { stage: "笔记读取失败", label: "旧标签", message: "旧失败" },
    };
    const state = { source: "xiaohongshu", candidates: [], selected: new Set(), submitting: false };
    const batch = {
      source: state.source, state, items: [item], nextIndex: 0, total: 1, processed: 0,
      created: 0, reused: 0, failures: [], phase: "importing", operationId: "operation-1",
    };
    const S = { accountImport: state, accountImportBatches: new Map([[state.source, batch]]), route: "intake" };
    const context = {
      S, performance: { now: () => 100 }, accountImportCandidateKey: (_state, value) => value.key,
      syncXhsTaskStatus() {}, renderAccountImport() {}, renderAccountImportProgress() {},
      traceXhsFavorites() {}, xhsNoteId: () => "1", async syncJobsAfterMutation() {}, toast() {},
      setTimeout: () => 1, clearInterval() {}, $: () => ({ hidden: true, classList: { toggle() {} }, focus() {} }),
      async importXhsCandidate(_state, value) {
        const error = Object.assign(new Error("读取失败"), { status: "FAILED", observation });
        value.importError = { stage: "笔记读取失败", message: error.message };
        throw error;
      },
    };
    await vm.runInNewContext(
      `(async () => { ${worker}; await continueAccountImport(S.accountImportBatches.get("xiaohongshu")); })()`, context,
    );
    assert.equal(item.importError.stage, "笔记读取失败");
    assert.equal(item.importError.label, expectedLabel, observation);
    assert.equal(sourceItem.importError, item.importError);
  }
});

test("three consecutive XHS read failures pause with matching failure wording", async () => {
  const sourceItems = Array.from({ length: 3 }, () => ({ duplicate_status: "new" }));
  const items = sourceItems.map((sourceItem, index) => ({
    key: `note-${index}`, id: `note-${index}`, candidateId: `note-${index}`, title: `笔记${index}`,
    url: `https://xhs.test/${index}`, status: "pending", reason: "",
    originalDuplicateStatus: "new", sourceItem,
  }));
  const state = { source: "xiaohongshu", candidates: [], selected: new Set(), submitting: false };
  const batch = {
    source: state.source, state, items, nextIndex: 0, total: 3, processed: 0,
    created: 0, reused: 0, failures: [], phase: "importing", operationId: "operation-1",
  };
  const S = { accountImport: state, accountImportBatches: new Map([[state.source, batch]]), route: "intake" };
  const worker = functionSource("  async function continueAccountImport(", "  function jobTitle(");
  const context = {
    S, performance: { now: () => 100 }, accountImportCandidateKey: (_state, item) => item.key,
    xhsImportReminder: null,
    syncXhsTaskStatus() {}, renderAccountImport() {}, renderAccountImportProgress() {},
    traceXhsFavorites() {}, trackUsage() {}, xhsNoteId: (url) => url.slice(-1),
    async importXhsCandidate(_state, item) {
      const error = Object.assign(new Error("没有读到目标笔记正文"), { status: "REAUTH_REQUIRED", observation: "body_empty" });
      item.importError = { stage: "笔记读取失败", message: error.message };
      throw error;
    },
    async syncJobsAfterMutation() {}, toast() {}, setTimeout: () => 1, clearInterval() {},
    $: () => ({ hidden: true, classList: { toggle() {} }, focus() {} }),
  };
  await vm.runInNewContext(
    `(async () => { ${worker}; await continueAccountImport(S.accountImportBatches.get("xiaohongshu")); })()`, context,
  );
  assert.equal(batch.consecutiveReadFailures, 3);
  assert.equal(batch.phase, "consecutive_failures");
  assert.equal(batch.reason, "已连续 3 条读取失败");
  assert.equal(context.xhsImportReminder.kind, "consecutive_failures");
  assert.ok(items.every((item) => item.importError.stage === "笔记读取失败"));
  const reminder = functionSource("  function renderXhsImportReminder(", "  function showXhsImportReminder(");
  assert.match(reminder, /已连续 3 条读取失败/);
});

test("submitting only XHS links hands off to background progress without public-page queries", async () => {
  const submit = functionSource("  async function intakeSubmit()", "  function accountImportCandidateKey(");
  const url = "https://xhslink.com/a/example";
  const input = { value: url };
  const started = [];
  const context = {
    S: { intakeTab: "link", intakeSubmitting: false, intakeConfirming: false,
      intakeQuerying: false, intakePreviewSnapshot: null, intakePreviewItems: [] },
    $: () => input, intakeRows: () => [url], isXhsIntakeLink: () => true,
    intakeSnapshot: (urls) => urls.join("\n"),
    async intakeQuery() { context.S.intakePreviewSnapshot = url; return true; },
    async readXhsIntakeNotes() { return new Map([[url, { media_type: "video" }]]); },
    linksMayContainVideo: () => true,
    async requestImportSettings() { return { summary_style: "default", strength: "quick", extra_instruction: "", vision_enabled: true }; },
    invalidateIntakePreview() {}, renderIntakeCount() {},
    renderIntakeControls() {},
    startXhsLinkImport(urls, options) { started.push([urls[0], options.settings]); },
    async post() { assert.fail("XHS links must not use public-page queries"); },
  };
  await vm.runInNewContext(`(async () => { ${submit}; await intakeSubmit(); })()`, context);
  assert.deepEqual(started, [[url, { summary_style: "default", strength: "quick", extra_instruction: "", vision_enabled: true }]]);
  assert.equal(input.value, "");
});

test("link intake rejects a changed input while settings confirmation is open", async () => {
  const submit = functionSource("  async function intakeSubmit()", "  function accountImportCandidateKey(");
  let urls = ["https://www.bilibili.com/video/BV1"];
  let resolveSettings;
  const settingsPrompt = new Promise((resolve) => { resolveSettings = resolve; });
  const toasts = [];
  const submissions = [];
  const S = { intakeTab: "link", intakeSubmitting: false, intakeConfirming: false,
    intakeQuerying: false, intakePreviewSnapshot: null, intakePreviewItems: [] };
  const pending = vm.runInNewContext(`(async () => { ${submit}; await intakeSubmit(); })()`, {
    S, isXhsIntakeLink: () => false, intakeRows: () => urls, intakeSnapshot: (items) => items.join("\n"),
    async intakeQuery() { S.intakePreviewSnapshot = urls.join("\n"); return true; },
    linksMayContainVideo: () => true,
    requestImportSettings: ({ showVision }) => { assert.equal(showVision, true); return settingsPrompt; },
    renderIntakeControls() {}, submitIntakeLinks: (...args) => submissions.push(args),
    toast: (message) => toasts.push(message),
  });

  urls = ["https://www.bilibili.com/video/CHANGED"];
  resolveSettings({ summary_style: "default", strength: "standard", extra_instruction: "", vision_enabled: true });
  await pending;

  assert.deepEqual(submissions, []);
  assert.match(toasts.join(" "), /链接已更改，请重新确认/);
  assert.equal(S.intakeConfirming, false);
});

test("XHS local import distinguishes pre-enqueue validation from lost responses", async () => {
  const importer = functionSource("  async function importXhsCandidate(", "  async function submitAccountImport(");
  for (const status of [422, undefined]) {
    const error = Object.assign(new Error("导入请求失败"), { status });
    const batch = {};
    const context = {
      batch, xhsOperationId: () => "item-id",
      async requestDesktopShell() { return { note: { text: "正文" } }; },
      async post() { throw error; },
      traceXhsFavorites() {},
    };
    const promise = vm.runInNewContext(`(async () => { ${importer}
      return importXhsCandidate({}, { id: "note-1" }, "operation", batch); })()`, context);
    await assert.rejects(promise, error);
    assert.equal(batch.backendSubmitUncertain, status !== 422);
    assert.equal(batch.backendSubmitStarted, false);
  }
});

test("XHS reconciliation replays the exact confirmed payload after a lost response", async () => {
  const importer = functionSource("  async function importXhsCandidate(", "  async function submitAccountImport(");
  const reconcile = functionSource("  async function reconcileXhsUnknown(", "  async function reconcileBilibiliUnknown(");
  const item = { id: "note", candidateId: "candidate", status: "unknown", url: "https://www.xiaohongshu.com/explore/note" };
  const batch = { items: [item], state: {}, phase: "failed", created: 0, reused: 0, failures: [],
    operationId: "operation", settings: { vision_enabled: true } };
  const received = [];
  const context = {
    item, batch, S: { accountImportBatches: new Map([["xiaohongshu", batch]]) },
    xhsOperationId: () => "first-key", traceXhsFavorites() {}, renderAccountImportProgress() {},
    lockAccountImportCandidateRow() {}, syncXhsTaskStatus() {}, async syncJobsAfterMutation() {},
    async requestDesktopShell() { return { note: { text: "正文", url: item.url } }; },
    async post(path, payload) {
      assert.equal(path, "/imports/local");
      received.push(payload);
      if (received.length === 1) throw new Error("connection lost");
      return { job: { id: "same-job" }, reused: false };
    },
  };
  await assert.rejects(vm.runInNewContext(
    `(() => { ${importer}; return importXhsCandidate({}, item, batch.operationId, batch); })()`, context
  ), /connection lost/);
  batch.settings.vision_enabled = false;
  await vm.runInNewContext(
    `(() => { ${reconcile}; return reconcileXhsUnknown(item.candidateId); })()`, context
  );
  assert.equal(received.length, 2);
  assert.equal(received[0], received[1]);
  assert.equal(received[1].submission_item_id, "first-key");
  assert.equal(received[1].vision_enabled, true);
  assert.equal(item.status, "queued");
  assert.equal(batch.created, 1);
  assert.equal(Object.hasOwn(item, "submissionPayload"), false);
});

test("retries only explicit XHS failures without changing the original denominator", async () => {
  const failedCandidate = { duplicate_status: "failed", importError: { stage: "导入失败" } };
  const queuedCandidate = { duplicate_status: "queued" };
  const failedItem = {
    key: "note-1", id: "note-1", candidateId: "note-1", title: "笔记一", url: "https://xhs.test/1",
    status: "failed", reason: "第一次失败", originalDuplicateStatus: "new", sourceItem: failedCandidate,
  };
  const queuedItem = {
    key: "note-2", id: "note-2", candidateId: "note-2", title: "笔记二", url: "https://xhs.test/2",
    status: "queued", reason: "", originalDuplicateStatus: "new", sourceItem: queuedCandidate,
  };
  const state = { source: "xiaohongshu", candidates: [], selected: new Set(), submitting: false };
  const batch = {
    source: state.source, state, items: [failedItem, queuedItem], nextIndex: 2,
    total: 2, processed: 2, created: 1, reused: 0,
    failures: [{ candidateId: "note-1", message: "第一次失败" }], phase: "partial",
    retryRequested: true, operationId: "operation-1",
  };
  const S = { accountImport: state, accountImportBatches: new Map([[state.source, batch]]), route: "intake" };
  const worker = functionSource("  async function continueAccountImport(", "  function jobTitle(");
  const submitted = [];
  const context = {
    S, performance: { now: () => 100 }, accountImportCandidateKey: (_state, item) => item.key,
    syncXhsTaskStatus() {}, renderAccountImport() {}, renderAccountImportProgress() {},
    traceXhsFavorites() {}, xhsNoteId: (url) => url.slice(-1),
    async importXhsCandidate(_state, item) {
      submitted.push(item.id);
      return { reused: true, job: { id: "job-1" } };
    },
    async syncJobsAfterMutation() {}, toast() {},
    setTimeout: () => 1, clearInterval() {},
    $: () => ({ hidden: true, classList: { toggle() {} }, focus() {} }),
  };

  await vm.runInNewContext(`(async () => { ${worker}; await continueAccountImport(S.accountImportBatches.get("xiaohongshu")); })()`, context);

  assert.deepEqual(submitted, ["note-1"]);
  assert.equal(batch.total, 2);
  assert.equal(batch.created + batch.reused, 2);
  assert.equal(batch.processed, 2);
  assert.equal(batch.phase, "completed");
  assert.equal(failedItem.status, "existing");
  assert.deepEqual(Array.from(failedItem.history), ["第一次失败"]);
});

test("resumes an XHS failed-only retry subset after verification pause", async () => {
  const makeItem = (id, status, duplicateStatus) => ({
    key: id, id, candidateId: id, title: id, url: `https://xhs.test/${id}`,
    status, reason: status === "failed" ? "一次失败" : "", originalDuplicateStatus: "new",
    sourceItem: { duplicate_status: duplicateStatus },
  });
  const items = [makeItem("note-1", "failed", "failed"), makeItem("note-2", "queued", "queued"), makeItem("note-3", "failed", "failed")];
  const state = { source: "xiaohongshu", candidates: [], selected: new Set(), submitting: false };
  const batch = {
    source: state.source, state, items, nextIndex: 3, total: 3, processed: 3, created: 1, reused: 0,
    failures: [
      { candidateId: "note-1", message: "一次失败" },
      { candidateId: "note-3", message: "一次失败" },
    ], phase: "partial", retryRequested: true, operationId: "operation-1",
  };
  const S = { accountImport: state, accountImportBatches: new Map([[state.source, batch]]), route: "intake" };
  const worker = functionSource("  async function continueAccountImport(", "  function jobTitle(");
  const submitted = [];
  const context = {
    S, performance: { now: () => 100 }, accountImportCandidateKey: (_state, item) => item.key,
    syncXhsTaskStatus() {}, renderAccountImport() {}, renderAccountImportProgress() {},
    traceXhsFavorites() {}, trackUsage() {}, xhsNoteId: (url) => url.slice(-1),
    async importXhsCandidate(_state, item) {
      submitted.push(item.id);
      if (submitted.length === 1) {
        const error = new Error("完成验证后继续");
        error.status = "VERIFY_REQUIRED";
        throw error;
      }
      return { reused: false, job: { id: `job-${item.id}` } };
    },
    async syncJobsAfterMutation() {}, toast() {},
    setTimeout: () => 1, clearInterval() {},
    $: () => ({ hidden: true, classList: { toggle() {} }, focus() {} }),
  };

  await vm.runInNewContext(`(async () => { ${worker}; await continueAccountImport(S.accountImportBatches.get("xiaohongshu")); })()`, context);
  assert.equal(batch.phase, "needs_verification");
  batch.pauseRequested = false;
  batch.phase = "paused";
  await vm.runInNewContext(`(async () => { ${worker}; await continueAccountImport(S.accountImportBatches.get("xiaohongshu")); })()`, context);

  assert.deepEqual(submitted, ["note-1", "note-1", "note-3"]);
  assert.equal(batch.phase, "completed");
  assert.equal(batch.total, 3);
  assert.equal(batch.processed, 3);
  assert.equal(items[1].status, "queued");
});

test("wires XHS end in platform-limit and retry in a failed terminal state", async () => {
  const sourceItem = { duplicate_status: "new" };
  const item = {
    key: "note-1", candidateId: "note-1", status: "pending", reason: "",
    originalDuplicateStatus: "new", sourceItem,
  };
  const state = { source: "xiaohongshu", candidates: [], selected: new Set(), submitting: false };
  const batch = {
    source: state.source, state, items: [item], nextIndex: 0,
    failures: [{ candidateId: "note-1", message: "明确失败" }], phase: "platform_limit",
  };
  const S = { accountImport: state, accountImportBatches: new Map([[state.source, batch]]) };
  const action = functionSource("  async function onAction(act, target) {", "  function bindEvents() {");
  let resumed = null;
  const context = {
    S, renderAccountImportProgress() {}, renderAccountImport() {}, syncXhsTaskStatus() {},
    closeXhsImportReminder() {}, xhsImportReminder: null, findXhsImportBatch: () => batch,
    cancelXhsRescan() {}, stateImportResume: async (value) => { resumed = value; },
  };

  await vm.runInNewContext(`(async () => { ${action}; await onAction("account-import-xhs-end", { dataset: {} }); })()`, context);

  assert.equal(batch.phase, "stopped");
  assert.equal(item.status, "not_submitted");
  assert.equal(sourceItem.duplicate_status, "new");

  batch.phase = "failed";
  item.status = "failed";
  await vm.runInNewContext(`(async () => { ${action}; await onAction("account-import-xhs-retry", { dataset: {} }); })()`, context);

  assert.equal(batch.retryRequested, true);
  assert.equal(resumed, batch);
});

test("background XHS directory scan completion retains orb with folder count", () => {
  const finishCode = functionSource("  function finishXhsScanTask(", "  function refreshXhsImportBatch(");
  const progressCode = functionSource("  function renderAccountImportProgress()", "  async function importXhsCandidate(");
  const state = {
    source: "xiaohongshu",
    title: "小红书收藏",
    step: "folders",
    folders: [{ id: "__all_notes__", title: "笔记收藏" }, { id: "a1", title: "设计" }],
    candidates: [],
  };
  const task = {
    source: "xiaohongshu",
    state,
    taskId: "dir-task",
    scope: "directory",
    phase: "checking_directory",
    found: 0,
    processed: 0,
    total: 0,
    failures: [],
    startedAt: Date.now() - 2000,
  };
  state.xhsScanTask = task;
  const batches = new Map([["xiaohongshu", task]]);
  const labelNode = { textContent: "" };
  const sphereNode = { innerHTML: "" };
  const classes = new Set();
  const progressBtn = {
    hidden: true,
    firstElementChild: labelNode,
    lastElementChild: sphereNode,
    dataset: {},
    style: { setProperty() {} },
    classList: { toggle(name, on) { if (on) classes.add(name); else classes.delete(name); } },
  };
  const details = { hidden: true };
  const context = {
    S: { accountImport: null, accountImportBatches: batches },
    $: (sel) => (sel === "#account-import-progress" ? progressBtn : sel === "#account-import-progress-dialog" ? details : null),
    esc: (v) => String(v ?? ""),
    elapsedLabel: () => "2 秒",
    xhsScanTaskKey: () => "xiaohongshu",
    refreshXhsImportBatch: () => {},
  };
  vm.runInNewContext(`${progressCode}\n${finishCode}\nfinishXhsScanTask(state, { status: "CONNECTED", message: "ok" });`, { ...context, state });
  assert.equal(task.phase, "scan_complete");
  assert.equal(batches.has("xiaohongshu"), true);
  assert.equal(progressBtn.hidden, false);
  assert.equal(labelNode.textContent, "收藏目录已读取 · 共 2 项");
  assert.match(sphereNode.innerHTML, />2</);
});

test("XHS import treats NOT_CONNECTED as needs_login intervention", async () => {
  const continueCode = functionSource("  async function continueAccountImport(", "  function renderXhsImportReminder(");
  const item = {
    url: "https://www.xiaohongshu.com/explore/abc123",
    key: "abc123",
    candidateId: "abc123",
    title: "测试笔记",
    status: "pending",
    originalDuplicateStatus: "new",
    sourceItem: { duplicate_status: "new" },
  };
  const batch = {
    source: "xiaohongshu",
    state: { source: "xiaohongshu", selected: new Set(["abc123"]), submitting: true },
    items: [item],
    nextIndex: 0,
    total: 1,
    processed: 0,
    created: 0,
    reused: 0,
    failures: [],
    taskId: "imp-1",
    runId: "run-1",
    operationId: "op-1",
    phase: "importing",
  };
  let reminderKind = null;
  const context = {
    S: { route: "intake", accountImport: null, accountImportBatches: new Map([["xiaohongshu", batch]]) },
    performance: { now: () => 0 },
    accountImportTier: () => ({ name: "T1", interval: [0, 0] }),
    accountImportCandidateKey: (_, it) => it.key,
    syncXhsTaskStatus: () => {},
    renderAccountImport: () => {},
    renderAccountImportProgress: () => {},
    showXhsImportReminder: (_, kind) => { reminderKind = kind; },
    importXhsCandidate: async () => {
      const err = new Error("未检测到小红书登录账号");
      err.status = "NOT_CONNECTED";
      throw err;
    },
    traceXhsFavorites: () => {},
    toast: () => {},
    batch,
  };
  await vm.runInNewContext(`(async () => { ${continueCode}\nawait continueAccountImport(batch); })()`, context);
  assert.equal(batch.phase, "needs_login");
  assert.equal(reminderKind, "needs_login");
  assert.equal(batch.failures.length, 0);
});

test("automatically skips an inaccessible XHS note without changing the read-failure streak", async () => {
  const makeItem = (id) => ({
    key: id, id, candidateId: id, title: id, url: `https://xhs.test/${id}`,
    status: "pending", reason: "", originalDuplicateStatus: "new",
    sourceItem: { duplicate_status: "new" },
  });
  const items = [makeItem("failed-1"), makeItem("inaccessible"), makeItem("failed-2")];
  const state = { source: "xiaohongshu", candidates: [], selected: new Set(), submitting: false };
  const batch = {
    source: state.source, state, items, nextIndex: 0, total: 3, processed: 0,
    created: 0, reused: 0, failures: [], consecutiveReadFailures: 1,
    phase: "importing", operationId: "operation-1",
  };
  const S = { accountImport: state, accountImportBatches: new Map([[state.source, batch]]) };
  const worker = functionSource("  async function continueAccountImport(", "  function jobTitle(");
  const context = {
    S, performance: { now: () => 100 }, accountImportCandidateKey: (_state, item) => item.key,
    syncXhsTaskStatus() {}, renderAccountImport() {}, renderAccountImportProgress() {},
    traceXhsFavorites() {}, trackUsage() {}, xhsNoteId: (url) => url.slice(-1),
    async importXhsCandidate(_state, item) {
      if (item.id === "inaccessible") return { inaccessible: true, reason: "仅限 App 查看" };
      item.importError = { stage: "笔记读取失败", message: "普通读取失败" };
      throw new Error("普通读取失败");
    },
    async syncJobsAfterMutation() {}, toast() {}, setTimeout: () => 1, clearInterval() {},
    $: () => ({ hidden: true, classList: { toggle() {} }, focus() {} }),
  };

  await vm.runInNewContext(
    `(async () => { ${worker}; await continueAccountImport(S.accountImportBatches.get("xiaohongshu")); })()`, context,
  );

  assert.equal(items[1].status, "inaccessible");
  assert.equal(items[1].sourceItem.duplicate_status, "new");
  assert.equal(batch.processed, 3);
  assert.equal(batch.failures.length, 2);
  assert.equal(batch.consecutiveReadFailures, 3);
  assert.equal(batch.phase, "consecutive_failures");
});

test("XHS rescan refreshes an inaccessible link without reopening or retrying it", () => {
  const item = {
    id: "n1", candidateId: "n1", url: "https://xhs.test/old", status: "inaccessible",
    reason: "仅限 App 查看", importError: { stage: "不可访问", label: "不可访问", message: "仅限 App 查看" },
    sourceItem: { id: "n1", url: "https://xhs.test/old", duplicate_status: "new" },
  };
  const batch = {
    items: [item], processed: 4, nextIndex: 4, failures: [],
    rescanInProgress: true, rescanTaskId: "scan-1",
  };
  const refresh = vm.runInNewContext(
    `(() => { ${functionSource("  function refreshXhsImportBatch(", "  function cancelXhsRescan(")}; return refreshXhsImportBatch; })()`,
    { xhsNoteId: () => "n1", renderAccountImportProgress() {} },
  );

  refresh(batch, [{ id: "n1", url: "https://xhs.test/refreshed" }]);

  assert.equal(item.url, "https://xhs.test/refreshed");
  assert.equal(item.sourceItem.url, "https://xhs.test/refreshed");
  assert.equal(item.status, "inaccessible");
  assert.equal(item.reason, "仅限 App 查看");
  assert.equal(batch.processed, 4);
  assert.equal(batch.nextIndex, 4);
  assert.equal(batch.retryItems, undefined);
  assert.equal(batch.rescanInProgress, false);
});

test("releases a completed account import batch before opening a new favorite scan", async () => {
  const state = { source: "favorite", title: "B站收藏", submitting: false };
  const batch = { source: "favorite", state, phase: "completed", processing: false,
    items: [{ status: "created" }], progressTimer: 11, completedTimer: 12 };
  const batches = new Map([["favorite", batch]]);
  const cleared = [];
  const calls = [];
  const context = {
    S: { accountImport: null, accountImportBatches: batches, connections: [
      { platform: "bilibili", status: "CONNECTED" },
    ] },
    accountImportTitles: { favorite: "B站收藏" },
    $: () => ({ hidden: true }), renderAccountImport() {}, renderAccountImportProgress() {},
    trackUsage() {}, toast() {}, clearInterval: (id) => cleared.push(id), clearTimeout: (id) => cleared.push(id),
    async api(path) { calls.push(path); return []; },
  };
  const start = vm.runInNewContext(
    `${functionSource("  async function startAccountImport(source)", "  function renderAccountImportProgress(")}\nstartAccountImport`,
    context,
  );
  await start("favorite");
  assert.equal(batches.has("favorite"), false);
  assert.deepEqual(cleared, [11, 12]);
  assert.equal(context.S.accountImport.step, "folders");
  assert.deepEqual(calls, ["/imports/bilibili/favorite-folders"]);
});

test("opens each import settings confirmation with vision disabled", async () => {
  const nodes = {
    "#import-settings-style": { value: "general" },
    "#import-settings-strength": { value: "standard" },
    "#import-settings-extra-instruction": { value: "" },
    "#import-settings-vision-row": { hidden: false },
    "#import-settings-vision-enabled": { checked: false },
    "#import-settings-dialog": { hidden: true },
    "[data-act='import-settings-cancel']": { focus() {} },
  };
  const context = { S: { importSettingsResolve: null }, $: (selector) => nodes[selector] };
  const start = source.indexOf("  function summaryConfig()");
  const end = source.indexOf("  function localFilesSnapshot(", start);
  const functions = source.slice(start, end);
  const { requestImportSettings, finishImportSettings } = vm.runInNewContext(
    `(() => { ${functions}; return { requestImportSettings, finishImportSettings }; })()`, context,
  );
  const first = requestImportSettings({ showVision: true });
  nodes["#import-settings-vision-enabled"].checked = true;
  finishImportSettings(true);
  assert.equal((await first).vision_enabled, true);
  const second = requestImportSettings({ showVision: true });
  assert.equal(nodes["#import-settings-vision-enabled"].checked, false);
  finishImportSettings(false);
  await second;
});

test("shows the resummary vision option for an archived XHS video note", () => {
  const nodes = {
    "#restyle-vision-control": { hidden: true },
    "#restyle-vision-enabled": { checked: true },
    "#restyle-sheet": { hidden: true },
    "#restyle-error": { hidden: false },
    "#restyle-extra-instruction": { value: "old" },
    "#restyle-submit": { disabled: true, textContent: "old" },
  };
  const context = { S: { contentId: "content-1", content: { kind: "article", xhs_video_note: true } },
    $: (selector) => nodes[selector], toast() {} };
  const open = vm.runInNewContext(
    `${functionSource("  function openRestyle()", "  function closeRestyle(")}\nopenRestyle`, context,
  );

  open();

  assert.equal(nodes["#restyle-vision-control"].hidden, false);
  assert.equal(nodes["#restyle-vision-enabled"].checked, false);
  assert.equal(nodes["#restyle-sheet"].hidden, false);
});

test("uses the desktop current-note media type before confirming import settings", async () => {
  const requestSettings = [];
  const batches = [];
  const acknowledgements = [];
  const context = {
    pendingCurrentNoteRequestId: null,
    window: { chrome: { webview: {
      addEventListener() {},
      postMessage(message) { acknowledgements.push(message); },
    } } },
    S: {},
    requestImportSettings: async (options) => {
      requestSettings.push(options.showVision);
      return { summary_style: "general", strength: "standard", vision_enabled: false };
    },
    startXhsLinkImport(urls, options) {
      batches.push({ urls, options });
      return { items: [{ status: "queued" }], completionPromise: Promise.resolve() };
    },
    toast() {},
  };
  const handler = vm.runInNewContext(
    `${functionSource("  async function handleXhsShellMessage(event)", "  async function pollAccountScan(")}\nhandleXhsShellMessage`,
    context,
  );

  await handler({ data: { type: "xhs-shell-action", action: "import_current_note",
    requestId: "request-1", url: "https://www.xiaohongshu.com/explore/67f0abcd1234567890abcd12",
    media_type: "video" } });

  assert.deepEqual(requestSettings, [true]);
  assert.deepEqual(JSON.parse(JSON.stringify(batches)), [{
    urls: ["https://www.xiaohongshu.com/explore/67f0abcd1234567890abcd12"],
    options: { currentPage: true, settings: {
      summary_style: "general", strength: "standard", vision_enabled: false,
    } },
  }]);
  assert.equal(acknowledgements[0].success, true);
});

test("probes links before showing vision and uses the returned media type", async () => {
  const urls = ["https://www.bilibili.com/video/BVprobe"];
  const input = { value: urls[0] };
  const order = [];
  let shownVision = null;
  let submitted = null;
  const context = {
    S: { intakeTab: "links", intakeSubmitting: false, intakeConfirming: false,
      intakePreviewSnapshot: null, intakePreviewItems: [], intakeSeq: 1 },
    $: (selector) => selector === "#intake-links" ? input : { disabled: false },
    intakeRows: () => input.value.split("\n").filter(Boolean),
    intakeSnapshot: (items) => items.join("\n"), renderIntakeControls() {},
    isXhsIntakeLink: () => false,
    async intakeQuery() {
      order.push("probe");
      context.S.intakePreviewSnapshot = urls.join("\n");
      context.S.intakePreviewItems = [{ platform: "bilibili", type: "article", status: "ready" }];
      return true;
    },
    async requestImportSettings(options) {
      order.push("settings");
      shownVision = options.showVision;
      return { summary_style: "general", strength: "standard", extra_instruction: "", vision_enabled: false };
    },
    async submitIntakeLinks(items) { submitted = items; }, toast() {},
  };
  context.isXhsIntakeLink = () => false;
  const helper = functionSource("  function linksMayContainVideo(urls, xhsNotes)", "  function startXhsLinkImport(");
  const submit = functionSource("  async function intakeSubmit()", "  async function submitIntakeLinks(");
  const run = vm.runInNewContext(`(() => { ${helper}\n${submit}; return intakeSubmit; })()`, context);
  await run();
  assert.deepEqual(order, ["probe", "settings"]);
  assert.equal(shownVision, false);
  assert.deepEqual(submitted, urls);
});

test("continues the non-XHS probe after XHS batch startup fails and preserves the failed link", async () => {
  const xhsUrl = "https://www.xiaohongshu.com/explore/67f0abcd1234567890abcd12";
  const bilibiliUrl = "https://www.bilibili.com/video/BVprobe";
  const original = [xhsUrl, bilibiliUrl];
  const input = { value: original.join("\n") };
  let probed = null;
  const context = {
    S: { intakePreviewSnapshot: null, intakePreviewItems: [], intakeSeq: 1,
      intakeSubmitting: false, intakePhase: null },
    $: (selector) => selector === "#intake-links" ? input : { disabled: false },
    intakeRows: () => input.value.split("\n").filter(Boolean),
    intakeSnapshot: (items) => items.join("\n"),
    isXhsIntakeLink: (value) => new URL(value).hostname.includes("xiaohongshu"),
    startXhsLinkImport() { throw new Error("已有小红书任务"); },
    invalidateIntakePreview() { context.S.intakePreviewSnapshot = null; },
    renderIntakeCount() {}, renderIntakeControls() {}, renderIntakePreview() {},
    lockIntake() {}, toast() {},
    async intakeQuery() { probed = context.intakeRows(); return false; },
  };
  const submit = functionSource("  async function submitIntakeLinks(urls, settings, xhsNotes)", "  async function submitLocalFiles(");
  const run = vm.runInNewContext(`(() => { ${submit}; return submitIntakeLinks; })()`, context);
  await run(original, { summary_style: "general", strength: "standard", vision_enabled: false });
  assert.deepEqual(probed, [bilibiliUrl]);
  assert.deepEqual(context.intakeRows(), original);
});

for (const [mode, mediaTypes, expectedVisible] of [
  ["image only", ["image", "article"], false],
  ["video only", ["video"], true],
  ["mixed", ["image", "video"], true],
  ["unknown type alone", [null], null],
  ["known video with unknown type", ["video", null], true],
  ["video without source", ["missing-video"], null],
  ["read failure", ["error"], null],
]) {
  test("XHS pasted links classify before confirmation: " + mode, async () => {
    const urls = mediaTypes.map((_, i) => "https://xhslink.com/a/note" + i);
    const state = { intakeTab: "link", intakePreviewSnapshot: urls.join("\n"),
      intakePreviewItems: urls.map(() => ({ platform: "xiaohongshu" })),
      accountImportBatches: new Map() };
    const reads = [], submissions = [], messages = [];
    const nodes = new Map();
    let shown = null;
    const context = {
      S: state, intakeRows: () => urls, intakeSnapshot: (items) => items.join("\n"),
      accountImportTier: () => ({ waveSize: 0, interval: [400, 800] }),
      randomDelay: () => 400, setTimeout: (resolve) => resolve(),
      isXhsIntakeLink: () => true,
      xhsOperationId: () => "operation", renderIntakeControls() {},
      toast: (message) => messages.push(message),
      $(key) {
        if (!nodes.has(key)) nodes.set(key, { checked: true, focus() {} });
        return nodes.get(key);
      },
      async requestDesktopShell(platform, action, _, { url }) {
        assert.equal(platform, "xiaohongshu");
        assert.equal(action, "read_note_link");
        reads.push(url);
        const media_type = mediaTypes[urls.indexOf(url)];
        if (media_type === "error") throw new Error("读取超时");
        return { status: "CONNECTED", note: { media_type: media_type === "missing-video" ? "video" : media_type,
          video_url: media_type === "video" ? "https://cdn.example/video.mp4" : "", text: "正文" } };
      },
      submitIntakeLinks(items, settings, notes) {
        submissions.push({ items, settings, notes });
      },
    };
    const settings = functionSource("  function summaryConfig()", "  function localFilesSnapshot(");
    const helper = functionSource("  function linksMayContainVideo(", "  function startXhsLinkImport(");
    const submit = functionSource("  async function intakeSubmit()", "  async function submitIntakeLinks(");
    const pending = vm.runInNewContext(
      "(() => {" + settings + helper + submit + "; S.finish = finishImportSettings; return intakeSubmit(); })()", context,
    );
    await new Promise((resolve) => setImmediate(resolve));
    const row = nodes.get("#import-settings-vision-row");
    if (row) {
      shown = !row.hidden;
      assert.equal(nodes.get("#import-settings-vision-enabled").checked, false);
      state.finish(true);
    }
    await pending;
    assert.equal(shown, expectedVisible);
    assert.deepEqual(reads, urls);
    if (expectedVisible === null) {
      assert.equal(submissions.length, 0);
      assert.match(messages.join(" "), /无法读取小红书笔记类型|读取超时/);
    } else {
      assert.equal(submissions.length, 1);
      assert.equal(submissions[0].settings.vision_enabled, false);
      assert.deepEqual(Array.from(submissions[0].notes.values(), (entry) => entry.note?.media_type ?? null), mediaTypes);
      if (mediaTypes.includes(null)) assert.match(submissions[0].notes.get(urls[1]).error.message, /无法读取/);
    }
    assert.equal(state.intakeConfirming, false);
  });
}

test("confirmed XHS import consumes the pre-read note without another shell navigation", async () => {
  const importer = functionSource("  async function importXhsCandidate(", "  async function submitAccountImport(");
  const url = "https://www.xiaohongshu.com/explore/note";
  const item = { url, preReadNote: { note: { url, media_type: "video", title: "笔记", text: "正文", video_url: "https://cdn.example/video.mp4" } } };
  const batch = { linkImport: true, settings: Object.freeze({ vision_enabled: true }) };
  const context = {
    item, batch, xhsNoteId: () => "note", xhsOperationId: () => "item-id", traceXhsFavorites() {},
    requestDesktopShell() { assert.fail("the first attempt should use the pre-read note"); },
    async post(path, payload) {
      assert.equal(path, "/imports/local");
      assert.equal(payload.vision_enabled, true);
      assert.equal(payload.xiaohongshu_source.video_url, "https://cdn.example/video.mp4");
      return { job: { id: "job" } };
    },
  };
  await vm.runInNewContext(
    "(() => {" + importer + "; return importXhsCandidate({}, item, 'operation', batch); })()", context,
  );
  assert.equal(Object.hasOwn(item, "preReadNote"), false);
  assert.equal(batch.backendSubmitStarted, false);
});

test("XHS pre-read keeps batch pacing and resumes the interrupted note after verification", async () => {
  const urls = ["https://xhslink.com/a/one", "https://xhslink.com/a/two"];
  const state = { accountImportBatches: new Map() };
  const calls = [], delays = [];
  const verify = Object.assign(new Error("请验证"), { status: "VERIFY_REQUIRED" });
  const context = {
    S: state, intakeRows: () => urls, xhsOperationId: () => "operation",
    accountImportTier: () => ({ waveSize: 1, cooldown: [3000, 5000], interval: [400, 800] }),
    randomDelay: (_, min) => min, setTimeout: (resolve, delay) => { delays.push(delay); resolve(); },
    async requestDesktopShell(_platform, _action, _, { url, verifyRecovery }) {
      calls.push([url, verifyRecovery]);
      if (calls.length === 2) throw verify;
      return { note: { media_type: "image" } };
    },
  };
  const helper = functionSource("  function linksMayContainVideo(", "  function startXhsLinkImport(");
  const read = vm.runInNewContext(helper + "\nreadXhsIntakeNotes", context);
  await assert.rejects(read(urls, JSON.stringify(urls)), /完成验证后重新提交/);
  const notes = await read(urls, JSON.stringify(urls));
  assert.deepEqual(calls, [[urls[0], false], [urls[1], false], [urls[1], true]]);
  assert.deepEqual(delays, [3000, 3000]);
  assert.equal(notes.size, 2);
  assert.equal(state.xhsIntakePreRead, null);
});

test("desktop extraction keeps video identity when a declared video's address is missing", async () => {
  const shell = await readFile(new URL("../../desktop-shell/Program.cs", import.meta.url), "utf8");
  const script = shell.split('private const string NoteDetailScript = @"')[1]
    .split('})(/*TARGET_ID*/)";')[0].replaceAll('""', '"') + '})("note")';
  const value = JSON.parse(vm.runInNewContext(script, {
    location: { pathname: "/explore/note" },
    window: { __INITIAL_STATE__: { note: { noteDetailMap: { note: { note: {
      noteId: "note", type: "video", desc: "配文", imageList: [{ urlDefault: "https://cdn.example/cover.jpg" }],
    } } } } } },
    document: { querySelector: () => null },
  }));
  assert.equal(value.isVideo, true);
  assert.equal(value.video, "");
  assert.match(shell, /if \(videoNote && !videoValuePresent\)\s*return \(null, "video_missing"/);
});

test("XHS submits usable notes before classified failures can pause the batch", () => {
  const urls = ["one", "two", "three", "ready"].map((id) => "https://xhslink.com/a/" + id);
  const notes = new Map(urls.map((url, index) => [url, index < 3
    ? { error: new Error("无法读取") } : { note: { media_type: "image" } }]));
  const start = functionSource("  function startXhsLinkImport(", "  function xhsCandidateImported(");
  const run = vm.runInNewContext(start + "\nstartXhsLinkImport", {
    S: { accountImportBatches: new Map() }, window: { chrome: { webview: { postMessage() {} } } },
    xhsOperationId: () => "op", stateImportResume() {},
  });
  const batch = run(urls, { notes });
  assert.deepEqual(Array.from(batch.items, (item) => item.url), [urls[3], ...urls.slice(0, 3)]);
});

test("XHS pre-read marks shell recovery and waits before retrying the first link", async () => {
  const urls = ["https://xhslink.com/a/one"];
  const events = [];
  const context = {
    S: { accountImportBatches: new Map() }, intakeRows: () => urls, xhsOperationId: () => "operation",
    accountImportTier: () => ({ waveSize: 0, interval: [400, 800] }),
    randomDelay: (_, min) => min, setTimeout: (resolve, delay) => { events.push(delay); resolve(); },
    async requestDesktopShell(_platform, _action, _, payload) {
      assert.equal(payload.intakePreRead, true);
      events.push(payload.verifyRecovery);
      if (!payload.verifyRecovery) throw Object.assign(new Error("请验证"), { status: "VERIFY_REQUIRED" });
      return { note: { media_type: "image" } };
    },
  };
  const helper = functionSource("  function linksMayContainVideo(", "  function startXhsLinkImport(");
  const read = vm.runInNewContext(helper + "\nreadXhsIntakeNotes", context);
  await assert.rejects(read(urls, JSON.stringify(urls)), /完成验证后重新提交/);
  await read(urls, JSON.stringify(urls));
  assert.deepEqual(events, [false, 3000, true]);
  const shell = await readFile(new URL("../../desktop-shell/Program.cs", import.meta.url), "utf8");
  assert.match(shell, /if \(intakePreRead && \(result.Status == "VERIFY_REQUIRED" \|\| result.Status == "LOGIN_REQUIRED"\)[\s\S]*?ShowXhsWindow\(login\);/);
});
