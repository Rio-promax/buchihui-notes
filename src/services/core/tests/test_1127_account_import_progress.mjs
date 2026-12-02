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
  source.indexOf("  function renderAccountImport()")
);

function functionSource(startMarker, endMarker) {
  const start = source.indexOf(startMarker);
  const end = source.indexOf(endMarker, start);
  assert.notEqual(start, -1, `missing ${startMarker}`);
  assert.notEqual(end, -1, `missing ${endMarker}`);
  return source.slice(start, end);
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
  const filter = vm.runInNewContext(`${functionSource("  function visibleAccountImportCandidates(", "  function renderAccountImport()")}\nvisibleAccountImportCandidates`);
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
  await vm.runInNewContext(`(async () => { ${snapshotter}; ${submit}; await submitAccountImport(); })()`, {
    S: { accountImport: state, accountImportBatches: new Map() },
    performance, xhsOperationId: () => "test", accountImportCandidateKey: (_state, item) => item.id,
    trackUsage() {}, traceXhsFavorites() {}, syncXhsTaskStatus() {}, setInterval() {},
    renderAccountImport() {}, renderAccountImportProgress() {},
    async continueAccountImport(batch) {
      for (const item of batch.items) submitted.push(item.id);
    },
  });
  assert.deepEqual(submitted, ["video"]);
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
    async post() { throw new Error("POST must not be reached"); },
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
      if (options.post) return options.post(payload, { S, state, candidates, postCalls });
      assert.equal(payload.candidate_ids.join(","), "video:BV1");
      candidate.title = "刷新后的标题";
      candidate.url = "https://www.bilibili.com/video/NEW";
      return response;
    },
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
  await vm.runInNewContext(`(async () => { ${itemLabels}; ${snapshotter}; ${render}; ${submit}; await submitAccountImport(); ${retryRun} })()`, context);
  return { candidate, candidates, state, S, body, button, postCalls };
}

test("keeps the submitted title and URL and labels an accepted job as queued", async () => {
  const { candidate, body } = await submitBilibiliResponse({
    accepted: [{ job: { id: "job-1", state: "queued" }, reused: false }],
    skipped: [], failed: [],
  });

  assert.equal(candidate.duplicate_status, "queued");
  assert.match(body.innerHTML, /原始标题/);
  assert.match(body.innerHTML, /https:\/\/www\.bilibili\.com\/video\/BV1/);
  assert.match(body.innerHTML, /已入队/);
  assert.doesNotMatch(body.innerHTML, /已导入/);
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
    post: async (_payload, { postCalls: calls }) => calls.length === 1
      ? { accepted: [], skipped: [], failed: [{ url: candidates[0].url, reason: "明确失败" }] }
      : { accepted: [{ job: { id: "job-2", state: "queued" } }], skipped: [], failed: [] },
  });

  const batch = S.accountImportBatches.get("favorite");
  assert.deepEqual(postCalls, ["video:BV1", "video:BV2"]);
  assert.deepEqual(batch.items.map((item) => item.status), ["failed", "queued"]);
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
    post: async (_payload, { postCalls: calls }) => {
      if (calls.length === 1) return { accepted: [], skipped: [], failed: [{ url: candidates[0].url, reason: "第一次失败" }] };
      return { accepted: [{ job: { id: `job-${calls.length}`, state: "queued" } }], skipped: [], failed: [] };
    },
  });

  const batch = S.accountImportBatches.get("favorite");
  assert.deepEqual(postCalls, ["video:BV1", "video:BV2", "video:BV1"]);
  assert.equal(batch.total, 2);
  assert.equal(batch.created, 2);
  assert.equal(batch.processed, 2);
  assert.equal(batch.phase, "completed");
  assert.deepEqual(batch.items.map((item) => item.status), ["queued", "queued"]);
  assert.deepEqual(Array.from(batch.items[0].history), ["第一次失败"]);
});

test("stops the batch when the scan has expired and leaves later candidates unsubmitted", async () => {
  const candidates = [
    { candidate_id: "video:BV1", selectable: true, title: "视频一", url: "https://www.bilibili.com/video/BV1" },
    { candidate_id: "video:BV2", selectable: true, title: "视频二", url: "https://www.bilibili.com/video/BV2" },
    { candidate_id: "video:BV3", selectable: true, title: "视频三", url: "https://www.bilibili.com/video/BV3" },
  ];
  const { S, postCalls } = await submitBilibiliResponse(null, {
    candidates,
    post: async ({ candidate_ids: [id] }) => {
      if (id === candidates[0].candidate_id) {
        return { accepted: [], skipped: [], failed: [{ url: candidates[0].url, reason: "视频已删除" }] };
      }
      const error = new Error("扫描已过期");
      error.status = 404;
      error.detail = "scan_not_found";
      throw error;
    },
  });

  const batch = S.accountImportBatches.get("favorite");
  assert.deepEqual(postCalls, ["video:BV1", "video:BV2"]);
  assert.equal(batch.phase, "scan_expired");
  assert.deepEqual(batch.items.map((item) => item.status), ["failed", "not_submitted", "not_submitted"]);
  assert.match(batch.reason, /重新扫描/);
});

test("waits for the current response before stopping the remaining candidates", async () => {
  const candidates = [
    { candidate_id: "video:BV1", selectable: true, title: "视频一", url: "https://www.bilibili.com/video/BV1" },
    { candidate_id: "video:BV2", selectable: true, title: "视频二", url: "https://www.bilibili.com/video/BV2" },
  ];
  const { S, postCalls } = await submitBilibiliResponse(null, {
    candidates,
    post: async (_payload, context) => {
      context.S.accountImportBatches.get("favorite").stopRequested = true;
      return { accepted: [{ job: { id: "job-1", state: "queued" } }], skipped: [], failed: [] };
    },
  });

  const batch = S.accountImportBatches.get("favorite");
  assert.deepEqual(postCalls, ["video:BV1"]);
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
  assert.deepEqual(postCalls, ["video:BV1"]);
  assert.equal(batch.phase, "failed");
  assert.deepEqual(batch.items.map((item) => item.status), ["unknown", "not_submitted"]);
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
    async api() {
      return [
        { id: "job-other", source_url: item.url },
        { id: "job-current", source_url: item.url },
      ];
    },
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
  const context = {
    S,
    accountScanPath: (source) => `/imports/bilibili/${source}-scans`,
    async api(path) { assert.match(path, /watchlater-scans\/scan-1$/); return scans.shift(); },
    del() {}, renderAccountImport() {}, renderAccountImportProgress() {},
    setTimeout(callback) { callback(); return 1; },
  };

  await vm.runInNewContext(`(async () => { ${poll}; await pollAccountScan(S.accountImportBatches.get("watchlater").state, { scan_id: "scan-1", status: "running", poll_after_ms: 500 }); })()`, context);

  assert.equal(batch.phase, "scan_complete");
  assert.equal(batch.found, 10);
  assert.equal(batch.total, 20);
  assert.equal(state.step, "candidates");
  assert.equal(state.candidates.length, 1);
});

test("keeps earlier Bilibili failures visible when a later item pauses for platform limit", async () => {
  const candidates = [
    { candidate_id: "video:BV1", selectable: true, title: "视频一", url: "https://www.bilibili.com/video/BV1" },
    { candidate_id: "video:BV2", selectable: true, title: "视频二", url: "https://www.bilibili.com/video/BV2" },
  ];
  const { S, postCalls, state } = await submitBilibiliResponse(null, {
    candidates,
    post: async (_payload, { postCalls: calls }) => {
      if (calls.length === 1) return { accepted: [], skipped: [], failed: [{ url: candidates[0].url, reason: "明确失败" }] };
      const error = new Error("平台限制");
      error.status = 429;
      error.detail = "rate_limit";
      throw error;
    },
  });

  const batch = S.accountImportBatches.get("favorite");
  assert.deepEqual(postCalls, ["video:BV1", "video:BV2"]);
  assert.equal(batch.phase, "platform_limit");
  assert.equal(batch.failures.length, 1);
  assert.deepEqual(batch.items.map((item) => item.status), ["failed", "not_submitted"]);
  assert.equal(state.submitting, false);
});

test("resumes a Bilibili failed-only retry subset after platform limit", async () => {
  const candidates = [
    { candidate_id: "video:BV1", selectable: true, title: "视频一", url: "https://www.bilibili.com/video/BV1" },
    { candidate_id: "video:BV2", selectable: true, title: "视频二", url: "https://www.bilibili.com/video/BV2" },
    { candidate_id: "video:BV3", selectable: true, title: "视频三", url: "https://www.bilibili.com/video/BV3" },
  ];
  const { S, postCalls } = await submitBilibiliResponse(null, {
    candidates,
    retryAfterFirstRun: true,
    resumeAfterPause: true,
    post: async (_payload, { postCalls: calls }) => {
      if (calls.length === 1) return { accepted: [], skipped: [], failed: [{ url: candidates[0].url, reason: "一次失败" }] };
      if (calls.length === 2) return { accepted: [{ job: { id: "job-2", state: "queued" } }], skipped: [], failed: [] };
      if (calls.length === 3) return { accepted: [], skipped: [], failed: [{ url: candidates[2].url, reason: "一次失败" }] };
      if (calls.length === 4) {
        const error = new Error("平台限制");
        error.status = 429;
        throw error;
      }
      return { accepted: [{ job: { id: `job-${calls.length}`, state: "queued" } }], skipped: [], failed: [] };
    },
  });

  const batch = S.accountImportBatches.get("favorite");
  assert.deepEqual(postCalls, ["video:BV1", "video:BV2", "video:BV3", "video:BV1", "video:BV1", "video:BV3"]);
  assert.equal(batch.phase, "completed");
  assert.equal(batch.total, 3);
  assert.deepEqual(batch.items.map((item) => item.status), ["queued", "queued", "queued"]);
});

test("classifies a Bilibili 422 candidate rejection as explicit failure and continues", async () => {
  const candidates = [
    { candidate_id: "video:BV1", selectable: true, title: "视频一", url: "https://www.bilibili.com/video/BV1" },
    { candidate_id: "video:BV2", selectable: true, title: "视频二", url: "https://www.bilibili.com/video/BV2" },
  ];
  const { S, postCalls } = await submitBilibiliResponse(null, {
    candidates,
    post: async (_payload, { postCalls: calls }) => {
      if (calls.length === 1) {
        const error = new Error("候选不可导入");
        error.status = 422;
        error.detail = "candidate_not_selectable";
        throw error;
      }
      return { accepted: [{ job: { id: "job-2", state: "queued" } }], skipped: [], failed: [] };
    },
  });

  const batch = S.accountImportBatches.get("favorite");
  assert.deepEqual(postCalls, ["video:BV1", "video:BV2"]);
  assert.equal(batch.items[0].status, "failed");
  assert.equal(batch.items[1].status, "queued");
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
    S, renderAccountImportProgress() {},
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
    $: () => ({ hidden: true, classList: { toggle() {} } }),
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
    $: () => ({ hidden: true, classList: { toggle() {} } }),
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
    url, xhsNoteId: () => "abc", traceXhsFavorites() {},
    async requestDesktopShell(platform, action, _requestId, payload) {
      commands.push([platform, action, payload.currentPage, payload.url]);
      return { note: { url, text: "好看", title: "短笔记", image_urls: [] } };
    },
    async post(path, payload) {
      submissions.push([path, payload.xiaohongshu_source.url, payload.xiaohongshu_source.text, payload.strength]);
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
    ["xiaohongshu", "read_note_link", true, url],
    ["xiaohongshu", "read_note_link", false, url],
  ]);
  assert.deepEqual(submissions, Array.from({ length: 2 }, () => ["/imports/local", url, "好看", "deep"]));
});

test("submitting only XHS links hands off to background progress without public-page queries", async () => {
  const submit = functionSource("  async function intakeSubmit()", "  function accountImportCandidateKey(");
  const url = "https://xhslink.com/a/example";
  const input = { value: url };
  const started = [];
  const context = {
    S: { intakeTab: "link" },
    $: () => input, intakeRows: () => [url], isXhsIntakeLink: () => true,
    summaryConfig: () => ({ strength: "quick" }),
    invalidateIntakePreview() {}, renderIntakeCount() {},
    startXhsLinkImport(urls, options) { started.push([urls[0], options.settings.strength]); },
    async post() { assert.fail("XHS links must not use public-page queries"); },
  };
  await vm.runInNewContext(`(async () => { ${submit}; await intakeSubmit(); })()`, context);
  assert.deepEqual(started, [[url, "quick"]]);
  assert.equal(input.value, "");
});

test("XHS local import distinguishes pre-enqueue validation from lost responses", async () => {
  const importer = functionSource("  async function importXhsCandidate(", "  async function submitAccountImport(");
  for (const status of [422, undefined]) {
    const error = Object.assign(new Error("导入请求失败"), { status });
    const batch = {};
    const context = {
      batch,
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
    $: () => ({ hidden: true, classList: { toggle() {} } }),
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
    $: () => ({ hidden: true, classList: { toggle() {} } }),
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
  const context = { S, renderAccountImportProgress() {}, stateImportResume: async (value) => { resumed = value; } };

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
