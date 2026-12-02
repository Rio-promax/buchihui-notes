import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import vm from "node:vm";
import test from "node:test";

const appPath = fileURLToPath(new URL("../app/ui/app.js", import.meta.url));
const appSource = await readFile(appPath, "utf8");
const stylePath = fileURLToPath(new URL("../app/ui/style.css", import.meta.url));
const styleSource = await readFile(stylePath, "utf8");

function sourceSlice(startMarker, endMarker) {
  const start = appSource.indexOf(startMarker);
  const end = appSource.indexOf(endMarker, start);
  assert.ok(start >= 0 && end > start, `source markers not found: ${startMarker}`);
  return appSource.slice(start, end);
}

test("text-like content matches 图文 and has no duration badge", () => {
  const matchSource = sourceSlice(
    "  function contentMatchesFilters(content, ctx) {",
    "\n  /* 11-23：进入详情时冻结",
  );
  const context = {
    S: {},
    contentOf: (entry) => entry.content,
  };
  vm.createContext(context);
  vm.runInContext(`${matchSource}\nglobalThis.matches = contentMatchesFilters;`, context);

  const textFilter = { filters: { kind: "article" }, tagIds: [], folderIds: [] };
  for (const kind of ["article", "image", "pdf"]) {
    assert.equal(context.matches({ kind }, textFilter), true, `${kind} should match 图文`);
  }
  assert.equal(context.matches({ kind: "video" }, textFilter), false);

  const durationFilter = { filters: { duration: "short" }, tagIds: [], folderIds: [] };
  assert.equal(context.matches({ kind: "article", duration_seconds: null }, durationFilter), false);
  assert.equal(context.matches({ kind: "image", duration_seconds: null }, durationFilter), false);
  assert.equal(context.matches({ kind: "video", duration_seconds: 0 }, durationFilter), false);
  assert.equal(context.matches({ kind: "video", duration_seconds: 299 }, durationFilter), true);
  assert.equal(context.matches({ kind: "video", duration_seconds: 300 }, durationFilter), false);
});

test("duration labels and cover badges omit article, image, pdf, and missing durations", () => {
  assert.ok(appSource.includes("function isTextLikeContent(content)"), "shared text-like predicate is required");
  const durationSource = sourceSlice("  function fmtDuration(seconds)", "  function fmtDate(value)");
  const coverSource = sourceSlice("  function coverHtml(content, withDuration, cornerText)", "  /* C8：");
  const context = {
    S: { history: [] },
    contentOf: () => ({}),
    idOf: () => "",
    placeholderThumb: () => "placeholder",
    thumbSrc: () => "thumbnail",
    platformBadgeHtml: () => "",
    esc: (value) => value,
  };
  vm.createContext(context);
  vm.runInContext(`${durationSource}\n${coverSource}\nglobalThis.durationLabel = contentDurationLabel; globalThis.cover = coverHtml;`, context);

  for (const kind of ["article", "image", "pdf"]) {
    assert.equal(context.durationLabel({ kind, duration_seconds: 120 }), "");
    assert.doesNotMatch(context.cover({ kind, duration_seconds: 120 }, true), /duration-badge/);
  }
  for (const duration_seconds of [null, 0]) {
    assert.equal(context.durationLabel({ kind: "video", duration_seconds }), "");
    assert.doesNotMatch(context.cover({ kind: "video", duration_seconds }, true), /duration-badge/);
  }
  assert.match(context.cover({ kind: "video", duration_seconds: 120 }, true), /duration-badge/);
});

test("planned web media filter is disabled and never highlighted", () => {
  const filterSource = sourceSlice("  const FILTER_DIMENSIONS = [", "\n  function candidateEntries()");
  const panel = { hidden: false, innerHTML: "" };
  const context = {
    S: {
      libFilterOpen: true,
      libFilterDimension: "kind",
      libFilters: { platform: null, kind: "web", duration: null, introduction: null },
    },
    $: () => panel,
  };
  vm.createContext(context);
  vm.runInContext(`${filterSource}\nrenderFilterPanel();`, context);

  assert.match(panel.innerHTML, /网页（规划中）/);
  assert.match(panel.innerHTML, /disabled aria-disabled="true"/);
  assert.doesNotMatch(panel.innerHTML, /data-value="web"[^>]*is-current/);
});

test("total library and filter actions clear all filters and exit collection drilldown", async () => {
  const totalAction = sourceSlice('      case "lib-total":', '      case "lib-group-menu-toggle"');
  const filterActions = sourceSlice('      case "lib-filter-value": {', '      case "trash-back":');
  const context = {
    S: {
      activeTagIds: ["tag"],
      activeFolderIds: ["folder"],
      libCollection: "collection",
      libFilters: { platform: "web", kind: "article", duration: "short", introduction: "missing" },
      libFilterDimension: "kind",
      libFilterOpen: true,
    },
    closeLibraryGroupMenu() {},
    renderLibrary() {},
    trackUsage() {},
  };
  vm.createContext(context);
  vm.runInContext(
    `async function runTotal() { switch ("lib-total") { ${totalAction} } }\n` +
      `async function runFilter(act, target) { switch (act) { ${filterActions} } }`,
    context,
  );

  await context.runTotal();
  assert.deepEqual(Array.from(context.S.activeTagIds), []);
  assert.deepEqual(Array.from(context.S.activeFolderIds), []);
  assert.equal(context.S.libCollection, null);
  assert.deepEqual({ ...context.S.libFilters }, { platform: null, kind: null, duration: null, introduction: null });
  assert.equal(context.S.libFilterDimension, null);
  assert.equal(context.S.libFilterOpen, false);

  context.S.libCollection = "collection";
  await context.runFilter("lib-filter-value", {
    dataset: { dim: "platform", value: "bilibili" },
    closest: () => null,
  });
  assert.equal(context.S.libCollection, null);

  context.S.libCollection = "collection";
  await context.runFilter("lib-filter-clear", {});
  assert.equal(context.S.libCollection, null);
  assert.deepEqual({ ...context.S.libFilters }, { platform: null, kind: null, duration: null, introduction: null });
});

test("filter panel closes without rebuilding content, handles outside click and Escape, and aligns right", () => {
  const closeSource = sourceSlice("  function closeLibraryFilterPanel()", "\n  function renderLibraryGroups()");
  const buttonAttributes = [];
  const context = {
    S: { libFilterOpen: true, libFilterDimension: "kind" },
    renderFilterPanel() {},
    renderLibrary() { throw new Error("closing the panel must not rebuild library cards"); },
    $: () => ({ setAttribute: (...args) => buttonAttributes.push(args) }),
  };
  vm.createContext(context);
  vm.runInContext(`${closeSource}\nglobalThis.closePanel = closeLibraryFilterPanel;`, context);
  context.closePanel();
  assert.equal(context.S.libFilterOpen, false);
  assert.equal(context.S.libFilterDimension, null);
  assert.deepEqual(buttonAttributes, [["aria-expanded", "false"]]);

  assert.match(appSource, /S\.libFilterOpen && !target\.closest\?\.\("\.lib-filter-anchor"\)\) closeLibraryFilterPanel\(\)/);
  assert.match(appSource, /event\.key === "Escape" && S\.libFilterOpen/);
  assert.match(styleSource, /\.lib-filter-panel\s*\{[^}]*inset-inline-end:\s*0;/s);
  assert.match(styleSource, /\.lib-filter-panel__item:disabled\s*\{[^}]*cursor:\s*not-allowed;/s);
  assert.match(appSource, /const totalSelected = !hasCategoryFilters && !Object\.values\(S\.libFilters\)\.some\(Boolean\);/);
});
