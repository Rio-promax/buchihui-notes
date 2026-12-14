import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import vm from "node:vm";
import test from "node:test";

const appPath = fileURLToPath(new URL("../app/ui/app.js", import.meta.url));
const appSource = await readFile(appPath, "utf8");

test("library filters use OR within each kind and AND between kinds", () => {
  const start = appSource.indexOf("  function libraryEntries() {");
  const end = appSource.indexOf("\n  /* R4：合集归属", start);
  assert.ok(start >= 0 && end > start, "libraryEntries must be available for the UI entrypoint");

  const context = {
    S: {
      history: [
        { id: "a", content: { domain_ids: ["T01"], tag_ids: ["t1"], purposes: ["tool"], starred: true } },
        { id: "b", content: { domain_ids: ["T02"], tag_ids: ["t2"], purposes: ["knowledge"], starred: true } },
        { id: "c", content: { domain_ids: ["T01"], tag_ids: ["t3"], purposes: ["tool"], starred: true } },
        { id: "d", content: { domain_ids: ["T03"], tag_ids: ["t1"], purposes: ["tool"], starred: true } },
        { id: "e", content: { domain_ids: ["T02"], tag_ids: ["t2"], purposes: ["temporary"], starred: false } },
      ],
      activeDomainIds: ["T01", "T02"],
      activeTagIds: ["t1", "t2"],
      activePurposeCodes: ["tool", "knowledge"],
      starredOnly: true,
      libQuery: "",
      libFilters: { platform: null, kind: null, duration: null, introduction: null },
    },
    contentOf: (entry) => entry.content,
  };

  vm.createContext(context);
  vm.runInContext(`${appSource.slice(start, end)}\nglobalThis.visibleEntries = libraryEntries();`, context);

  assert.deepEqual(context.visibleEntries.map((entry) => entry.id), ["a", "b"]);
});

test("library property filters can select empty and populated values together", () => {
  const start = appSource.indexOf("  function contentMatchesFilters(content, ctx) {");
  const end = appSource.indexOf("\n  /* 11-23：进入详情时冻结", start);
  assert.ok(start >= 0 && end > start, "contentMatchesFilters must exist");
  const context = {};
  vm.createContext(context);
  vm.runInContext(`${appSource.slice(start, end)}\nglobalThis.matches = contentMatchesFilters;`, context);

  const empty = { domain_ids: [], tag_ids: [], purposes: [] };
  const populated = { domain_ids: ["T01"], tag_ids: ["t1"], purposes: ["tool"] };
  const filters = { filters: {}, domainIds: ["other"], tagIds: ["other"], purposeCodes: ["other"] };
  assert.equal(context.matches(empty, filters), true);
  assert.equal(context.matches(populated, filters), false);
  assert.equal(context.matches(populated, {
    ...filters, domainIds: ["T01", "other"], tagIds: ["t1", "other"], purposeCodes: ["tool", "other"],
  }), true);
});

test("legacy favorite scopes keep a readable folder label and frozen count", () => {
  const start = appSource.indexOf("  function updateScopeSummary() {");
  const end = appSource.indexOf("\n  /* C8：真实回答时间", start);
  assert.ok(start >= 0 && end > start, "updateScopeSummary must exist");
  const note = { textContent: "" };
  const applyButton = { disabled: false, classList: { toggle() {} }, setAttribute() {} };
  const context = {
    S: {
      sessionId: "s1",
      sessionDetail: { id: "s1", scope: {
        kind: "favorites", favorite_folder_ids: ["legacy"],
        legacy_favorite_folder_names: ["旧目录"], content_ids: ["c1"],
      } },
      askScopeOverrides: new Map(),
      askIndexStatus: { status: "idle", total: 0 },
      history: [], scopeDomains: new Set(), scopeTags: new Set(),
      scopePurposes: new Set(), scopeContents: new Set(),
      applied: { domains: new Set(), tags: new Set(), purposes: new Set(), contents: new Set() },
    },
    $: (selector) => selector === "#ask-scope-note" ? note : applyButton,
    scopeDraftKind: () => "selected",
    scopePayload: () => null,
  };
  vm.createContext(context);
  vm.runInContext(`${appSource.slice(start, end)}\nglobalThis.update = updateScopeSummary;`, context);
  context.update();
  assert.match(note.textContent, /旧收藏夹 · 旧目录 · 1 条/);
});

test("detail organization labels domain and purpose groups separately", () => {
  const start = appSource.indexOf("  function renderContentBody() {");
  const end = appSource.indexOf("\n  function contentLoadTargetIsCurrent", start);
  assert.ok(start >= 0 && end > start, "renderContentBody must exist");
  const renderSource = appSource.slice(start, end);
  assert.match(renderSource, /organizationGroup\("领域", domainNames\)/);
  assert.match(renderSource, /organizationGroup\("用处", purposeNames\)/);
});

test("detail quick list uses the frozen filter context from the library", () => {
  const pStart = appSource.indexOf("  function contentMatchesFilters(content, ctx) {");
  const pEnd = appSource.indexOf("\n  /* 11-23：进入详情时冻结", pStart);
  const qStart = appSource.indexOf("  function quickEntries() {");
  const qEnd = appSource.indexOf("\n  /* 11-18 R4：按最新成功任务", qStart);
  assert.ok(pStart >= 0 && pEnd > pStart, "contentMatchesFilters must exist");
  assert.ok(qStart >= 0 && qEnd > qStart, "quickEntries must exist");

  const context = {
    S: {
      history: [
        { id: "a", content: { title: "A", domain_ids: ["T01"], tag_ids: ["t1"], purposes: ["tool"], starred: true } },
        { id: "b", content: { title: "B", domain_ids: ["T02"], tag_ids: ["t2"], purposes: ["knowledge"], starred: false } },
        { id: "c", content: { title: "C", domain_ids: ["T01"], tag_ids: ["t1"], purposes: ["tool"], starred: true } },
      ],
      quickQuery: "",
      quickContext: { domainIds: ["T01"], tagIds: ["t1"], purposeCodes: ["tool"], starredOnly: true, filters: {} },
    },
    contentOf: (entry) => entry.content,
  };

  vm.createContext(context);
  vm.runInContext(
    `${appSource.slice(pStart, pEnd)}\n${appSource.slice(qStart, qEnd)}\nglobalThis.visibleEntries = quickEntries();`,
    context
  );
  assert.deepEqual(context.visibleEntries.map((entry) => entry.id), ["a", "c"]);

  context.S.quickContext = null;
  vm.runInContext("globalThis.visibleEntries = quickEntries();", context);
  assert.deepEqual(context.visibleEntries.map((entry) => entry.id), ["a", "b", "c"]);
});
