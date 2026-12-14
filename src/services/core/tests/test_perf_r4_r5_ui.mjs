import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import vm from "node:vm";

const source = await readFile(new URL("../app/ui/app.js", import.meta.url), "utf8");

const renderStart = source.indexOf("  function renderTrash() {");
const busyStart = source.indexOf("  async function withTrashItemBusy(", renderStart);
const trashEnd = source.indexOf("\n  /* ------------------------- 图三/四", busyStart);
const actionStart = source.indexOf("  async function onAction(act, target) {");
const actionEnd = source.indexOf("\n  /* ------------------------- 图三/四", actionStart);
const buttonBusyStart = source.indexOf("  async function withButtonBusy(");
const contentDeleteBusyStart = source.indexOf("  async function withContentDeleteBusy(", buttonBusyStart);
assert.ok(renderStart >= 0 && busyStart > renderStart && trashEnd > busyStart);
assert.ok(actionStart >= 0 && actionEnd > actionStart);
assert.ok(buttonBusyStart >= 0 && contentDeleteBusyStart > buttonBusyStart);

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

function fixture({ post, del } = {}) {
  const nodes = new Map([
    ["#trash-list", { innerHTML: "" }],
    ["[data-act='trash-restore-all']", { hidden: false, disabled: false, textContent: "全部恢复" }],
    ["[data-act='trash-purge-all']", { hidden: false, disabled: false, textContent: "全部删除" }],
  ]);
  const prompts = [];
  const notices = [];
  const context = {
    S: {
      trash: [
        { content: { id: "a", title: "内容 A" } },
        { content: { id: "b", title: "内容 B" } },
      ],
      trashBusyAction: null,
      trashBusyItem: null,
      trashLoading: false,
      trashLoadFailed: false,
      uiActionBusy: new Set(),
    },
    $: (selector) => nodes.get(selector),
    contentOf: (entry) => entry?.content || entry,
    idOf: (entry) => entry?.content?.id || entry?.id,
    coverHtml: () => "",
    esc: (value) => String(value ?? ""),
    post: post || (async () => ({})),
    del: del || (async () => ({})),
    refresh: async () => true,
    toast: (message) => notices.push(message),
    requestConfirmation: (_message, _confirm, callback) => { prompts.push(callback); },
    Promise,
  };
  vm.createContext(context);
  vm.runInContext(
    source.slice(buttonBusyStart, contentDeleteBusyStart)
      + source.slice(renderStart, busyStart)
      + source.slice(busyStart, trashEnd)
      + source.slice(actionStart, actionEnd),
    context,
  );
  return { context, nodes, prompts, notices };
}

test("R4 row restore locks every trash action until refresh completes and ignores re-entry", async () => {
  const request = deferred();
  let posts = 0;
  const { context, nodes } = fixture({ post: () => { posts += 1; return request.promise; } });

  const pending = context.onAction("trash-restore", { dataset: { id: "a" } });
  await Promise.resolve();
  assert.deepEqual({ ...context.S.trashBusyItem }, { id: "a", action: "restore" });
  assert.equal(nodes.get("[data-act='trash-restore-all']").disabled, true);
  assert.equal(nodes.get("[data-act='trash-purge-all']").disabled, true);
  assert.match(nodes.get("#trash-list").innerHTML, /恢复中…/);
  assert.equal((nodes.get("#trash-list").innerHTML.match(/disabled/g) || []).length, 4);

  await context.onAction("trash-restore", { dataset: { id: "b" } });
  await context.onAction("trash-restore-all", { dataset: {} });
  assert.equal(posts, 1);

  request.resolve({});
  await pending;
  assert.equal(context.S.trashBusyItem, null);
  assert.equal(nodes.get("[data-act='trash-restore-all']").disabled, false);
});

test("R4 purge cancellation does not lock; confirmed slow and failed requests release the row lock", async () => {
  const request = deferred();
  let deletes = 0;
  const { context, nodes, prompts } = fixture({
    del: () => { deletes += 1; return request.promise; },
  });

  context.onAction("trash-purge", { dataset: { id: "a" } });
  assert.equal(context.S.trashBusyItem, null);
  assert.equal(prompts.length, 1);

  const pending = prompts[0]();
  await Promise.resolve();
  assert.deepEqual({ ...context.S.trashBusyItem }, { id: "a", action: "purge" });
  assert.match(nodes.get("#trash-list").innerHTML, /删除中…/);
  assert.equal((nodes.get("#trash-list").innerHTML.match(/disabled/g) || []).length, 4);
  request.resolve({});
  await pending;
  assert.equal(deletes, 1);
  assert.equal(context.S.trashBusyItem, null);

  const failing = fixture({ del: async () => { throw new Error("purge failed"); } });
  failing.context.onAction("trash-purge", { dataset: { id: "b" } });
  await failing.prompts[0]();
  assert.equal(failing.context.S.trashBusyItem, null);
  assert.match(failing.notices.join(" "), /purge failed/);
});

test("R4 bulk restore and item actions are mutually exclusive", async () => {
  const request = deferred();
  const { context, nodes } = fixture({ post: () => request.promise });
  const pending = context.onAction("trash-restore-all", { dataset: {} });
  await Promise.resolve();
  assert.equal(context.S.trashBusyAction, "restore");
  assert.equal((nodes.get("#trash-list").innerHTML.match(/disabled/g) || []).length, 4);
  await context.onAction("trash-restore", { dataset: { id: "a" } });
  request.resolve({ succeeded: 2, failed: [] });
  await pending;
  assert.equal(context.S.trashBusyAction, null);
});

test("detail property save snapshots its content target before awaiting tag creation", () => {
  const tagsStart = source.indexOf('      case "doc-save-properties": {');
  const tagsEnd = source.indexOf('      case "doc-edit": {', tagsStart);
  const introStart = source.indexOf('      case "doc-save": {', tagsEnd);
  const introEnd = source.indexOf('      case "doc-intro-regen": {', introStart);
  assert.ok(tagsStart >= 0 && tagsEnd > tagsStart && introStart > tagsEnd && introEnd > introStart);
  for (const branch of [source.slice(tagsStart, tagsEnd), source.slice(introStart, introEnd)]) {
    assert.match(branch, /const targetContentId = S\.contentId;/);
    assert.match(branch, /S\.contentId === targetContentId/);
  }
});

test("delayed detail property save patches A and leaves the newly selected B untouched", async () => {
  const request = deferred();
  const { context } = fixture({ post: () => request.promise });
  const contentA = { id: "a", category: "旧A", tag_ids: [], tag_names: [], introduction: "A简介" };
  const contentB = { id: "b", category: "旧B", tag_ids: [], tag_names: [], introduction: "B简介" };
  context.S.contentId = "a";
  context.S.content = contentA;
  context.S.history = [{ content: contentA }, { content: contentB }];
  context.S.tags = [];
  context.renderLibrary = () => {};
  context.renderContentBody = () => { throw new Error("B detail must not be redrawn by A's save"); };
  context.patch = async (path, body) => {
    assert.equal(path, "/contents/a");
    assert.equal(body.tag_ids.length, 1);
    assert.equal(body.tag_ids[0], "tag-a");
    assert.equal(Object.hasOwn(body, "category"), false);
    return { tag_ids: ["tag-a"], tag_names: ["新标签"], purposes: [], domain_ids: [], domain_names: [], domain_override_state: "cleared" };
  };
  context.api = async () => [{ id: "tag-a", name: "新标签" }];
  context.renderLibrary = () => {};
  context.patchContentInMemory = (id, partial) => {
    const content = id === "a" ? contentA : contentB;
    Object.assign(content, partial);
    return content;
  };
  context.humanizeApiError = (message) => String(message);
  context.toast = () => {};
  const input = { value: "新标签" };
  const editor = { hidden: false, querySelectorAll: () => [] };
  const autoDomain = { checked: false };
  context.$ = (selector) => selector === "#doc-tag-input" ? input
    : selector === "#doc-property-editor" ? editor
      : selector === "#doc-domain-auto" ? autoDomain : undefined;
  context.$$ = () => [];
  const button = { textContent: "保存", disabled: false, isConnected: true };

  const pending = context.onAction("doc-save-properties", button);
  await Promise.resolve();
  assert.equal(button.disabled, true);
  assert.equal(button.textContent, "保存中…");
  context.S.contentId = "b";
  context.S.content = contentB;
  request.resolve({ id: "tag-a", name: "新标签" });
  await pending;

  assert.equal(Array.from(contentA.tag_ids).join(","), "tag-a");
  assert.equal(contentB.tag_ids.length, 0);
  assert.equal(contentB.category, "旧B");
  assert.equal(context.S.content, contentB);
  assert.equal(editor.hidden, false);
  assert.equal(button.disabled, false);
  assert.equal(button.textContent, "保存");
});

test("R5 remote access login ignores repeats while pending and restores controls after failure", async () => {
  const html = await readFile(new URL("../app/ui/access.html", import.meta.url), "utf8");
  const script = html.match(/<script>([\s\S]*?)<\/script>/)?.[1];
  assert.ok(script);
  const listeners = {};
  const request = deferred();
  const form = {
    addEventListener: (event, callback) => { listeners[event] = callback; },
    querySelector: () => button,
  };
  const input = { value: "secret", disabled: false };
  const button = { disabled: false, textContent: "进入" };
  const error = { hidden: true, textContent: "" };
  let requests = 0;
  const context = {
    document: { getElementById: (id) => ({ "access-form": form, "access-token": input, "access-error": error })[id] },
    window: { location: { hash: "", pathname: "/access", replace() {} } },
    history: { replaceState() {} },
    URLSearchParams,
    fetch: () => { requests += 1; return request.promise; },
    JSON,
  };
  vm.createContext(context);
  vm.runInContext(script, context);
  listeners.submit({ preventDefault() {} });
  await Promise.resolve();
  assert.equal(requests, 1);
  assert.equal(input.disabled, true);
  assert.equal(button.disabled, true);
  assert.equal(button.textContent, "登录中…");
  listeners.submit({ preventDefault() {} });
  assert.equal(requests, 1);
  request.resolve({ status: 401 });
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(input.disabled, false);
  assert.equal(button.disabled, false);
  assert.equal(button.textContent, "进入");
  assert.equal(error.hidden, false);
  assert.equal(error.textContent, "令牌不正确");
});

test("R5 chunking maintenance keeps its busy lock through selection updates", async () => {
  const devSource = await readFile(new URL("../app/ui/_legacy/dev-rag.js", import.meta.url), "utf8");
  const button = { disabled: false, textContent: "" };
  const start = devSource.indexOf("function updateChunkingSelection() {");
  const end = devSource.indexOf("\nfunction renderChunkingSamples", start);
  assert.ok(start >= 0 && end > start);
  const context = {
    chunkingRunBusy: true,
    chunkingRun: button,
    selectedChunkingContentIds: () => ["a"],
  };
  vm.createContext(context);
  vm.runInContext(`${devSource.slice(start, end)}\nupdateChunkingSelection();`, context);
  assert.equal(button.disabled, true);
  assert.equal(button.textContent, "重建中…");
  assert.match(devSource, /if \(chunkingRunBusy \|\| !contentIds\.length \|\| contentIds\.length > 5\) return/);
  assert.match(devSource, /const tagReviewBusy = new Map\(\)/);
  assert.match(devSource, /if \(tagReviewBusy\.has\(tagId\)\) return/);
  assert.match(devSource, /busyDecision === decision\) button\.textContent = "提交中…"/);
});

test("R5 queue reorder renders cards as non-draggable while the move is pending", () => {
  const start = source.indexOf("  function jobRowHtml(job, options = {}) {");
  const end = source.indexOf("\n  function collectionRowHtml(", start);
  assert.ok(start >= 0 && end > start);

  function renderRow(queueMoveBusy, options = { zone: 0 }) {
    const context = {
      queueMoveBusy,
      jobActionsInFlight: new Map(),
      jobsBatchBusy: false,
      expandedJobs: new Set(),
      S: { selectedJobs: new Set(), jobEditMode: false },
      JOB_CHECKPOINT_STAGE: {},
      JOB_STAGE_LABEL: {},
      jobState: () => ({ key: "waiting", label: "等待中", act: "job-resume", action: "继续" }),
      jobVisionBadge: () => "",
      humanizeFailure: () => null,
      esc: (value) => String(value ?? ""),
      jobTitle: (job) => job.title,
      jobCover: () => "",
    };
    vm.createContext(context);
    vm.runInContext(
      `${source.slice(start, end)}\nglobalThis.renderedRow = jobRowHtml({ id: "pending-job", title: "等待任务" }, ${JSON.stringify(options)});`,
      context,
    );
    return context.renderedRow;
  }

  assert.match(renderRow(false), /draggable="true" data-drag-job="pending-job"/);
  assert.doesNotMatch(renderRow(true), /draggable="true"/);
  assert.doesNotMatch(renderRow(false, { zone: 1 }), /draggable="true"/);
  assert.doesNotMatch(renderRow(false, { zone: 0, child: true }), /draggable="true"/);
});
