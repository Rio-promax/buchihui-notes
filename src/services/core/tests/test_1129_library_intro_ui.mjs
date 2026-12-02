import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import vm from "node:vm";

const source = await readFile(new URL("../app/ui/app.js", import.meta.url), "utf8");

test("the library has no bulk introduction backfill action", async () => {
  const html = await readFile(new URL("../app/ui/index.html", import.meta.url), "utf8");
  assert.doesNotMatch(html, /补齐缺失简介|lib-intro-backfill|folder-backfill/);
  assert.doesNotMatch(source, /content-introductions\/backfill|lib-intro-backfill|folder-backfill/);
});

test("library search finds content by introduction text", () => {
  const start = source.indexOf("  function libraryEntries() {");
  const end = source.indexOf("\n  /* 11-23：结构化筛选", start);
  assert.ok(start >= 0 && end > start, "library entry filtering must be available");
  const entry = { id: "intro-match", content: { title: "标题", introduction: "独立简介词" } };
  const context = {
    S: {
      history: [entry], activeTagIds: [], activeFolderIds: [],
      libFilters: {}, libMode: null, libModeKind: null, libModeTargetId: null,
      libQuery: "独立简介词",
    },
    contentOf: (item) => item.content,
    contentMatchesFilters: () => true,
  };
  vm.createContext(context);
  vm.runInContext(`${source.slice(start, end)}\nglobalThis.visible = libraryEntries();`, context);

  assert.equal(context.visible.length, 1);
  assert.equal(context.visible[0].id, "intro-match");
});

test("detail page exposes intro edit and refresh controls without custom SVG symbols", async () => {
  const html = await readFile(new URL("../app/ui/index.html", import.meta.url), "utf8");
  assert.match(html, /id="doc-intro-regen-btn"[^>]*data-act="doc-intro-regen"/);
  assert.match(html, /<use href="#i-refresh"\/>/);
  assert.match(html, /id="doc-edit-btn"[^>]*data-act="doc-edit"/);
  assert.match(source, /case "doc-edit":/);
  assert.match(source, /case "doc-edit-cancel":/);
  assert.match(source, /case "doc-save":/);
  assert.match(source, /case "doc-intro-regen":/);
  assert.match(source, /introduction_generating:\s*"summary"/);
  assert.match(source, /暂无简介/);
  assert.doesNotMatch(source, /可点击「编辑标签」补充内容信息/);
});
