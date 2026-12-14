import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import vm from "node:vm";

const app = await readFile(new URL("../app/ui/app.js", import.meta.url), "utf8");
const html = await readFile(new URL("../app/ui/index.html", import.meta.url), "utf8");
const css = await readFile(new URL("../app/ui/style.css", import.meta.url), "utf8");
const shell = await readFile(new URL("../../desktop-shell/Program.cs", import.meta.url), "utf8");

function section(source, startMarker, endMarker) {
  const start = source.indexOf(startMarker);
  const end = source.indexOf(endMarker, start);
  assert.notEqual(start, -1, `missing ${startMarker}`);
  assert.notEqual(end, -1, `missing ${endMarker}`);
  return source.slice(start, end);
}

test("R9 extracts and merges XHS access tokens without logging them", () => {
  assert.match(shell, /xsec_source/);
  assert.match(shell, /XsecToken = token/);
  assert.match(shell, /XsecSource = FirstString\(item, "xsecSource"\)/);
  const merge = section(shell, "private void MergeFavoriteCandidatesLocked(", "private void ApplyObservedXsecSourceLocked(");
  assert.match(merge, /candidate\.HasOriginalDomUrl/);
  assert.match(merge, /BuildFavoriteNoteUrl\(candidate\.Id, candidate\.XsecToken, candidate\.XsecSource\)/);
  assert.match(merge, /previous\.XsecToken\s*=\s*candidate\.XsecToken/);
  assert.match(merge, /previous\.XsecSource\s*=\s*candidate\.XsecSource/);
  assert.match(merge, /BuildFavoriteNoteUrl\(previous\.Id, previous\.XsecToken, previous\.XsecSource\)/);
  assert.match(merge, /_favoriteScanPendingDelta\.Add\(previous\)/);
  assert.doesNotMatch(merge, /Trace\.[^\n]*XsecToken/);
  assert.doesNotMatch(shell, /pc_collect/);
});

test("R9 reads xsec_source from a native favorite card URL", () => {
  const source = shell.match(/private const string FavoriteNoteDomScript = @"([\s\S]*?)";\s*private const string FavoritePageProbeScript/);
  assert.ok(source);
  const script = source[1].replaceAll('""', '"');
  const anchor = {
    href: "https://www.xiaohongshu.com/user/profile/user123/note123?xsec_token=token123&xsec_source=pc_user",
    getAttribute: () => "/user/profile/user123/note123?xsec_token=token123&xsec_source=pc_user",
    getBoundingClientRect: () => ({ width: 10, height: 10 }),
  };
  const card = {
    querySelectorAll: () => [anchor],
    querySelector: () => null,
  };
  const result = vm.runInNewContext(script, {
    URL,
    location: { href: "https://www.xiaohongshu.com/user/profile/user123?tab=collect" },
    document: { querySelectorAll: () => [card] },
    getComputedStyle: () => ({ display: "block", visibility: "visible", opacity: "1" }),
  });
  assert.equal(JSON.parse(result)[0].xsecSource, "pc_user");
});

test("R10 uses tokenized direct links and stops on risk or QR outcomes", () => {
  const read = section(shell, "public async Task<XhsSessionResult> ReadNoteAsync(", "private async Task<bool> EnsureFavoriteCollectionAsync(");
  assert.match(read, /bool hasDirectLink = HasFavoriteDirectAccessUrl\(url\)/);
  assert.match(read, /statusCode == 401 \|\| statusCode == 403/);
  assert.match(read, /if \(candidateIndex < 40\)/);
  const nativeOpen = section(shell, "private async Task<(string ListState, bool? CardFound)> OpenFavoriteNoteAsync(", "private async Task<string> CaptureFavoriteListStateAsync(");
  assert.match(nativeOpen, /attempt < 8/);
  const riskCheck = read.indexOf('new XhsSessionResult("LOGIN_REQUIRED"');
  const verifyCheck = read.indexOf('new XhsSessionResult("VERIFY_REQUIRED"');
  const limitCheck = read.indexOf('new XhsSessionResult("PLATFORM_LIMIT"');
  const fallback = read.indexOf("OpenFavoriteNoteAsync(noteId");
  assert.ok(riskCheck >= 0 && riskCheck < verifyCheck && verifyCheck < limitCheck && limitCheck < fallback);
  const intervention = section(shell, "private async Task<XhsSessionResult> FavoriteReadInterventionAsync(", "private async Task<bool> EnsureFavoriteCollectionAsync(");
  assert.match(intervention, /PHONE_QR_PROMPT/);
  assert.match(intervention, /observation: "phone_qr_prompt"/);
  const nativeRead = read.slice(read.indexOf("for (int attempt", fallback));
  assert.ok(nativeRead.indexOf("if (blocked != null) return blocked") < nativeRead.indexOf("RestoreFavoriteListAsync"));
  assert.doesNotMatch(read, /xsec_token[^\n]*Trace\.Log/);
});

test("R10 surfaces 412 and 429 from fallback collection navigation", () => {
  const ensure = section(shell, "private async Task<bool> EnsureFavoriteCollectionAsync(", "private bool IsExpectedFavoriteCollectionPage(");
  assert.match(ensure, /Action<int> observeHttpStatus = status =>/);
  assert.match(ensure, /NavigateAndWaitAsync\(collectionUrl, onHttpStatus: observeHttpStatus\)/);
  assert.match(ensure, /status\s*==\s*412\s*\|\|\s*status\s*==\s*429/);
  assert.match(ensure, /ClickFavoriteAlbumLinkAsync\(collectionUrl, album\.AbsolutePath, null, observeHttpStatus\)/);
  const albumClick = section(shell, "private async Task<bool> ClickFavoriteAlbumLinkAsync(", "private static bool TryResolveFavoriteAlbum(");
  assert.match(albumClick, /NavigationCompletedEventArgs/);
  assert.match(albumClick, /onHttpStatus\?\.Invoke\(args\.HttpStatusCode\)/);
  const intervention = section(shell, "private async Task<XhsSessionResult> FavoriteReadInterventionAsync(", "private async Task<bool> EnsureFavoriteCollectionAsync(");
  assert.match(intervention, /httpStatus == 401 \|\| httpStatus == 403/);
  assert.match(intervention, /httpStatus == 412 \|\| httpStatus == 429/);
  const read = section(shell, "public async Task<XhsSessionResult> ReadNoteAsync(", "private async Task<bool> EnsureFavoriteCollectionAsync(");
  assert.ok(read.indexOf("if (!await EnsureFavoriteCollectionAsync")
    < read.indexOf("FavoriteReadInterventionAsync(httpStatus: collectionStatusCode)"));
});

test("R11 delay tiers match selected batch size and waits stay interruptible", async () => {
  const tierSource = section(app, "  function accountImportTier(", "  function randomDelay(");
  const getTier = vm.runInNewContext(`(() => { ${tierSource}; return accountImportTier; })()`);
  assert.deepEqual(JSON.parse(JSON.stringify(getTier(25))), { name: "T1", interval: [400, 800], waveSize: 0, cooldown: [0, 0] });
  assert.deepEqual(JSON.parse(JSON.stringify(getTier(26))), { name: "T2", interval: [2000, 3500], waveSize: 15, cooldown: [8000, 12000] });
  assert.deepEqual(JSON.parse(JSON.stringify(getTier(60))).interval, [2000, 3500]);
  assert.deepEqual(JSON.parse(JSON.stringify(getTier(61))), { name: "T3", interval: [3000, 5000], waveSize: 20, cooldown: [15000, 25000] });

  let now = 0;
  class FakeDate extends Date { static now() { return now; } }
  const delaySource = section(app, "  async function waitAccountImportDelay(", "  function lowerAccountImportTier(");
  const wait = vm.runInNewContext(`(() => { ${delaySource}; return waitAccountImportDelay; })()`, { Date: FakeDate, renderAccountImportProgress() {} });
  const steps = [];
  const batch = { waitForDelay: async (step) => { steps.push(step); now += step; } };
  assert.equal(await wait(batch, 800), true);
  assert.ok(steps.every((step) => step <= 250));
  const interrupted = { pauseRequested: false, waitForDelay: async () => { interrupted.pauseRequested = true; } };
  now = 0;
  assert.equal(await wait(interrupted, 500), false);
  assert.match(app, /activeBatch\?\.phase === "cooling" && activeBatch\.cooldownLabel \? `冷却中 · 剩余 \$\{activeBatch\.cooldownRemaining \|\| 0\} 秒`/);
  assert.match(app, /batch\.phase === "cooling" && batch\.cooldownLabel \? `冷却中 · 剩余 \$\{batch\.cooldownRemaining \|\| 0\} 秒`/);
});

test("R11 pause control interrupts a wave cooldown", () => {
  const batch = { source: "xiaohongshu", items: [], phase: "cooling" };
  const toggle = vm.runInNewContext(
    `(${section(app, "function toggleXhsTask(", "  function stateImportResume(")})`,
    {
      S: { accountImportBatches: new Map([["xiaohongshu", batch]]) },
      findXhsTask: () => batch,
      syncXhsTaskStatus() {}, renderAccountImport() {}, renderAccountImportProgress() {},
    },
  );
  toggle();
  assert.equal(batch.pauseRequested, true);
  assert.equal(batch.phase, "pausing");
});

test("R12 emits scan deltas by count or elapsed time and avoids duplicate DOM scrolling", () => {
  assert.match(shell, /_favoriteScanPendingDelta\.Count < 30/);
  assert.match(shell, /now - _favoriteScanProgressLastSentAt < 800/);
  assert.match(shell, /FavoriteScanProgress\?\.Invoke\(requestId, delta, afterCount\)/);
  const scan = section(shell, "public async Task<XhsSessionResult> ScanFavoritesAsync(", "private async Task<XhsSessionResult> FinishFavoriteScan(");
  assert.match(scan, /ReadFavoriteNotesFromDomAsync\(requestId, false\)/);
});

test("R13 keeps intervention recovery on the current page and supports QR skip", () => {
  assert.match(shell, /check_session_current/);
  assert.match(shell, /PHONE_QR_PROMPT/);
  assert.match(app, /account-import-intervention-skip/);
  assert.match(app, /batch\.interventionObservation !== "phone_qr_prompt"/);
  const resume = section(app, "  async function resumeXhsImportIntervention(", "  \/\* ------------------------- 图二：任务");
  assert.match(resume, /check_session_current/);
  assert.match(resume, /verifyRecovery: true/);
  assert.match(resume, /lowerAccountImportTier/);
  assert.match(app, /event\.key === "Escape" && !\$\("#xhs-import-reminder"\)\.hidden/);
});

test("R13 resume and QR skip act on the active retry item", async () => {
  const other = { url: "other", status: "queued" };
  const blocked = { url: "blocked", status: "pending", sourceItem: {} };
  const batch = {
    items: [other, blocked], retryItems: [blocked], retryRun: true,
    nextIndex: 0, processed: 2, failures: [], phase: "needs_verification",
    rateTier: "T1", interventionObservation: "phone_qr_prompt", operationId: "operation-resume",
  };
  const calls = [];
  const context = {
    S: { accountImportBatches: new Map([["xiaohongshu", batch]]) },
    isXhsTaskRegistered: () => true,
    xhsImportReminder: { batch, kind: batch.phase },
    requestDesktopShell: async (_platform, action, _onRequestId, payload) => calls.push([action, payload]),
    lowerAccountImportTier: () => "T2", xhsOperationId: () => "new-run",
    renderXhsImportReminder() {}, renderAccountImportProgress() {},
    closeXhsImportReminder() {}, sendXhsShellCommand() {}, stateImportResume() {},
  };
  const resume = vm.runInNewContext(
    `(${section(app, "async function resumeXhsImportIntervention(", "  /* ------------------------- 图二：任务")})`,
    context,
  );
  await resume();
  assert.deepEqual(calls.map(([action, payload]) => [action, payload.url, payload.operationId]), [
    ["check_session_current", undefined, undefined], ["read_note_link", "blocked", "operation-resume"],
  ]);
  assert.equal(batch.recoveryPending, true);

  batch.phase = "needs_verification";
  const skip = section(app, 'case "account-import-intervention-skip":', 'case "account-import-intervention-next":');
  vm.runInNewContext(`(() => { switch ("account-import-intervention-skip") { ${skip} } })()`, context);
  assert.equal(other.status, "queued");
  assert.equal(blocked.status, "failed");
  assert.equal(blocked.importError.stage, "笔记读取失败");
  assert.equal(blocked.importError.label, "仅限 App 查看");
  assert.equal(batch.nextIndex, 1);
  assert.equal(batch.processed, 2);
});

test("R13 skips a QR prompt for linkImport items without sourceItem", () => {
  const item = {
    key: "https://xhs.test/note", candidateId: "https://xhs.test/note", title: "单链接笔记",
    url: "https://xhs.test/note", status: "pending", duplicate_status: "new",
  };
  const batch = {
    items: [item], linkImport: true, nextIndex: 0, processed: 0, failures: [],
    phase: "needs_verification", interventionObservation: "phone_qr_prompt",
  };
  const context = {
    S: { accountImportBatches: new Map([["xiaohongshu", batch]]) },
    xhsImportReminder: { batch, kind: batch.phase },
    findXhsImportBatch: () => batch,
    closeXhsImportReminder() {},
    sendXhsShellCommand() {},
    stateImportResume() {},
  };
  const skip = section(app, 'case "account-import-intervention-skip":', 'case "account-import-intervention-next":');

  assert.doesNotThrow(() => {
    vm.runInNewContext(`(() => { switch ("account-import-intervention-skip") { ${skip} } })()`, context);
  });
  assert.equal(item.importError.label, "仅限 App 查看");
  assert.equal(item.duplicate_status, "failed");
  assert.equal(batch.nextIndex, 1);
});

test("R11 stop during an in-flight risk response preserves stop and remainder states", async () => {
  const worker = section(app, "  async function continueAccountImport(", "  function accountImportTier(");
  const makeBatch = () => {
    const items = ["note-1", "note-2"].map((key) => ({
      key, candidateId: key, title: key, url: `https://xhs.test/${key}`, status: "pending",
      originalDuplicateStatus: "new", sourceItem: { duplicate_status: "new" },
    }));
    const state = { source: "xiaohongshu", selected: new Set(), submitting: true };
    const batch = {
      source: state.source, state, items, nextIndex: 0, total: 2, processed: 0,
      created: 0, reused: 0, failures: [], phase: "importing", operationId: "op-1",
    };
    return { state, batch, items };
  };
  for (const uncertain of [false, true]) {
    const { state, batch, items } = makeBatch();
    const context = {
      S: { accountImportBatches: new Map([["xiaohongshu", batch]]), route: "intake" },
      performance: { now: () => 100 }, accountImportCandidateKey: (_state, item) => item.key,
      accountImportTier: () => ({ name: "T1", interval: [0, 0], waveSize: 0, cooldown: [0, 0] }),
      importXhsCandidate: async (_state, _item, _operationId, activeBatch) => {
        activeBatch.stopRequested = true;
        activeBatch.backendSubmitUncertain = uncertain;
        const error = new Error("平台暂时限制读取");
        error.status = 429;
        throw error;
      },
      syncXhsTaskStatus() {}, renderAccountImport() {}, renderAccountImportProgress() {},
      traceXhsFavorites() {}, trackUsage() {}, showXhsImportReminder() {}, toast() {},
    };
    const run = vm.runInNewContext(`(() => { ${worker}; return continueAccountImport; })()`, context);
    await run(batch);
    assert.equal(batch.phase, "stopped");
    assert.equal(items[0].status, uncertain ? "unknown" : "not_submitted");
    assert.equal(items[1].status, "not_submitted");
    assert.equal(items[0].sourceItem.duplicate_status, uncertain ? "unknown" : "new");
  }
});

test("R13 keeps the existing import batch during a rescan and binds the scan separately", () => {
  const rescan = section(app, 'case "account-import-rescan":', 'case "account-import-batch-confirm":');
  const xhsBranch = rescan.slice(rescan.indexOf('if (source === "xiaohongshu")'), rescan.indexOf("} else {"));
  assert.doesNotMatch(xhsBranch, /S\.accountImportBatches\.delete\(source\)/);
  assert.match(xhsBranch, /S\.accountImportRescanBatch = batch/);
  assert.match(app, /function xhsScanTaskKey\(state\)/);
  assert.match(app, /function refreshXhsImportBatch\(batch, candidates\)/);
});

test("R13 rescan retries refreshed failures and pending notes without replaying completed items", () => {
  const helperSource = section(app, "  function xhsScanTaskKey(", "  function xhsTaskKey(");
  const finishSource = section(app, "  function finishXhsScanTask(", "  function refreshXhsImportBatch(");
  const taskMap = new Map();
  const finish = vm.runInNewContext(`(() => { ${helperSource}; ${finishSource}; return finishXhsScanTask; })()`, {
    S: { accountImportBatches: taskMap }, clearInterval() {}, refreshXhsImportBatch() {}, renderAccountImportProgress() {},
  });
  const failedOne = { id: "note-1", candidateId: "note-1", url: "old-url-1", status: "failed", reason: "读取失败一",
    importError: { stage: "笔记读取失败", label: "未读到正文" }, history: [], originalDuplicateStatus: "new",
    sourceItem: { url: "old-url-1", duplicate_status: "failed" } };
  const completed = { id: "note-2", candidateId: "note-2", url: "completed-url", status: "queued", sourceItem: { url: "completed-url" } };
  const failedThree = { id: "note-3", candidateId: "note-3", url: "old-url-3", status: "failed", reason: "读取失败三",
    importError: { stage: "笔记读取失败", label: "未找到卡片" }, history: [], originalDuplicateStatus: "new",
    sourceItem: { url: "old-url-3", duplicate_status: "failed" } };
  const pending = { id: "note-4", candidateId: "note-4", url: "old-url-4", status: "pending", originalDuplicateStatus: "new",
    sourceItem: { url: "old-url-4", duplicate_status: "new" } };
  const batch = { source: "xiaohongshu", state: { source: "xiaohongshu" }, items: [failedOne, completed, failedThree, pending],
    failures: [{ candidateId: "note-1" }, { candidateId: "note-3" }], nextIndex: 3, processed: 3, total: 4,
    phase: "consecutive_failures", rescanInProgress: true, retryItems: null, retryRun: true };
  const task = { taskId: "scan-1", scope: "notes", progressTimer: null };
  const state = { source: "xiaohongshu", rescanBatch: batch, xhsScanTask: task, candidates: [] };
  taskMap.set("xiaohongshu", batch);
  taskMap.set("xiaohongshu:rescan", task);
  finish(state, { status: "PARTIAL", message: "扫描失败" });
  assert.equal(taskMap.get("xiaohongshu"), batch);
  assert.equal(taskMap.get("xiaohongshu:rescan"), task);
  assert.equal(failedOne.status, "failed");
  assert.equal(batch.rescanInProgress, false);

  const refreshSource = section(app, "  function refreshXhsImportBatch(", "  async function finishXhsScanAuthResult(");
  const refresh = vm.runInNewContext(`(() => { ${refreshSource}; return refreshXhsImportBatch; })()`, {
    xhsNoteId: () => "", renderAccountImportProgress() {},
  });
  refresh(batch, [
    { id: "note-1", url: "fresh-url-1" }, { id: "note-2", url: "new-completed-url" },
    { id: "note-3", url: "fresh-url-3" }, { id: "note-4", url: "fresh-url-4" },
  ]);
  assert.equal(failedOne.url, "fresh-url-1");
  assert.equal(failedOne.sourceItem.url, "fresh-url-1");
  assert.equal(failedOne.status, "pending");
  assert.equal(failedOne.importError, null);
  assert.equal(failedOne.sourceItem.importError, null);
  assert.equal(failedOne.history[0], "读取失败一");
  assert.equal(completed.url, "completed-url");
  assert.equal(failedThree.url, "fresh-url-3");
  assert.equal(failedThree.status, "pending");
  assert.equal(failedThree.importError, null);
  assert.equal(failedThree.sourceItem.importError, null);
  assert.equal(pending.url, "fresh-url-4");
  assert.deepEqual(batch.failures, []);
  assert.equal(batch.nextIndex, 0);
  assert.equal(batch.phase, "paused");
  assert.equal(batch.retryRun, false);
  assert.deepEqual(batch.retryItems.map((item) => item.candidateId), ["note-1", "note-3", "note-4"]);
  assert.equal(batch.processed, 1);
  assert.equal(batch.total, 4);
});

test("R13 explicit end cancels a concurrent rescan without deleting the ended batch", () => {
  const endCase = section(app, 'case "account-import-xhs-end":', 'case "account-import-wave-continue":');
  const batch = { source: "xiaohongshu", taskId: "import-1", state: { source: "xiaohongshu" }, items: [],
    retryItems: null, nextIndex: 0, phase: "consecutive_failures", reason: "", rescanInProgress: true,
    rescanTaskId: "scan-1", failures: [], stopRequested: false };
  const scanState = { source: "xiaohongshu", shellRequestId: "request-1" };
  const task = { source: "xiaohongshu", taskId: "scan-1", runId: "request-1", state: scanState,
    phase: "scanning", progressTimer: null };
  scanState.xhsScanTask = task;
  const taskMap = new Map([["xiaohongshu", batch], ["xiaohongshu:rescan", task]]);
  const messages = [];
  const context = {
    S: { accountImportBatches: taskMap, accountImport: scanState }, target: { dataset: { taskId: "import-1" } },
    xhsImportReminder: { batch, kind: "consecutive_failures" }, findXhsImportBatch: () => batch,
    findXhsTask: () => task, xhsTaskKey: () => "xiaohongshu:rescan", clearInterval() {},
    closeXhsImportReminder() {}, syncXhsTaskStatus() {}, renderAccountImport() {}, renderAccountImportProgress() {},
    window: { chrome: { webview: { postMessage: (message) => messages.push(message) } } },
    shellRequestSeq: 0,
  };
  const cancelSource = section(app, "  function cancelXhsRescan(", "  async function finishXhsScanAuthResult(");
  context.cancelXhsRescan = vm.runInNewContext(`(() => { ${cancelSource}; return cancelXhsRescan; })()`, context);
  vm.runInNewContext(`(() => { switch ("account-import-xhs-end") { ${endCase} } })()`, context);
  assert.equal(batch.phase, "stopped");
  assert.equal(task.cancelled, true);
  assert.equal(taskMap.get("xiaohongshu"), batch);
  assert.equal(taskMap.has("xiaohongshu:rescan"), false);
  assert.equal(context.S.accountImport, null);
  assert.equal(messages[0].action, "cancel_favorites");
});

test("R13 does not submit refreshed rescan candidates as a new batch", () => {
  const submit = section(app, "async function submitAccountImport()", "function accountImportTier(");
  const guard = submit.indexOf("if (state.rescanBatch)");
  assert.ok(guard >= 0);
  assert.ok(guard < submit.indexOf("S.accountImportBatches.set(state.source, batch)"));
});

test("R13 terminating the rescan cancels only the rescan and preserves the import batch", () => {
  const terminateSource = section(app, "  function terminateAccountImport()", "  function beginBilibiliScanProgress(");
  const original = { source: "xiaohongshu", phase: "consecutive_failures", items: [], rescanInProgress: true };
  const scanState = { source: "xiaohongshu", rescanBatch: original };
  let cancelled = false;
  const context = {
    S: { accountImport: scanState, accountImportBatches: new Map([["xiaohongshu", original]]) },
    $: () => ({ hidden: false }),
    cancelXhsRescan: (batch) => { cancelled = batch === original; batch.rescanInProgress = false; },
    renderAccountImport() {}, renderAccountImportProgress() {},
  };
  const terminate = vm.runInNewContext(`(() => { ${terminateSource}; return terminateAccountImport; })()`, context);
  terminate();
  assert.equal(cancelled, true);
  assert.equal(original.phase, "consecutive_failures");
  assert.equal(original.stopRequested, undefined);
  assert.equal(context.S.accountImport, null);
});

test("R14 keeps a successfully backgrounded scan available to reopen", () => {
  const keys = section(app, "  function xhsScanTaskKey(", "  function xhsTaskKey(");
  const finishSource = section(app, "  function finishXhsScanTask(", "  function refreshXhsImportBatch(");
  const taskMap = new Map();
  const finish = vm.runInNewContext(`(() => { ${keys}; ${finishSource}; return finishXhsScanTask; })()`, {
    S: { accountImport: null, accountImportBatches: taskMap },
    clearInterval() {}, refreshXhsImportBatch() {}, renderAccountImportProgress() {},
  });
  const task = { taskId: "scan-1", phase: "scanning", scope: "notes", progressTimer: null };
  const state = { source: "xiaohongshu", step: "candidates", candidates: [{ id: "note-1" }], xhsScanTask: task };
  taskMap.set("xiaohongshu", task);
  finish(state, { status: "CONNECTED", message: "扫描完成" });
  assert.equal(task.phase, "scan_complete");
  assert.equal(taskMap.get("xiaohongshu"), task);
});

test("R16 refreshes the detail resummary status until the job reaches a terminal state", () => {
  const watcher = section(app, "  function watchResummarizeJob(", "  function renderResummarizeStatus(");
  const submit = section(app, "  async function submitRestyle(", "  /* R13：来源链接");
  assert.match(submit, /watchResummarizeJob\(S\.restyleJobId\)/);
  assert.match(watcher, /refresh\("jobs"\)/);
  assert.match(watcher, /completed/);
  assert.match(watcher, /failed/);
  assert.match(watcher, /cancelled/);
});

test("R14 keeps the progress capsule global and removes automatic completion expiry", () => {
  assert.ok(html.indexOf("</main>") < html.indexOf('id="account-import-progress"'));
  assert.match(css, /\.account-import-progress\s*\{[^}]*position:\s*fixed/s);
  assert.doesNotMatch(app, /completedTimer\s*=\s*setTimeout/);
  const close = section(app, "  function closeAccountImport(", "  function beginBilibiliScanProgress(");
  assert.match(close, /if \(active && !force\)/);
  assert.match(close, /account-import-close-confirm/);
  assert.match(close, /function backgroundAccountImport\(\)/);
  assert.match(close, /function terminateAccountImport\(\)/);
});

test("R15 exposes applied Q&A scope and routes local files through the shared submit", () => {
  const note = html.slice(html.indexOf('id="ask-scope-note"') - 120, html.indexOf('id="ask-scope-note"') + 100);
  assert.doesNotMatch(note, /visually-hidden/);
  assert.match(app, /function updateScopeSummary\(\)/);
  assert.match(app, /applyButton\?\.classList\.toggle\("is-pending", pending\)/);
  assert.match(app, /if \(S\.intakeTab === "local"\) return submitLocalFiles\(\)/);
  assert.match(html, /data-act="intake-submit"/);
  assert.doesNotMatch(html, /data-act="intake-local"/);
  assert.match(html, /id="intake-local-files"/);
  assert.match(app, /function requestSettingsDiscard\(/);
  assert.match(app, /if \(settingsFormIsDirty\(\)\)/);
  assert.match(app, /ask-archive-open/);
  assert.match(app, /toast\([^\n]*归档/s);
});

test("R16 uses full queue order, protects triage results, and persists theme choice", () => {
  assert.match(app, /options\.zone === 0 && state\.key === "waiting"/);
  assert.ok(app.includes("S.queue.items.findIndex((item) => String(item.job_id || item.id)"));
  assert.match(app, /chev-right/);
  assert.ok(app.includes('requestConfirmation("返回上一步将清除本轮分拣结果。", "返回上一步", returnToSetup)'));
  assert.ok(app.includes('localStorage.setItem("kb.theme", S.uiTheme)'));
  assert.ok(app.includes('localStorage.getItem("kb.theme")'));
  assert.match(html, /id="doc-edit-btn"[^>]*>编辑简介/);
  assert.match(html, /id="doc-resummarize-status"/);
  assert.ok(app.includes('S.queue.items.findIndex((item) => String(item.job_id || item.id) === String(card.dataset.dragJob))'));
  assert.doesNotMatch(html, /提交前检查/);
});

test("settings dirty comparison ignores blank saved secrets and catches edited fields", () => {
  const snapshotSource = section(app, "  function currentSettingsFormSnapshot(", "  function acceptSettingsSnapshotValue(");
  const inputs = [
    { dataset: { settingKey: "summary_api_key" }, type: "password", value: "" },
    { dataset: { settingKey: "summary_model" }, type: "text", value: "model-a" },
  ];
  const pane = {};
  const context = {
    S: { settingsSection: "model", settings: {} },
    $: () => pane,
    $$: () => inputs,
  };
  const helpers = vm.runInNewContext(`(() => { ${snapshotSource}; ${section(app, "  function settingsFormIsDirty(", "  function renderSettingsPane(")}; return { currentSettingsFormSnapshot, settingsFormIsDirty }; })()`, context);
  context.S.settingsFormSnapshot = JSON.parse(JSON.stringify(helpers.currentSettingsFormSnapshot()));
  assert.equal(helpers.settingsFormIsDirty(), false);
  inputs[1].value = "model-b";
  assert.equal(helpers.settingsFormIsDirty(), true);
});
