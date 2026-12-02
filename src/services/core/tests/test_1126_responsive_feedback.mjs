import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import vm from "node:vm";

const source = await readFile(new URL("../app/ui/app.js", import.meta.url), "utf8");

function openContentHarness(api, history = []) {
  const start = source.indexOf("  async function openContent(contentId) {");
  const end = source.indexOf("\n  function neighbour(", start);
  assert.ok(start >= 0 && end > start, "openContent must remain a callable UI entrypoint");
  const context = {
    S: {
      contentId: "old", content: { id: "old", title: "Old" }, markdown: "old body",
      versions: [], versionIndex: 0, contentReturn: { route: "library" }, previous: "library",
      libQuery: "", activeTagIds: [], activeFolderIds: [], libFilters: {}, history,
    },
    contentLoadSequence: 0,
    quickSearch: { value: "" },
    $(selector) { assert.equal(selector, "#doc-quick-search"); return context.quickSearch; },
    quickEntries() { return context.S.history.filter((entry) => entry.content.title.includes(context.S.quickQuery)); },
    api,
    renderCalls: [],
    locatedContents: [],
    locateQuickContent(id) { context.locatedContents.push(id); },
    historyWrites: [],
    trackUsage() {},
    toast() {},
    idOf(entry) { return entry?.id || entry?.content?.id || ""; },
    contentOf(entry) { return entry?.content || entry || {}; },
    URL,
    window: {
      location: { href: "http://127.0.0.1/ui/" },
      history: { replaceState(_state, _title, url) { context.historyWrites.push(String(url)); } },
    },
  };
  context.renderContentBody = () => context.renderCalls.push({
    type: "body", id: context.S.contentId, loading: context.S.contentLoading,
    title: context.S.content?.title || "", error: context.S.contentError,
  });
  context.renderQuickList = () => context.renderCalls.push({ type: "quick", id: context.S.contentId });
  vm.createContext(context);
  vm.runInContext(`${source.slice(start, end)}\nglobalThis.openContent = openContent;`, context);
  return context;
}

function deferred() {
  let resolve;
  const promise = new Promise((done) => { resolve = done; });
  return { promise, resolve };
}

function deferredContentApi() {
  const calls = new Map();
  const api = (path) => {
    const [, , contentId, kind] = path.split("/");
    const key = `${contentId}:${kind}`;
    const list = calls.get(key) || [];
    const pending = deferred();
    list.push(pending);
    calls.set(key, list);
    return pending.promise;
  };
  return {
    api,
    resolve(contentId, index, { title, markdown }) {
      calls.get(`${contentId}:result`)[index].resolve({ content: { id: contentId, title } });
      calls.get(`${contentId}:summary-versions`)[index].resolve([
        { markdown, version_number: 1, created_at: "2026-11-26T00:00:00Z" },
      ]);
    },
  };
}

test("opening content shows the selected item and loading state before requests settle", async () => {
  const pending = deferredContentApi();
  const context = openContentHarness(pending.api, [{ content: { id: "A", title: "Cached A" } }]);
  context.S.quickQuery = context.quickSearch.value = "stale search";
  const request = context.openContent("A");

  assert.equal(context.S.contentId, "A");
  assert.match(context.historyWrites.at(-1), /content_id=A/);
  assert.equal(context.S.contentLoading, true);
  assert.equal(context.S.quickQuery, "");
  assert.equal(context.quickSearch.value, "");
  assert.deepEqual(context.locatedContents, ["A"]);
  assert.deepEqual(context.renderCalls.slice(0, 2).map((call) => call.type), ["quick", "body"]);
  assert.equal(context.renderCalls[0].id, "A");
  assert.equal(context.renderCalls[1].loading, true);
  assert.equal(context.renderCalls[1].title, "Cached A");

  pending.resolve("A", 0, { title: "A", markdown: "A body" });
  await request;
  assert.equal(context.S.contentLoading, false);
  assert.equal(context.S.content.id, "A");
  assert.equal(context.S.markdown, "A body");
  assert.deepEqual(context.locatedContents, ["A"]);
});

test("rapid A to B to A navigation only applies the latest A response", async () => {
  const pending = deferredContentApi();
  const context = openContentHarness(pending.api);
  const firstA = context.openContent("A");
  const middleB = context.openContent("B");
  const latestA = context.openContent("A");

  pending.resolve("A", 1, { title: "A latest", markdown: "A latest body" });
  await latestA;
  pending.resolve("B", 0, { title: "B", markdown: "B body" });
  await middleB;
  pending.resolve("A", 0, { title: "A stale", markdown: "A stale body" });
  await firstA;

  assert.equal(context.S.contentId, "A");
  assert.equal(context.S.content.title, "A latest");
  assert.equal(context.S.markdown, "A latest body");
});

test("a failed detail request shows an error and retry even when cached content exists", async () => {
  const context = openContentHarness(
    async () => { throw new Error("offline"); },
    [{ content: { id: "A", title: "Cached A" } }],
  );
  await context.openContent("A");
  assert.equal(context.S.contentLoading, false);
  assert.equal(context.S.content.id, "A");
  assert.equal(context.S.contentError, true);
  assert.equal(context.renderCalls.filter((call) => call.type === "body").at(-1).error, true);
  assert.match(source, /data-act="doc-retry"/);
  assert.match(source, /case "doc-retry"/);
});

test("switching ask sessions highlights the selection and clears messages immediately", () => {
  const marker = 'const session = target.closest?.("[data-session]");';
  const start = source.indexOf(marker);
  const end = source.indexOf('const outline = target.closest?.("[data-outline]");', start);
  assert.ok(start >= 0 && end > start, "session click handler must remain explicit");
  const branch = source.slice(start, end);
  assert.ok(branch.indexOf("S.sessionId = session.dataset.session;") < branch.indexOf("renderAsk();"));
  assert.ok(branch.indexOf("S.sessionDetail = null;") < branch.indexOf("renderAsk();"));
  assert.ok(branch.indexOf("renderAsk();") < branch.indexOf("await loadAskSession(S.sessionId)"));
});

test("rapid return to an ask session only applies its latest load", async () => {
  const start = source.indexOf("  async function loadAskSession(sessionId) {");
  const end = source.indexOf("\n  async function askSend()", start);
  assert.ok(start >= 0 && end > start, "loadAskSession must remain an explicit request boundary");
  const pending = [];
  const context = {
    S: { sessionId: "A", sessionDetail: null, lastQueryId: null, askQueries: new Map() },
    askSessionLoadSeq: 0,
    askQueryUpdateSeq: 0,
    ASK_ACTIVE_STATUSES: new Set(),
    api() {
      const request = deferred();
      pending.push(request);
      return request.promise;
    },
    updateAskQuery() {},
    renderAskStream() {},
    watchAskQuery() {},
    toast() {},
  };
  vm.createContext(context);
  vm.runInContext(`${source.slice(start, end)}\nglobalThis.loadAskSession = loadAskSession;`, context);

  const firstA = context.loadAskSession("A");
  const middleB = context.loadAskSession("B");
  const latestA = context.loadAskSession("A");
  pending[2].resolve({ messages: [{ id: "A-latest" }] });
  await latestA;
  pending[1].resolve({ messages: [{ id: "B" }] });
  await middleB;
  pending[0].resolve({ messages: [{ id: "A-stale" }] });
  await firstA;

  assert.equal(context.S.sessionDetail.messages[0].id, "A-latest");
});

test("opening trash navigates immediately and late responses do not pull the user back", () => {
  const start = source.indexOf('case "lib-trash":');
  const end = source.indexOf('case "lib-total":', start);
  assert.ok(start >= 0 && end > start, "trash navigation action must remain explicit");
  const branch = source.slice(start, end);
  assert.ok(branch.indexOf('go("trash")') >= 0);
  assert.ok(branch.indexOf('go("trash")') < branch.indexOf("await api(") || branch.indexOf('go("trash")') < branch.indexOf('await refresh("trash")'));
  assert.match(branch, /S\.route\s*===\s*"trash"/);
});

test("settings actions stay disabled through redraw and ignore duplicate clicks", async () => {
  const start = source.indexOf("  const SETTINGS_ACTION_BUSY_LABELS = {");
  const end = source.indexOf("\n  async function onAction(", start);
  assert.ok(start >= 0 && end > start, "settings busy-action runner must exist");

  let finish;
  let actionCalls = 0;
  const makeButton = (label) => {
    const icon = { nodeType: 1 };
    const text = { nodeType: 3, textContent: label };
    const button = {
      dataset: { act: "settings-save" }, childNodes: [icon, text], disabled: false,
      querySelector() { return null; },
    };
    Object.defineProperty(button, "textContent", {
      get() { return text.textContent; },
      set(value) { text.textContent = value; },
    });
    return button;
  };
  const firstButton = makeButton("保存更改");
  const panel = { buttons: [firstButton] };
  const context = {
    S: { route: "settings", settingsBusyActions: new Set() },
    onAction() {
      actionCalls += 1;
      return new Promise((resolve) => { finish = resolve; });
    },
    $() { return panel; },
    $$(_selector, pane) { return pane.buttons; },
    Node: { TEXT_NODE: 3 },
  };
  vm.createContext(context);
  vm.runInContext(`${source.slice(start, end)}\nglobalThis.runSettingsAction = runSettingsAction;\nglobalThis.syncSettingsActionState = syncSettingsActionState;`, context);

  const first = context.runSettingsAction("settings-save", firstButton);
  assert.equal(firstButton.disabled, true);
  assert.equal(firstButton.textContent, "保存中…");
  assert.equal(firstButton.childNodes[0].nodeType, 1);
  assert.equal(actionCalls, 1);

  await context.runSettingsAction("settings-save", firstButton);
  assert.equal(actionCalls, 1);

  const redrawnButton = makeButton("保存更改");
  panel.buttons = [redrawnButton];
  context.syncSettingsActionState(panel);
  assert.equal(redrawnButton.disabled, true);
  assert.equal(redrawnButton.textContent, "保存中…");

  finish("saved");
  await first;
  assert.equal(context.S.settingsBusyActions.has("settings-save"), false);
  assert.equal(redrawnButton.disabled, false);
  assert.equal(redrawnButton.textContent, "保存更改");
  for (const action of ["clear-secret", "conn-toggle", "access-token-reveal", "access-token-reset"]) {
    assert.match(source, new RegExp(`\\"${action}\\":`));
  }
  assert.match(source, /withSettingsBusy\("access-token-reveal"/);
  assert.match(source, /withSettingsBusy\("access-token-reset"/);
});
