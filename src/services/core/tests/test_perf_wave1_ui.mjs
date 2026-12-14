import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import vm from "node:vm";

const uiDir = new URL("../app/ui/", import.meta.url);
const source = await readFile(new URL("app.js", uiDir), "utf8");
const css = await readFile(new URL("style.css", uiDir), "utf8");

test("content snapshots expose bounded cache and revision invalidation operations", () => {
  for (const operation of [
    "getValidContentSnapshot",
    "putContentSnapshot",
    "patchContentInMemory",
    "invalidateContentSnapshots",
  ]) {
    assert.match(source, new RegExp(`function ${operation}\\(`));
  }
  assert.match(source, /historyById\s*:/);
  assert.match(source, /historyVersion\s*:/);
  assert.match(source, /content\.starred/);
  assert.match(source, /CONTENT_CACHE_MAX_ENTRIES\s*=\s*20/);
  assert.match(source, /CONTENT_CACHE_TTL_MS\s*=\s*5\s*\*\s*60\s*\*\s*1000/);
});

test("job list signature includes visible fields and queue order", () => {
  const start = source.indexOf("  function jobsSignature() {");
  const end = source.indexOf("\n  async function jobsWatchTick", start);
  assert.ok(start >= 0 && end > start, "jobsSignature must remain a named boundary");
  const body = source.slice(start, end);
  for (const field of [
    "id", "state", "execution_state", "status", "progress", "checkpoint",
    "error_code", "error_message", "failure_stage", "recovery_suggestion",
    "title", "content_title", "content_platform", "thumbnail_url", "content_id",
    "source_url", "archive_path", "created_at", "content_created_at", "updated_at",
    "queue_position", "asr_skipped", "asr_skipped_reason", "stage_results",
    "embedded_state", "collection_id", "collection_title", "job_id", "active_job_id",
  ]) {
    assert.ok(body.includes(field), `job signature must include ${field}`);
  }
});

test("account import DOM lookup is indexed and batch acceptance does not await job refresh", () => {
  const renderStart = source.indexOf("  function renderAccountImport(");
  const renderEnd = source.indexOf("\n  function ", renderStart + 10);
  assert.ok(renderStart >= 0 && renderEnd > renderStart);
  const render = source.slice(renderStart, renderEnd);
  assert.match(render, /new Map\(/);
  assert.doesNotMatch(render, /candidates\.find\(/);

  const submitStart = source.indexOf("  async function submitAccountImport(");
  const submitEnd = source.indexOf("\n  async function ", submitStart + 10);
  assert.ok(submitStart >= 0 && submitEnd > submitStart);
  const submit = source.slice(submitStart, submitEnd);
  assert.match(submit, /void syncJobsAfterMutation\(/);
  assert.ok(submit.indexOf("toast(") < submit.indexOf("void syncJobsAfterMutation("));

  const scanStart = source.indexOf("  async function pollAccountScan(state, accepted) {");
  const scanEnd = source.indexOf("\n  async function startFavoriteScan", scanStart);
  const scan = source.slice(scanStart, scanEnd);
  assert.match(scan, /if \(!previous\.length\) return incoming \|\| \[\];/);
  assert.match(scan, /if \(renderSignature !== state\.scanRenderSignature\)\s*\{\s*renderAccountImport\(renderSignature\);/);
});

test("task refresh restores the toolbar after a changed-signature redraw", () => {
  const start = source.indexOf("  async function syncJobsAfterMutation(options = {}) {");
  const end = source.indexOf("\n  async function syncLibraryData", start);
  assert.ok(start >= 0 && end > start, "syncJobsAfterMutation must remain a named boundary");
  const helper = source.slice(start, end);
  assert.match(helper, /finally \{[\s\S]*S\.jobsRefreshing = false;[\s\S]*if \(S\.route === "tasks"\) renderJobsToolbar\(\);/);
});

test("motion tokens and reduced-motion rules are present without weakening hidden", () => {
  for (const token of [
    "--dur-press: 90ms",
    "--dur-fast: 140ms",
    "--dur-dialog: 170ms",
    "--dur-fade: 120ms",
    "--ease-out-snappy",
    "--ease-standard",
    "--scale-press: .98",
    "--scale-dialog: .97",
  ]) {
    assert.ok(css.includes(token), `missing motion token ${token}`);
  }
  assert.match(css, /\[hidden\]\s*\{[^}]*display:\s*none\s*!important/s);
  assert.doesNotMatch(css, /\.screen:not\(\[hidden\]\)\s*\{[^}]*animation:/);
  assert.match(css, /\.restyle:not\(\[hidden\]\) \.restyle__dialog/);
  assert.match(css, /button:not\(:disabled\):active[^}]*var\(--scale-press\)/);
  assert.match(css, /\.cover__img\.is-cached\s*\{\s*transition:\s*none/s);
  assert.match(css, /\.quick-item__thumb\.is-cached\s*\{\s*transition:\s*none/s);
  assert.match(source, /performance\.getEntriesByName\(this\.currentSrc\)/);
  assert.match(css, /@media\s*\(prefers-reduced-motion:\s*reduce\)/);
  new vm.Script(source, { filename: "app.js" });
});

test("local DOM updates avoid full list rebuilds and mark cached thumbnails", async () => {
  const fnSlice = (startMarker, endMarker) => {
    const start = source.indexOf(startMarker);
    assert.notEqual(start, -1, `missing ${startMarker}`);
    const end = source.indexOf(endMarker, start + 1);
    assert.notEqual(end, -1, `missing ${endMarker}`);
    return source.slice(start, end);
  };

  // 1. Thumbnail cache marks re-rendered coverHtml / thumbImg as is-cached
  const thumbSnippet = fnSlice("  const thumbSrc = ", "  const PLATFORM_BADGE_FILES =");
  const coverSnippet = fnSlice("  function coverHtml(", "  /* C8：");
  const thumbCtx = {
    S: { historyById: new Map([["c1", { content: { id: "c1", title: "测试", thumbnail_url: "/t" } }]]) },
    contentOf: (e) => e?.content || e || {},
    esc: (v) => String(v ?? ""),
    placeholderThumb: () => "ph",
    platformBadgeHtml: () => "",
    isTextLikeContent: () => false,
    fmtDuration: () => "01:00",
    CSS: { escape: (v) => String(v) },
  };
  vm.createContext(thumbCtx);
  vm.runInContext(`${thumbSnippet}\n${coverSnippet}\nglobalThis.markThumbLoaded = markThumbLoaded;\nglobalThis.coverHtml = coverHtml;\nglobalThis.thumbImg = thumbImg;`, thumbCtx);
  assert.match(thumbCtx.coverHtml({ id: "c1", thumbnail_url: "/t" }, false), /class="cover__img"/);
  thumbCtx.markThumbLoaded("c1");
  assert.match(thumbCtx.coverHtml({ id: "c1", thumbnail_url: "/t" }, false), /class="cover__img is-cached"/);
  assert.match(thumbCtx.thumbImg("c1", "quick-item__thumb"), /class="quick-item__thumb is-cached"/);

  // 2. syncJobRowStage updates only the clicked row without calling renderJobs
  const makeClassList = (initial = []) => {
    const set = new Set(initial);
    return {
      add: (...cls) => cls.forEach((c) => set.add(c)),
      remove: (...cls) => cls.forEach((c) => set.delete(c)),
      toggle: (c, force) => {
        const next = force === undefined ? !set.has(c) : Boolean(force);
        if (next) set.add(c);
        else set.delete(c);
        return next;
      },
      contains: (c) => set.has(c),
    };
  };
  const useNode = { attrs: {}, setAttribute(k, v) { this.attrs[k] = v; } };
  const toggleBtn = { attrs: {}, title: "", setAttribute(k, v) { this.attrs[k] = v; } };
  const stagesEl = { classList: makeClassList(["job-stages"]), removed: false, remove() { this.removed = true; } };
  const metaEl = { inserted: [], insertAdjacentHTML(_pos, html) { this.inserted.push(html); } };
  const rowEl = {
    children: [stagesEl],
    inserted: [],
    insertAdjacentHTML(_pos, html) { this.inserted.push(html); },
  };
  const stageSnippet = fnSlice("  function syncJobRowStage(", "  function syncJobCollectionGroup(");
  const stageCtx = {
    S: { jobs: [{ id: "j1", state: "waiting" }] },
    expandedJobs: new Set(["j1"]),
    CSS: { escape: (v) => String(v) },
    esc: (v) => String(v ?? ""),
    jobState: () => ({ key: "waiting" }),
    jobQueueBadge: () => "排队 第 1 位",
    jobStagesHtml: () => '<div class="job-stages">NEW</div>',
    $: (sel, root) => {
      if (sel === "#jobs-list") return {};
      if (sel.startsWith('[data-job-row=')) return rowEl;
      if (sel === '[data-act="job-stage"]' && root === rowEl) return toggleBtn;
      if (sel === "svg use" && root === toggleBtn) return useNode;
      if (sel === ".job-card__meta" && root === rowEl) return metaEl;
      if (sel === ".job-card__queue" && root === metaEl) return null;
      return null;
    },
    renderJobs: () => { throw new Error("syncJobRowStage must not call renderJobs"); },
  };
  vm.createContext(stageCtx);
  vm.runInContext(`${stageSnippet}\nglobalThis.syncJobRowStage = syncJobRowStage;`, stageCtx);
  stageCtx.syncJobRowStage("j1");
  assert.equal(toggleBtn.attrs["aria-expanded"], "true");
  assert.equal(useNode.attrs.href, "#i-down");
  assert.equal(stagesEl.removed, true);
  assert.deepEqual(rowEl.inserted, ['<div class="job-stages">NEW</div>']);
  assert.deepEqual(metaEl.inserted, ['<span class="job-card__queue">排队 第 1 位</span>']);

  // 3. renderAiTriageScopeList skips rebuild on matching signature and preserves scrollTop
  const scopeListSource = fnSlice("  function renderAiTriageScopeList(", "  function renderAiTriage(");
  const checkboxA = { dataset: { aiTriageContentId: "a" }, checked: false };
  let innerWriteCount = 0;
  let scrollRestored = 0;
  const scopeNode = {
    dataset: {},
    _scrollTop: 42,
    get scrollTop() { return this._scrollTop; },
    set scrollTop(v) { this._scrollTop = v; scrollRestored = v; },
    _innerHTML: "",
    get innerHTML() { return this._innerHTML; },
    set innerHTML(v) { innerWriteCount += 1; this._innerHTML = v; this._scrollTop = 0; },
  };
  const triageScopeCtx = {
    S: {
      historyVersion: 1,
      aiTriage: {
        scopeExpanded: true,
        scopeMode: "all",
        scopeGroupIds: new Set(),
        scopeTitleFilter: "",
        scopeFilters: { purpose: "", platform: "", star: "" },
        scopeContents: new Set(["a"]),
      },
    },
    pruneAiTriageSelection: () => 0,
    aiTriageScopeEntries: () => [{ id: "a", content: { id: "a", title: "条目A", starred: false } }],
    idOf: (e) => e.id,
    contentOf: (e) => e.content,
    aiTriageEntryTitle: (e) => e.content.title,
    esc: (v) => String(v ?? ""),
    $: (sel) => (sel === "#ai-triage-scope-list" ? scopeNode : { textContent: "" }),
    $$: () => [checkboxA],
  };
  vm.createContext(triageScopeCtx);
  vm.runInContext(`${scopeListSource}\nglobalThis.renderScope = renderAiTriageScopeList;`, triageScopeCtx);
  triageScopeCtx.renderScope();
  assert.equal(innerWriteCount, 1);
  assert.equal(scrollRestored, 42);
  triageScopeCtx.S.aiTriage.scopeContents.delete("a");
  triageScopeCtx.renderScope();
  assert.equal(innerWriteCount, 1, "checkbox toggle must not rebuild #ai-triage-scope-list innerHTML");
  assert.equal(checkboxA.checked, false);

  // 4. Filter panel navigation and edit-mode toggles never call renderLibrary
  assert.match(source, /case "lib-filter":[\s\S]*?renderFilterPanel\(\);\s*return renderLibraryToolbar\(\);/);
  assert.match(source, /case "lib-filter-dim":[\s\S]*?return renderFilterPanel\(\);/);
  assert.match(source, /case "lib-filter-back":[\s\S]*?return renderFilterPanel\(\);/);
  assert.match(source, /case "lib-edit":[\s\S]*?return syncLibrarySelectionUi\(\);/);
  assert.match(source, /case "lib-select-all":[\s\S]*?return syncLibrarySelectionUi\(\);/);
  assert.match(source, /case "doc-cancel-properties":[\s\S]*?renderDocPropertyEditor\(S\.content \|\| \{\}\);/);

  // 5. renderAskStream preserves scroll position when scrolled up during polling
  const askStreamSrc = fnSlice("  function renderAskStream(", "  function updateAskQuery(");
  const streamNode = {
    dataset: { askSessionId: "s1" },
    scrollHeight: 1000,
    clientHeight: 400,
    scrollTop: 120,
    innerHTML: "",
  };
  const askCtx = {
    S: {
      sessionId: "s1",
      sessionDetail: { id: "s1", title: "会话1", messages: [{ id: "q1", question: "问1", status: "running", answer_preview: "第一段" }] },
      askQueries: new Map(),
      history: [],
    },
    askMessagesForCurrentSession: () => askCtx.S.sessionDetail.messages,
    sourceRefs: new Map(),
    idOf: (e) => e.id,
    esc: (v) => String(v ?? ""),
    mdToHtml: (v) => String(v ?? ""),
    fmtDateTime: () => "",
    answerTime: () => "",
    askStatusHtml: () => "",
    renderAskControls: () => {},
    $: (sel) => (sel === "#ask-stream" ? streamNode : { textContent: "" }),
  };
  vm.createContext(askCtx);
  vm.runInContext(`${askStreamSrc}\nglobalThis.renderAskStream = renderAskStream;`, askCtx);
  askCtx.renderAskStream();
  assert.equal(streamNode.scrollTop, 120, "scrolled-up reader must not be yanked to bottom on streaming update");
});
