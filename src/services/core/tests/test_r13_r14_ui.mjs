import assert from "node:assert/strict";
import fs from "node:fs";
import { readFile } from "node:fs/promises";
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
  ["#doc-tag-input", createElement({ value: "效率" })],
  ["#doc-property-editor", createElement({ hidden: false, querySelectorAll(selector) {
    if (selector === '[data-doc-tag]:checked') return [{ dataset: { docTag: "tag_ai" } }];
    if (selector === '[data-doc-purpose]:checked') return [{ dataset: { docPurpose: "tool" } }];
    if (selector === '[data-doc-domain]:checked') return [{ dataset: { docDomain: "T15" } }];
    return [];
  } })],
  ["#doc-domain-auto", createElement({ checked: true })],
  ["#doc-organization", createElement()],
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
          json: async () => ({ id: "c1", tag_ids: body.tag_ids, tag_names: ["AI", "效率"],
            purposes: body.purposes, domain_ids: ["T15"], domain_names: ["研发"], domain_override_state: "auto" }),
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
  "function updateScopeSummary() {",
  "globalThis.__updateScopeSummary__ = updateScopeSummary;\n  function updateScopeSummary() {",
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
  { content: { id: "c1", title: "A", tag_ids: ["tag_ai"], tag_names: ["AI"], domain_ids: ["T15"], purposes: ["tool"], starred: false }, job: {} },
  { content: { id: "c2", title: "B", tag_ids: [], tag_names: [], domain_ids: [], purposes: [], starred: true }, job: {} },
];
S.tags = [{ id: "tag_ai", name: "AI", content_count: 1 }];
S.topics = [{ id: "T15", name: "人工智能", count: 1 }];

// Ask scope submits domain, tag, and purpose filters without a star dimension.
S.scopeDomains = new Set(["T15"]);
S.scopeTags = new Set(["tag_ai"]);
S.scopePurposes = new Set(["tool"]);
S.scopeContents = new Set();
await clickHandler({
  target: {
    closest(sel) {
      if (sel === "[data-act]") return { dataset: { act: "ask-apply" } };
      return null;
    },
  },
});
assert.deepEqual(JSON.parse(JSON.stringify(scopePayload())), {
  kind: "filtered",
  material_scope: "full",
  content_ids: [],
  domain_ids: ["T15"],
  tag_ids: ["tag_ai"],
  purposes: ["tool"],
  unassigned_domain: false,
  untagged: false,
  unassigned_purpose: false,
});

const applyScope = () => clickHandler({
  target: { closest: (selector) => selector === "[data-act]"
    ? { dataset: { act: "ask-apply" } } : null },
});
S.scopeKind = "domain";
S.scopeDomains.clear();
S.scopeTags.clear();
S.scopePurposes.clear();
await applyScope();
assert.equal(scopePayload().kind, "filtered", "an empty custom draft preserves the applied scope");
S.scopeSelectingContents = true;
S.scopeContents.add("c1");
await applyScope();
S.scopeContents.clear();
await applyScope();
assert.equal(scopePayload().kind, "selected", "clearing the last selection preserves the applied scope");
assert.equal(scopePayload().content_ids.join(), "c1");
S.scopeSelectingContents = false;
S.scopeKind = "all";
await applyScope();
assert.equal(scopePayload().kind, "all", "explicit all-library selection can be applied");

// Reopening an existing session must leave the persisted scope authoritative.
S.sessionId = "saved-session";
S.sessionDetail = { id: "saved-session", messages: [],
  scope: { kind: "selected", content_ids: ["c1"] } };
sandbox.__updateScopeSummary__();
assert.match(elements.get("#ask-scope-note").textContent, /已选内容.*1 条/);
S.sessionId = "other-session";
sandbox.__updateScopeSummary__();
assert.match(elements.get("#ask-scope-note").textContent, /会话范围待载入/);
S.sessionDetail = { id: "other-session", scope: { kind: "all", content_ids: ["c1", "c2"] } };
sandbox.__updateScopeSummary__();
assert.match(elements.get("#ask-scope-note").textContent, /全库.*2 条/);
S.sessionId = "saved-session";
S.settings = { ...S.settings, ai_ask_cloud_configured: true };
const sendAsk = async () => {
  sandbox.document.querySelector("#ask-input").value = "继续";
  await clickHandler({
    target: { closest: (selector) => selector === "[data-act]"
      ? { dataset: { act: "ask-send" } } : null },
  });
  return apiCalls.filter(({ url, method }) => url.endsWith("/ask/queries") && method === "POST").at(-1).body;
};
const inherited = await sendAsk();
assert.equal(inherited.session_id, "saved-session");
assert.equal(Object.hasOwn(inherited, "confirmed_scope"), false);
S.scopeKind = "domain";
S.scopeDomains.add("T15");
await applyScope();
const overridden = await sendAsk();
assert.equal(overridden.confirmed_scope.kind, "filtered");
assert.deepEqual(overridden.confirmed_scope.domain_ids, ["T15"]);
// A successful submit must invalidate a stale scope even when the first read fails.
S.sessionDetail = { id: "saved-session", messages: [],
  scope: { kind: "selected", content_ids: ["c1"] } };
await applyScope();
const normalFetch = sandbox.window.fetch;
let detailReads = 0;
const resolve = (body, status = 200) => ({
  ok: status < 400, status,
  headers: { get: () => "application/json" }, json: async () => body,
});
sandbox.fetch = sandbox.window.fetch = async (url, init = {}) => {
  const endpoint = String(url);
  if (endpoint.endsWith("/ask/queries") && init.method === "POST") {
    apiCalls.push({ url: endpoint, method: "POST", body: JSON.parse(init.body) });
    return resolve({ query_id: "accepted", session_id: "saved-session", status: "completed" }, 202);
  }
  if (endpoint.endsWith("/ask/sessions/saved-session")) {
    detailReads += 1;
    return detailReads === 1 ? resolve({ detail: "temporary failure" }, 503)
      : resolve({ id: "saved-session", messages: [],
        scope: { kind: "filtered", content_ids: ["c1", "c2"] } });
  }
  if (endpoint.endsWith("/ask/queries/accepted")) {
    return resolve({ id: "accepted", session_id: "saved-session", status: "completed" });
  }
  return normalFetch(url, init);
};
await sendAsk();
await new Promise((done) => setImmediate(done));
assert.equal(detailReads, 1);
assert.match(elements.get("#ask-scope-note").textContent, /会话范围待载入/);
await clickHandler({
  target: { closest: (selector) => selector === "[data-session]"
    ? { dataset: { session: "saved-session" } } : null },
});
assert.equal(detailReads, 2);
assert.match(elements.get("#ask-scope-note").textContent, /筛选范围.*2 条/);
sandbox.fetch = sandbox.window.fetch = normalFetch;

S.sessionId = null;
S.sessionDetail = null;

// Unassigned states compose across dimensions and remain star-free.
S.scopeDomains = new Set(["other"]);
S.scopeTags = new Set(["other"]);
S.scopePurposes = new Set(["other"]);
await clickHandler({
  target: {
    closest(sel) {
      if (sel === "[data-act]") return { dataset: { act: "ask-apply" } };
      return null;
    },
  },
});
assert.deepEqual(JSON.parse(JSON.stringify(scopePayload())), {
  kind: "filtered",
  material_scope: "full",
  content_ids: [],
  domain_ids: [],
  tag_ids: [],
  purposes: [],
  unassigned_domain: true,
  untagged: true,
  unassigned_purpose: true,
});

// Test R13: detail properties submit tag, purpose and auto-domain fields without the legacy category field
S.contentId = "c1";
S.content = S.history[0].content;
await clickHandler({
  target: {
    closest(sel) {
      if (sel === "[data-act]") return { dataset: { act: "doc-save-properties" } };
      return null;
    },
  },
});
const patchCall = apiCalls.find((c) => c.method === "PATCH");
assert.ok(patchCall, "expected PATCH /contents/c1");
assert.deepEqual(JSON.parse(JSON.stringify(patchCall.body.tag_ids)), ["tag_ai", "tag_eff"]);
assert.equal(Object.hasOwn(patchCall.body, "category"), false);
assert.equal(patchCall.body.domain_reset_to_auto, true);
assert.deepEqual(JSON.parse(JSON.stringify(patchCall.body.purposes)), ["tool"]);
assert.deepEqual(JSON.parse(JSON.stringify(S.content.tag_names)), ["AI", "效率"]);
const detailHtml = await readFile(new URL("../app/ui/index.html", import.meta.url), "utf8");
assert.match(detailHtml, /id="doc-star-btn"[^>]*data-act="doc-star"/);
assert.match(detailHtml, /id="doc-organization"/);
assert.match(detailHtml, /id="doc-property-editor"/);
console.log("PASS R13 & R14 UI tests");
