import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";

const appJs = fs.readFileSync(
  path.resolve("app/ui/app.js"),
  "utf8",
);

function createElement(initial = {}) {
  return {
    value: "",
    textContent: "",
    innerHTML: "",
    hidden: false,
    checked: false,
    disabled: false,
    dataset: {},
    classList: {
      toggle() {},
      add() {},
      remove() {},
      contains() { return false; },
    },
    setAttribute() {},
    getAttribute() { return ""; },
    addEventListener() {},
    removeEventListener() {},
    querySelector: () => null,
    querySelectorAll: () => [],
    closest() { return null; },
    focus() {},
    style: {},
    ...initial,
  };
}

const elements = new Map([
  ["#ask-scope-list", createElement()],
  ["#ask-scope-title", createElement()],
  ["#ask-scope-summary", createElement()],
  ["#ask-scope-note", createElement()],
  ["#doc-tag-input", createElement({ value: "AI, 效率, ai" })],
  ["#doc-tag-editor", createElement({ hidden: false })],
  ["#doc-tags", createElement()],
  ["#doc-title", createElement()],
  ["#doc-time", createElement()],
  ["#doc-intro", createElement()],
  ["#doc-edit-btn", createElement()],
  ["#doc-intro-regen-btn", createElement()],
  ["#doc-article", createElement()],
  ["#lib-list", createElement()],
]);

let clickHandlers = [];
const apiCalls = [];
const sandbox = {
  console,
  setTimeout,
  clearTimeout,
  URL,
  URLSearchParams,
  encodeURIComponent,
  location: { hostname: "127.0.0.1", href: "http://127.0.0.1/" },
  localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  document: {
    documentElement: { dataset: {} },
    querySelector: (sel) => {
      if (!elements.has(sel)) elements.set(sel, createElement());
      return elements.get(sel);
    },
    querySelectorAll: () => [],
    addEventListener(type, fn) {
      if (type === "click") clickHandlers.push(fn);
    },
    getElementById: (id) => elements.get(`#${id}`) || null,
  },
  window: {
    addEventListener() {},
    scrollTo() {},
    fetch: async (url, init = {}) => {
      apiCalls.push({ url: String(url), method: init.method || "GET", body: init.body ? JSON.parse(init.body) : null });
      if (String(url).endsWith("/tags") && init.method === "POST") {
        const body = JSON.parse(init.body);
        return { ok: true, status: 201, headers: { get: () => "application/json" }, json: async () => ({ id: "tag_eff", name: body.name }) };
      }
      if (String(url).endsWith("/tags")) {
        return { ok: true, status: 200, headers: { get: () => "application/json" }, json: async () => [{ id: "tag_ai", name: "AI" }, { id: "tag_eff", name: "效率" }] };
      }
      if (String(url).includes("/contents/c1") && init.method === "PATCH") {
        const body = JSON.parse(init.body);
        return {
          ok: true,
          status: 200,
          headers: { get: () => "application/json" },
          json: async () => ({ id: "c1", category: body.category, tag_ids: body.tag_ids, tag_names: ["AI", "效率"] }),
        };
      }
      if (String(url).includes("/history")) {
        return { ok: true, status: 200, headers: { get: () => "application/json" }, json: async () => sandbox.__TEST_STATE__.history };
      }
      return { ok: true, status: 200, headers: { get: () => "application/json" }, json: async () => ({}) };
    },
  },
  crypto: { getRandomValues: (arr) => arr },
  navigator: {},
};
sandbox.fetch = sandbox.window.fetch;
sandbox.window.location = sandbox.location;
sandbox.window.window = sandbox.window;
sandbox.globalThis = sandbox;
// Expose S and scopePayload on globalThis for verification
const instrumented = appJs.replace(
  "const S = {",
  "globalThis.__TEST_STATE__ = null;\n  const S = globalThis.__TEST_STATE__ = {",
).replace(
  "function scopePayload() {",
  "globalThis.__scopePayload__ = scopePayload;\n  function scopePayload() {",
);

vm.runInNewContext(instrumented, sandbox);
const S = sandbox.__TEST_STATE__;
const scopePayload = sandbox.__scopePayload__;
const clickHandler = async (event) => {
  for (const fn of clickHandlers) await fn(event);
};

S.history = [
  { content: { id: "c1", title: "A", tag_ids: ["tag_ai"], tag_names: ["AI"], favorite: false, favorite_folder_ids: [] }, job: {} },
  { content: { id: "c2", title: "B", tag_ids: [], tag_names: [], favorite: true, favorite_folder_ids: ["f1"] }, job: {} },
];
S.tags = [{ id: "tag_ai", name: "AI", content_count: 1 }];
S.folders = [
  { id: "all", name: "全部收藏", content_count: 1 },
  { id: "f1", name: "精选", content_count: 1 },
];

// Test R14: Drill into tag "other" and apply without checking individual items
S.scopeKind = "tag";
await clickHandler({
  target: {
    closest(sel) {
      if (sel === "[data-scope-group]") return { dataset: { scopeGroup: "other", scopeGroupName: "其他" } };
      return null;
    },
  },
});
assert.deepEqual(Array.from(S.scopeTags), ["other"]);
await clickHandler({
  target: {
    closest(sel) {
      if (sel === "[data-act]") return { dataset: { act: "ask-apply" } };
      return null;
    },
  },
});
assert.deepEqual(JSON.parse(JSON.stringify(scopePayload())), {
  kind: "all",
  material_scope: "full",
  content_ids: [],
  tag_ids: [],
  favorite_folder_ids: [],
  untagged: true,
});
assert.match(elements.get("#ask-scope-note").textContent, /其他/);
assert.match(elements.get("#ask-scope-note").textContent, /1 条/);

// Test R14: Drill into folder "f1" and apply
S.scopeKind = "folder";
await clickHandler({
  target: {
    closest(sel) {
      if (sel === "[data-scope-group]") return { dataset: { scopeGroup: "f1", scopeGroupName: "精选" } };
      return null;
    },
  },
});
await clickHandler({
  target: {
    closest(sel) {
      if (sel === "[data-act]") return { dataset: { act: "ask-apply" } };
      return null;
    },
  },
});
assert.deepEqual(JSON.parse(JSON.stringify(scopePayload())), {
  kind: "favorites",
  material_scope: "full",
  content_ids: [],
  tag_ids: [],
  favorite_folder_ids: ["f1"],
  untagged: false,
});

// Test R13: doc-save-tags creates missing tag and submits tag_ids
S.contentId = "c1";
S.content = S.history[0].content;
await clickHandler({
  target: {
    closest(sel) {
      if (sel === "[data-act]") return { dataset: { act: "doc-save-tags" } };
      return null;
    },
  },
});
const patchCall = apiCalls.find((c) => c.method === "PATCH");
assert.ok(patchCall, "expected PATCH /contents/c1");
assert.deepEqual(JSON.parse(JSON.stringify(patchCall.body.tag_ids)), ["tag_ai", "tag_eff"]);
assert.deepEqual(JSON.parse(JSON.stringify(S.content.tag_names)), ["AI", "效率"]);
console.log("PASS R13 & R14 UI tests");
