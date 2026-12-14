import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import vm from "node:vm";

const uiRoot = new URL("../app/ui/", import.meta.url);
const [html, css, source] = await Promise.all([
  readFile(new URL("index.html", uiRoot), "utf8"),
  readFile(new URL("style.css", uiRoot), "utf8"),
  readFile(new URL("app.js", uiRoot), "utf8"),
]);

function functionSource(name) {
  const start = source.search(new RegExp(`^  (?:async )?function ${name}\\(`, "m"));
  assert.notEqual(start, -1, `${name} must be implemented as a standalone UI behavior`);
  const nextFunction = [
    source.indexOf("\n  function ", start + 1),
    source.indexOf("\n  async function ", start + 1),
  ].filter((index) => index >= 0);
  const end = nextFunction.length ? Math.min(...nextFunction) : source.length;
  return source.slice(start, end);
}

test("R5 provides two entry points and an isolated ai-triage view", () => {
  assert.match(html, /id="ai-triage-view"/);
  assert.match(html, /data-act="ai-triage-open"/);
  assert.match(html, /data-act="ai-triage-open-selected"/);
  assert.match(html, /id="ai-triage-scope-title-filter"/);
  const viewStart = html.indexOf('id="ai-triage-view"');
  const viewEnd = html.indexOf('id="lib-groups-view"', viewStart);
  const view = viewStart >= 0 && viewEnd > viewStart ? html.slice(viewStart, viewEnd) : "";
  assert.ok(view, "the triage view must remain inside the library screen");
  for (const [, action] of view.matchAll(/data-act="([^"]+)"/g)) {
    assert.match(action, /^ai-triage-/, `unexpected action namespace: ${action}`);
  }
  for (const [, id] of view.matchAll(/\bid="([^"]+)"/g)) {
    assert.match(id, /^ai-triage-/, `unexpected DOM id: ${id}`);
  }
  assert.match(html, /data-act="ai-triage-open"[\s\S]{0,180}data-act="lib-groups-open"/);
  assert.match(html, /data-act="ai-triage-open-selected"/);
});

test("R5 scope presets filter titles with collection prefixes and preserve selected group filtering", () => {
  const body = functionSource("aiTriageScopeEntries");
  const context = {
    S: {
      history: [
        { content: { id: "a", title: "剪辑流程", tag_ids: ["t1"], domain_ids: ["T01"] } },
        { content: { id: "b", title: "检索方法", tag_ids: [], domain_ids: ["T01"] } },
        { content: { id: "c", title: "镜头复盘", tag_ids: ["t1"], domain_ids: [] } },
      ],
      aiTriage: {
        scopeMode: "all", scopeGroupIds: new Set(), scopeTitleFilter: "",
      },
    },
    contentOf: (entry) => entry.content,
    aiTriageEntryTitle: (entry) => entry.content.id === "a"
      ? "[剪辑合集] 剪辑流程" : entry.content.title,
  };
  vm.createContext(context);
  vm.runInContext(`${body}\nglobalThis.ids = () => aiTriageScopeEntries().map((entry) => entry.content.id);`, context);

  assert.deepEqual(Array.from(context.ids()), ["a", "b", "c"]);
  context.S.aiTriage.scopeMode = "without-tag";
  assert.deepEqual(Array.from(context.ids()), ["b"]);
  context.S.aiTriage.scopeMode = "without-domain";
  assert.deepEqual(Array.from(context.ids()), ["c"]);
  context.S.aiTriage.scopeMode = "domain";
  context.S.aiTriage.scopeGroupIds = new Set(["T01"]);
  assert.deepEqual(Array.from(context.ids()), ["a", "b"]);
  context.S.aiTriage.scopeMode = "tag";
  context.S.aiTriage.scopeGroupIds = new Set(["t1"]);
  context.S.aiTriage.scopeTitleFilter = "剪辑合集";
  assert.deepEqual(Array.from(context.ids()), ["a"]);
});

test("R5 candidate and target selection stay linked in both directions", () => {
  const bodies = [
    "aiTriageCurrentDraft", "setAiTriageCandidateSelected", "aiTriageToggleExistingGroup",
    "aiTriageRemoveTarget", "aiTriageSetKind", "aiTriageCreateGroup",
  ].map(functionSource).join("\n");
  const tagDraft = {
    existingIds: new Set(),
    newGroups: [],
    candidates: [
      { id: "existing-suggestion", existing_group_id: "tag-1", selected: false },
      { id: "new-suggestion", client_id: "new-1", name: "剪辑", selected: false },
    ],
  };
  const context = {
    S: { aiTriage: { activeKind: "tag", manualSequence: 0, byKind: { tag: tagDraft, domain: {
      existingIds: new Set(), newGroups: [], candidates: [],
    } } } },
    renderAiTriage: () => {},
    $: () => ({ value: "人工分组" }),
  };
  vm.createContext(context);
  vm.runInContext(`${bodies}\nglobalThis.toggle = setAiTriageCandidateSelected;`, context);
  context.toggleExisting = context.aiTriageToggleExistingGroup;
  context.removeTarget = context.aiTriageRemoveTarget;
  context.switchKind = context.aiTriageSetKind;
  context.createGroup = context.aiTriageCreateGroup;

  context.toggle("existing-suggestion", true);
  assert.equal(tagDraft.existingIds.has("tag-1"), true);
  context.toggleExisting("tag-1");
  assert.equal(tagDraft.candidates[0].selected, false);
  context.toggleExisting("tag-1");
  assert.equal(tagDraft.candidates[0].selected, true);
  context.toggle("new-suggestion", true);
  assert.deepEqual(tagDraft.newGroups.map((group) => group.client_id), ["new-1"]);
  context.removeTarget("new-1");
  assert.equal(tagDraft.candidates[1].selected, false);
  assert.equal(tagDraft.newGroups.length, 0);
  context.createGroup();
  assert.deepEqual(tagDraft.newGroups.map((group) => group.name), ["人工分组"]);
  context.switchKind("domain");
  context.S.aiTriage.byKind.domain.existingIds.add("T01");
  context.switchKind("tag");
  assert.equal(tagDraft.existingIds.has("tag-1"), true);
  assert.equal(tagDraft.newGroups[0].name, "人工分组");
});

test("R5 suggestion retry preserves checked cards and cancellation clears only its request", async () => {
  const bodies = ["aiTriageCurrentDraft", "aiTriageSuggest", "aiTriageCancelSuggest"]
    .map(functionSource).join("\n");
  const selected = { id: "kept", client_id: "kept", name: "保留", selected: true };
  const unchecked = { id: "replaced", client_id: "replaced", name: "替换", selected: false };
  const draft = {
    candidates: [selected, unchecked], suggestSeq: 0, suggesting: false, suggestError: "",
    suggestController: null, goal: "方向",
  };
  const triage = {
    activeKind: "tag", scopeContents: new Set(["content-1"]), scopeMode: "all",
    byKind: { tag: draft, domain: {} },
  };
  const context = {
    S: { aiTriage: triage },
    AbortController,
    aiTriageRequireModel: () => true,
    aiTriageTargetGroups: () => [],
    aiTriageRequest: async () => ({ groups: [{ temp_id: "fresh", name: "新建议", kind: "tag", criterion: "" }] }),
    renderAiTriage: () => {},
  };
  vm.createContext(context);
  vm.runInContext(`${bodies}\nglobalThis.suggest = aiTriageSuggest; globalThis.cancel = aiTriageCancelSuggest;`, context);

  await context.suggest();
  assert.equal(draft.candidates[0], selected);
  assert.deepEqual(draft.candidates.map((candidate) => candidate.id), ["kept", "suggestion-1-0"]);

  const pendingDraft = {
    ...draft, candidates: [selected], suggestSeq: 0, suggesting: false, suggestError: "",
    suggestController: null,
  };
  triage.byKind.tag = pendingDraft;
  context.aiTriageRequest = (_path, _body, signal) => new Promise((_resolve, reject) => {
    signal.addEventListener("abort", () => reject(new Error("aborted")), { once: true });
  });
  const pending = context.suggest();
  assert.equal(pendingDraft.suggesting, true);
  context.cancel();
  await pending;
  assert.equal(pendingDraft.suggesting, false);
  assert.equal(pendingDraft.suggestSeq, 2);
  assert.equal(pendingDraft.suggestError, "已取消");
  assert.equal(pendingDraft.candidates[0], selected);
});

test("R5 keeps candidate controls independent when the service repeats a temp_id", async () => {
  const bodies = ["aiTriageSuggest", "setAiTriageCandidateSelected", "aiTriageRemoveTarget"]
    .map(functionSource).join("\n");
  const draft = {
    candidates: [{
      id: "old-picked", client_id: "old-picked", selected: true,
      existing_group_id: "existing-group", name: "已选分组", kind: "tag",
    }],
    existingIds: new Set(["existing-group"]), newGroups: [], goal: "", suggesting: false,
    suggestSeq: 0, suggestController: null, suggestError: "",
  };
  const triage = {
    activeKind: "tag", scopeContents: new Set(["content-1"]), scopeMode: "all",
  };
  const context = {
    S: { aiTriage: triage },
    AbortController, Date,
    aiTriageCurrentDraft: () => draft,
    aiTriageRequireModel: () => true,
    aiTriageTargetGroups: () => [],
    aiTriageRequest: async () => ({ groups: [
      { temp_id: "reused-id", name: "新组一", kind: "tag" },
      { temp_id: "reused-id", name: "新组二", kind: "tag" },
    ] }),
    renderAiTriage: () => {},
  };
  vm.createContext(context);
  vm.runInContext(`${bodies}\nglobalThis.suggest = aiTriageSuggest; globalThis.select = setAiTriageCandidateSelected; globalThis.remove = aiTriageRemoveTarget;`, context);

  await context.suggest();
  const generated = draft.candidates.filter((candidate) => candidate.name.startsWith("新组"));
  assert.equal(new Set(generated.map((candidate) => candidate.id)).size, 2);
  assert.equal(draft.candidates[0].selected, true);
  context.select(generated[1].id, true);
  context.select(generated[0].id, true);
  assert.deepEqual(
    draft.newGroups.map((group) => group.source_candidate_id).sort(),
    generated.map((group) => group.id).sort(),
  );
  context.remove(generated[0].client_id);
  assert.equal(generated[0].selected, false);
  assert.deepEqual(draft.newGroups.map((group) => group.source_candidate_id), [generated[1].id]);
});

test("R6 batch runner caps concurrency at three and records a partial failure", async () => {
  const body = functionSource("runAiTriageBatchPool");
  const authCheck = functionSource("aiTriageIsAuthFailure");
  const context = {
    S: { aiTriage: { runSeq: 4, controller: new AbortController(), circuitBroken: false } },
    Math,
  };
  vm.createContext(context);
  vm.runInContext(`${authCheck}\n${body}\nglobalThis.run = runAiTriageBatchPool;`, context);

  let active = 0;
  let maximum = 0;
  const succeeded = [];
  const failed = [];
  await context.run(
    [["a"], ["b"], ["c"], ["d"]], 4,
    async (batch) => {
      active += 1;
      maximum = Math.max(maximum, active);
      await new Promise((resolve) => setTimeout(resolve, 5));
      active -= 1;
      if (batch[0] === "b") throw Object.assign(new Error("HTTP 503"), { status: 503 });
      return { batch };
    },
    (batch) => succeeded.push(batch[0]),
    (batch, error) => failed.push([batch[0], error.status]),
  );

  assert.equal(maximum, 3);
  assert.deepEqual(succeeded.sort(), ["a", "c", "d"]);
  assert.deepEqual(failed, [["b", 503]]);
});

test("preview reports missing scope and groups from an enabled button", async () => {
  const context = {
    S: { aiTriage: { stage: "setup", scopeContents: new Set() }, history: [{ id: "a" }] },
    idOf: (item) => item.id,
    renderAiTriageSetup: () => {},
    aiTriageTargetGroups: () => [],
    aiTriageRequireModel: () => { throw new Error("invalid input reached model setup"); },
    toast: (message) => messages.push(message),
  };
  const messages = [];
  vm.createContext(context);
  vm.runInContext(`${functionSource("pruneAiTriageSelection")}\n${functionSource("aiTriageStartPreview")}\nglobalThis.start = aiTriageStartPreview;`, context);
  await context.start();
  context.S.aiTriage.scopeContents.add("a");
  await context.start();

  context.S.aiTriage.scopeContents.add("gone");
  await context.start();
  assert.deepEqual([...context.S.aiTriage.scopeContents], ["a"]);
  assert.match(messages[2], /移除 1 条失效/);

  assert.match(messages[0], /选择.*内容/);
  assert.match(messages[1], /请先选择或新建标签/);
  assert.doesNotMatch(html.match(/<button[^>]+id="ai-triage-preview-start"[^>]*>/)[0], /\bdisabled\b/);
  assert.doesNotMatch(functionSource("renderAiTriageSetup"), /ai-triage-preview-start.*\.disabled/);
});

test("an older backend gives a restart message and stops dispatching preview batches", async () => {
  const bodies = ["aiTriageRequest", "aiTriageIsAuthFailure", "runAiTriageBatchPool"]
    .map(functionSource).join("\n");
  const submitted = [];
  const failures = [];
  const context = {
    S: { aiTriage: { runSeq: 1, controller: new AbortController(), circuitBroken: false } },
    AbortController, setTimeout, clearTimeout,
    api: async (_path, { body }) => {
      submitted.push(body[0]);
      throw Object.assign(new Error("无法识别的错误"), { status: 404, detail: "Not Found" });
    },
  };
  vm.createContext(context);
  vm.runInContext(`${bodies}\nglobalThis.run = runAiTriageBatchPool; globalThis.request = aiTriageRequest;`, context);
  await assert.rejects(context.request("/triage/suggest", ["suggest"]), /重启.*服务/);
  const result = await context.run(
    [["a"], ["b"], ["c"], ["d"]], 1,
    (batch, signal) => context.request("/triage/preview", batch, signal),
    () => assert.fail("a route miss must not produce matches"),
    (_batch, error) => failures.push(error.message),
  );

  assert.deepEqual(submitted, ["suggest", "a", "b", "c"]);
  assert.equal(result.circuitBroken, true);
  assert.ok(failures.every((message) => /重启.*服务/.test(message)));
});

test("R6 401 and 403 abort the batch pool before it dispatches later batches", async () => {
  const bodies = ["aiTriageIsAuthFailure", "runAiTriageBatchPool"].map(functionSource).join("\n");
  const authErrors = [
    { status: 401 },
    { status: 403 },
    { status: 502, detail: "分拣预览失败：总结服务返回错误（HTTP 401）：无效密钥" },
    { status: 502, detail: "长文复核失败：总结服务返回错误（HTTP 403）：无权限" },
  ];
  for (const authError of authErrors) {
    const controller = new AbortController();
    const context = {
      S: { aiTriage: {
        runSeq: 9, controller, circuitBroken: false,
        activeRun: { next: 0, active: new Map() },
      } },
      Math,
    };
    vm.createContext(context);
    vm.runInContext(`${bodies}\nglobalThis.run = runAiTriageBatchPool;`, context);
    const submitted = [];
    const failures = [];
    const result = await context.run(
      [["first"], ["second"], ["third"], ["later"]], 9,
      (batch) => new Promise((resolve, reject) => {
        submitted.push(batch[0]);
        setTimeout(() => batch[0] === "first"
          ? reject(Object.assign(new Error(`HTTP ${authError.status}`), authError))
          : resolve(batch[0]), batch[0] === "first" ? 2 : 20);
      }),
      () => {},
      (batch, error) => failures.push([batch[0], error.status]),
    );
    assert.deepEqual(submitted.sort(), ["first", "second", "third"]);
    assert.equal(controller.signal.aborted, true);
    assert.equal(result.circuitBroken, true);
    assert.deepEqual(failures, [["first", authError.status]]);
  }
});

test("R6 discards a late response after the run sequence changes", async () => {
  const bodies = ["aiTriageIsAuthFailure", "runAiTriageBatchPool"].map(functionSource).join("\n");
  const controller = new AbortController();
  const triage = {
    runSeq: 12, controller, circuitBroken: false,
    activeRun: { next: 0, active: new Map() },
  };
  const context = { S: { aiTriage: triage }, Math };
  vm.createContext(context);
  vm.runInContext(`${bodies}\nglobalThis.run = runAiTriageBatchPool;`, context);
  let resolveLate;
  let notifyStarted;
  const started = new Promise((resolve) => { notifyStarted = resolve; });
  const success = [];
  const failure = [];
  const pending = context.run(
    [["slow"]], 12,
    () => new Promise((resolve) => { resolveLate = resolve; notifyStarted(); }),
    (batch) => success.push(batch[0]),
    (batch) => failure.push(batch[0]),
  );
  await started;
  triage.runSeq = 13;
  controller.abort();
  resolveLate({ late: true });
  await pending;
  assert.deepEqual(success, []);
  assert.deepEqual(failure, []);
});

test("R6 retries only failed preview/refine batches and checks the receipt before any resubmit", async () => {
  const retryBodies = ["aiTriagePriorMaybe", "aiTriageClearFailures", "aiTriageRetryFailed"]
    .map(functionSource).join("\n");
  const retryCalls = [];
  const triage = { activeKind: "tag", review: {
    failedBatches: [
      { ids: ["failed-preview"], phase: "preview" },
      { ids: ["failed-refine"], phase: "refine", priorMaybe: [] },
    ],
    failedIds: new Map(), failedRows: new Map(), retryIds: new Set(), retryDone: new Set(),
    needsRefineIds: new Set(), matchesByGroup: new Map([[
      "target-group", new Map([[
        "failed-refine", { group_id: "target-group", content_id: "failed-refine", tier: "maybe" },
      ]]),
    ]]),
    circuitError: new Error("auth"), analyzing: false, retrying: false,
  } };
  const retryContext = {
    S: { aiTriage: triage },
    aiTriageRequireModel: () => true,
    $: () => ({ hidden: false }),
    renderAiTriageReviewStats: () => {},
    aiTriageRunPreviewBatches: async (batches) => { retryCalls.push(["preview", batches]); return { circuitBroken: false }; },
    aiTriageRunRefine: async (retrying, batches) => { retryCalls.push(["refine", retrying, batches]); },
  };
  vm.createContext(retryContext);
  vm.runInContext(`${retryBodies}\nglobalThis.retry = aiTriageRetryFailed;`, retryContext);
  await retryContext.retry();
  assert.deepEqual(JSON.parse(JSON.stringify(retryCalls)), [
    ["preview", [["failed-preview"]]],
    ["refine", true, [["failed-refine"]]],
  ]);

  const checkBody = functionSource("aiTriageCheckApply");
  for (const status of [200, 404, 503]) {
    const calls = [];
    const payload = { apply_token: "stable-token" };
    const review = {
      applyPending: true, applyToken: "stable-token", applyPayload: payload,
      applying: false, applyError: "",
    };
    const checkContext = {
      S: { aiTriage: { review } },
      api: async (path) => {
        calls.push(["GET", path]);
        if (status !== 200) throw Object.assign(new Error(`HTTP ${status}`), { status });
        return { receipt: "found" };
      },
      aiTriageRequest: async (path, body) => { calls.push(["POST", path, body.apply_token]); return { receipt: "resubmitted" }; },
      aiTriageFinishApply: async (receipt) => { calls.push(["finish", receipt.receipt]); },
      renderAiTriageReviewStats: () => {},
      $: () => ({ hidden: false, textContent: "" }),
    };
    vm.createContext(checkContext);
    vm.runInContext(`${checkBody}\nglobalThis.check = aiTriageCheckApply;`, checkContext);
    await checkContext.check();
    assert.equal(calls[0][0], "GET");
    assert.equal(calls[0][1], "/triage/apply/stable-token");
    assert.equal(calls.some((call) => call[0] === "POST"), status === 404);
    if (status === 404) assert.deepEqual(calls[1], ["POST", "/triage/apply", "stable-token"]);
  }
});

test("R6 refines newly orphaned long text after a failed preview batch is retried", async () => {
  const retryBodies = ["aiTriagePriorMaybe", "aiTriageClearFailures", "aiTriageRetryFailed"]
    .map(functionSource).join("\n");
  const matches = new Map([[
    "g1", new Map([[
      "already-pending", { group_id: "g1", content_id: "already-pending", tier: "maybe" },
    ]]),
  ]]);
  const review = {
    failedBatches: [{ ids: ["new-long"], phase: "preview" }],
    failedIds: new Map([["new-long", "HTTP 503"]]), failedRows: new Map(),
    retryIds: new Set(), retryDone: new Set(), circuitError: null,
    analyzing: false, retrying: false,
    needsRefineIds: new Set(["already-pending"]), matchesByGroup: matches,
  };
  const refineCalls = [];
  const context = {
    S: { aiTriage: { activeKind: "tag", review } },
    aiTriageRequireModel: () => true,
    $: () => ({ hidden: false }),
    renderAiTriageReviewStats: () => {},
    aiTriageRunPreviewBatches: async (batches) => {
      review.needsRefineIds.add("new-long");
      matches.get("g1").set("new-long", {
        group_id: "g1", content_id: "new-long", tier: "maybe",
      });
      return { circuitBroken: false };
    },
    aiTriageRunRefine: async (retrying, batches) => refineCalls.push([retrying, batches]),
  };
  vm.createContext(context);
  vm.runInContext(`${retryBodies}\nglobalThis.retry = aiTriageRetryFailed;`, context);

  await context.retry();

  assert.deepEqual(JSON.parse(JSON.stringify(refineCalls)), [[true, [["new-long"]]]]);
});

test("R6 ignores an apply receipt after the review has moved to a newer run", async () => {
  const bodies = ["aiTriageFinishApply", "aiTriageApply"].map(functionSource).join("\n");
  const oldReview = { assignments: new Map(), applying: false, applyPending: false };
  const newReview = { assignments: new Map(), applying: false, applyPending: false };
  const triage = { activeKind: "tag", stage: "review", review: oldReview };
  const context = {
    S: { aiTriage: triage },
    newOperationId: () => "old-token",
    aiTriageMatchCount: () => 1,
    aiTriageBuildApplyPayload: (_review, token) => ({ apply_token: token }),
    renderAiTriageReviewStats: () => {},
    refresh: async () => {},
    renderAiTriage: () => {},
  };
  let resolveApply;
  let notifyRequest;
  const requestStarted = new Promise((resolve) => { notifyRequest = resolve; });
  context.aiTriageRequest = () => new Promise((resolve) => {
    resolveApply = resolve;
    notifyRequest();
  });
  vm.createContext(context);
  vm.runInContext(`${bodies}\nglobalThis.apply = aiTriageApply;`, context);

  const pendingApply = context.apply();
  await requestStarted;
  triage.review = newReview;
  resolveApply({ created_groups: [{ id: "old-group", name: "旧轮" }] });
  await pendingApply;

  assert.equal(triage.stage, "review");
  assert.equal(newReview.receipt, undefined);
  assert.equal(triage.appliedGroups, undefined);
});

test("R6 keeps the review in place while an apply receipt is pending", () => {
  const body = functionSource("aiTriageBackToSetup");
  for (const lock of ["applying", "applyPending"]) {
    const controller = new AbortController();
    const review = {
      applying: lock === "applying", applyPending: lock === "applyPending",
    };
    const triage = { review, stage: "review", controller, runSeq: 7 };
    const context = {
      S: { aiTriage: triage }, aiTriageRunSeq: 11, renderAiTriage: () => {},
    };
    vm.createContext(context);
    vm.runInContext(`${body}\nglobalThis.back = aiTriageBackToSetup;`, context);

    context.back();

    assert.equal(triage.review, review);
    assert.equal(triage.stage, "review");
    assert.equal(controller.signal.aborted, false);
  }
});

test("R6 appends completed review nodes without replacing existing rows", () => {
  const body = functionSource("appendAiTriageNode");
  const first = { id: "first" };
  const second = { id: "second" };
  const list = {
    children: [first],
    appendChild(node) { this.children.push(node); return node; },
  };
  const context = {};
  vm.createContext(context);
  vm.runInContext(`${body}\nglobalThis.append = appendAiTriageNode;`, context);

  context.append(list, second);
  assert.deepEqual(list.children, [first, second]);
});

test("R6 batch results do not append rows to inactive buckets", () => {
  const bodies = [
    "aiTriageIsAuthFailure", "aiTriageRecordFailedBatch", "aiTriageAppendMatch", "aiTriageAppendNonMatch",
  ].map(functionSource).join("\n");
  const lists = new Map(["group:g1", "group:g2", "maybe", "unmatched", "failed"]
    .map((bucket) => [bucket, { children: [] }]));
  const review = {
    activeBucket: "group:g1", targetGroups: [{ id: "g2", name: "目标二" }],
    matchesByGroup: new Map([["g2", new Map()]]),
    assignments: new Map([["g2", new Set()]]), rowByPair: new Map(), maybeRowByPair: new Map(),
    nonMatchRows: new Map(), unmatchedIds: new Set(), failedRows: new Map(),
    failedIds: new Map(), failedBatches: [], processedIds: new Set(), retrying: false,
  };
  const context = {
    S: { aiTriage: { review } },
    aiTriageReviewRow: (contentId, options) => ({
      contentId, quickAssign: Boolean(options.quickAssign), parentElement: null,
      remove() { this.parentElement = null; }, querySelector: () => null,
    }),
    aiTriageList: (bucket) => lists.get(bucket),
    appendAiTriageNode: (list, row) => { list.children.push(row); row.parentElement = list; return row; },
    renderAiTriageReviewStats: () => {},
    $: () => ({ hidden: true, textContent: "" }),
  };
  vm.createContext(context);
  vm.runInContext(`${bodies}\nglobalThis.addMatch = aiTriageAppendMatch; globalThis.addNonMatch = aiTriageAppendNonMatch; globalThis.fail = aiTriageRecordFailedBatch;`, context);

  context.addMatch({ group_id: "g2", content_id: "item-1", tier: "maybe" });
  context.addNonMatch("unmatched", "item-2");
  context.fail(["item-3"], new Error("HTTP 503"));

  assert.equal(lists.get("group:g2").children.length, 0);
  assert.equal(lists.get("maybe").children.length, 0);
  assert.equal(lists.get("unmatched").children.length, 0);
  assert.equal(lists.get("failed").children.length, 0);
});

test("R6 renders accumulated rows only when their bucket becomes active", () => {
  const helper = source.includes("function aiTriagePopulateBucket(")
    ? functionSource("aiTriagePopulateBucket") : "";
  const bodies = [
    "appendAiTriageNode", "aiTriageAppendMatch", "aiTriageActivateBucket",
  ].map(functionSource).concat(helper).filter(Boolean).join("\n");
  const buckets = ["group:g1", "group:g2", "maybe", "unmatched", "insufficient", "failed"];
  const lists = new Map(buckets.map((bucket) => [bucket, { children: [], appendChild(row) {
    this.children.push(row);
    row.parentElement = this;
    return row;
  } }]));
  const panels = new Map(buckets.map((bucket) => [bucket, {
    dataset: { aiTriagePanel: bucket }, hidden: true,
    firstElementChild: lists.get(bucket),
  }]));
  const match = { group_id: "g2", content_id: "item-1", tier: "maybe" };
  const review = {
    activeBucket: "group:g1", targetGroups: [{ id: "g1", name: "一" }, { id: "g2", name: "二" }],
    matchesByGroup: new Map([["g1", new Map()], ["g2", new Map([["item-1", match]])]]),
    assignments: new Map([["g1", new Set()], ["g2", new Set()]]),
    rowByPair: new Map(), maybeRowByPair: new Map(), nonMatchRows: new Map(),
    failedRows: new Map(), failedIds: new Map(), unmatchedIds: new Set(),
  };
  const nodes = new Map([
    ["#ai-triage-review-title", {}], ["#ai-triage-review-actions", {}],
    ["#ai-triage-continue", {}], ["#ai-triage-retry-failed", {}],
    ["#ai-triage-result-scroll", { scrollTop: 17 }],
  ]);
  const context = {
    S: { aiTriage: { review, activeBucket: review.activeBucket } },
    aiTriagePanel: (bucket) => panels.get(bucket),
    aiTriageList: (bucket) => lists.get(bucket),
    aiTriageReviewRow: (contentId, options) => ({
      contentId, quickAssign: Boolean(options.quickAssign), parentElement: null,
      remove() { this.parentElement = null; }, querySelector: () => null,
    }),
    $: (selector) => nodes.get(selector),
    $$: (selector) => selector === "[data-ai-triage-panel]" ? [...panels.values()] : [],
  };
  vm.createContext(context);
  vm.runInContext(`${bodies}\nglobalThis.addMatch = aiTriageAppendMatch; globalThis.activate = aiTriageActivateBucket;`, context);

  context.addMatch(match);
  assert.equal(lists.get("group:g2").children.length, 0);
  assert.equal(lists.get("maybe").children.length, 0);
  context.activate("group:g2");
  assert.equal(lists.get("group:g2").children.length, 1);
  context.activate("maybe");
  assert.equal(lists.get("maybe").children.length, 1);
});

test("R6 linking an item removes its old unmatched row, and refine only orphans it after its last match", () => {
  const appendMatch = functionSource("aiTriageAppendMatch");
  const applyRefine = functionSource("aiTriageApplyRefine");
  const unmatchedRow = { removed: false, remove() { this.removed = true; } };
  const review = {
    rowByPair: new Map(), maybeRowByPair: new Map(),
    nonMatchRows: new Map([["unmatched\u0000item-1", unmatchedRow]]),
    targetGroups: [{ id: "group-a", name: "A" }],
    assignments: new Map([["group-a", new Set(["item-1"])]]),
    assignmentOverrides: new Set(),
    matchesByGroup: new Map([[
      "group-a", new Map([["item-1", { group_id: "group-a", content_id: "item-1", tier: "high" }]]),
    ]]),
    insufficientIds: new Set(), unmatchedIds: new Set(["item-1"]),
  };
  const context = {
    S: { aiTriage: { review } },
    aiTriageReviewRow: () => ({ querySelector: () => null, remove() {} }),
    aiTriageList: () => ({ appendChild(node) { return node; } }),
    appendAiTriageNode: (_list, node) => node,
    aiTriageAppendNonMatch: (_bucket, id) => review.unmatchedIds.add(id),
    renderAiTriageReviewStats: () => {},
  };
  vm.createContext(context);
  vm.runInContext(`${appendMatch}\n${applyRefine}\nglobalThis.link = aiTriageAppendMatch; globalThis.refine = aiTriageApplyRefine;`, context);

  context.link({ group_id: "group-a", content_id: "item-1", tier: "high" });
  assert.equal(unmatchedRow.removed, true);
  assert.equal(review.nonMatchRows.has("unmatched\u0000item-1"), false);
  review.matchesByGroup.set("group-b", new Map([
    ["item-1", { group_id: "group-b", content_id: "item-1", tier: "maybe" }],
  ]));
  context.refine([{ group_id: "group-a", content_id: "item-1", tier: "none" }]);
  assert.equal(review.unmatchedIds.has("item-1"), false);
});

test("R6 apply in flight or awaiting its receipt keeps assignments locked", () => {
  const body = functionSource("aiTriageAssignContent");
  for (const lock of ["applying", "applyPending"]) {
    const assigned = new Set();
    const review = {
      applying: lock === "applying", applyPending: lock === "applyPending",
      matchesByGroup: new Map([["group-a", new Map()]]),
      assignments: new Map([["group-a", assigned]]),
      assignmentOverrides: new Set(),
      unmatchedIds: new Set(["item-1"]), targetGroups: [{ id: "group-a", name: "A" }],
      maybeRowByPair: new Map(), rowByPair: new Map(),
    };
    const context = {
      S: { aiTriage: { review, contentById: new Map([["item-1", {}]]) } },
      aiTriageAppendMatch: () => {},
      renderAiTriageReviewStats: () => {},
    };
    vm.createContext(context);
    vm.runInContext(`${body}\nglobalThis.assign = aiTriageAssignContent;`, context);
    context.assign("group-a", "item-1");
    assert.equal(assigned.has("item-1"), false);
    assert.equal(review.matchesByGroup.get("group-a").has("item-1"), false);
  }
});

test("R6 continue excludes insufficient and skipped items while retaining unassigned failures", () => {
  const body = functionSource("aiTriageUnassignedIds");
  const context = { S: { aiTriage: { review: {
    contentIds: ["assigned", "insufficient", "deleted", "failed", "remaining"],
    insufficientIds: new Set(["insufficient"]),
    assignments: new Map([["group-a", new Set(["assigned"])]]),
    receipt: { skipped: [{ content_id: "deleted", reason: "deleted" }] },
  } } } };
  vm.createContext(context);
  vm.runInContext(`${body}\nglobalThis.remaining = aiTriageUnassignedIds;`, context);
  assert.deepEqual(Array.from(context.remaining()), ["failed", "remaining"]);
});

test("R6 detail return restores the exact result bucket, picks, and scroll offset", () => {
  const body = functionSource("aiTriageRestoreReturn");
  const checkboxes = [
    { dataset: { aiTriageGroupId: "group-a", aiTriageContentId: "item-1" }, checked: false },
    { dataset: { aiTriageGroupId: "group-a", aiTriageContentId: "item-2" }, checked: false },
  ];
  const scroll = { scrollTop: 0 };
  const triage = {
    review: { assignments: new Map([["group-a", new Set(["item-1", "item-2"])]]), activeBucket: "group:group-a" },
    returnSnapshot: {
      bucket: "group:group-a", scrollTop: 427,
      assignments: new Map([["group-a", new Set(["item-1"])]]),
    },
  };
  const activated = [];
  const context = {
    S: { aiTriage: triage },
    aiTriageActivateBucket: (bucket, resetScroll) => activated.push([bucket, resetScroll]),
    $$: () => checkboxes,
    $: () => scroll,
    renderAiTriageReviewStats: () => {},
  };
  vm.createContext(context);
  vm.runInContext(`${body}\nglobalThis.restore = aiTriageRestoreReturn;`, context);
  context.restore();
  assert.deepEqual(activated, [["group:group-a", false]]);
  assert.deepEqual(checkboxes.map((checkbox) => checkbox.checked), [true, true]);
  assert.equal(scroll.scrollTop, 427);
  assert.equal(triage.review.assignments.get("group-a").has("item-1"), true);
  assert.equal(triage.review.assignments.get("group-a").has("item-2"), true);
});

test("R6 preserves explicit picks when long-text refinement changes the match tier", () => {
  const body = functionSource("aiTriageApplyRefine");
  for (const tier of ["maybe", "none"]) {
    const key = "group-a\u0000item-1";
    const row = { removed: false, remove() { this.removed = true; } };
    const review = {
      matchesByGroup: new Map([[
        "group-a", new Map([["item-1", {
          group_id: "group-a", content_id: "item-1", tier: "maybe",
        }]]),
      ]]),
      assignments: new Map([["group-a", new Set(["item-1"])]]),
      assignmentOverrides: new Set([key]),
      rowByPair: new Map([[key, row]]), maybeRowByPair: new Map(),
      insufficientIds: new Set(), unmatchedIds: new Set(),
    };
    const context = {
      S: { aiTriage: { review } },
      aiTriageAppendMatch: () => {},
      aiTriageAppendNonMatch: () => {},
      renderAiTriageReviewStats: () => {},
    };
    vm.createContext(context);
    vm.runInContext(`${body}\nglobalThis.refine = aiTriageApplyRefine;`, context);

    context.refine([{ group_id: "group-a", content_id: "item-1", tier }]);

    assert.equal(review.assignments.get("group-a").has("item-1"), true, `${tier} must not unpick a manual choice`);
    assert.equal(review.matchesByGroup.get("group-a").has("item-1"), true, `${tier} must retain the manually chosen row`);
    assert.equal(row.removed, false, `${tier} must not remove the manually chosen row`);
  }
});

test("R6 includes circuit recovery, exact detail return, done navigation, and native layout contracts", () => {
  assert.match(css, /#ai-triage-view[^{}]*\{[^}]*height:\s*100vh/);
  assert.match(css, /grid-template-columns:\s*250px minmax\(0, 1fr\)/);
  assert.match(css, /min-inline-size:\s*calc\(5em \+ 28px\)/);
  assert.match(source, /AbortController/);
  assert.match(source, /runSeq/);
  assert.match(source, /ai-triage-retry-failed/);
  assert.match(source, /needs_refine_ids/);
  assert.match(source, /apply_token/);
  assert.match(source, /window\.__kbBack/);
  assert.match(source, /route:\s*"ai-triage"/);
  assert.match(functionSource("aiTriageOpenContent"), /go\("content",\s*\{\s*contentId\s*\}\)/);
  assert.match(source, /scrollTop\s*=\s*0/);
  for (const action of [
    "ai-triage-suggest-cancel", "ai-triage-stop", "ai-triage-apply-check",
    "ai-triage-continue", "ai-triage-view-applied",
  ]) assert.match(`${html}\n${source}`, new RegExp(`data-act="${action}"`));
  assert.match(html, /分析失败/);
  assert.match(source, /summary_api_key_configured/);
  assert.match(source, /核对保存结果/);
  assert.match(source, /error\.status\s*!==\s*404/);
  assert.match(functionSource("aiTriageReviewRow"), /coverHtml\(content, false\)/);
  assert.match(source, /index \+= 15\) batches\.push/);
  assert.match(source, /slice\(0, 20\)[\s\S]*?index \+= 5/);
  assert.match(functionSource("renderAiTriageReviewStats"), /review\.analyzing \|\| review\.applying/);
  assert.match(functionSource("aiTriageRetryFailed"), /batch\.phase === "preview"/);
  assert.match(functionSource("aiTriageRetryFailed"), /batch\.phase === "refine"/);
  assert.match(functionSource("aiTriageStop"), /controller\?\.abort\(\)/);
  assert.match(functionSource("aiTriageBackToSetup"), /runSeq = \+\+aiTriageRunSeq/);
  assert.match(functionSource("runAiTriageBatchPool"), /sequence !== triage\.runSeq/);
});

test("aiTriageRequest wraps read-only DOMException timeout and 404 Not Found without mutating original errors", async () => {
  const bodies = [
    source.slice(source.indexOf("  const JOB_STAGE_ORDER ="), source.indexOf("  /* R1/R3/R10：")),
    functionSource("api"),
    functionSource("aiTriageRequest"),
  ].join("\n");

  const scheduled = [];
  let nextTimerId = 1;
  const cleared = [];
  const abortError = new DOMException("The operation was aborted.", "AbortError");
  const frozenError = Object.freeze(new Error("frozen failure"));

  let mode = "timeout-dom-exception";
  const context = {
    API: "/api/v1",
    AbortController,
    DOMException,
    esc: String,
    setTimeout: (fn, ms) => {
      const id = nextTimerId++;
      scheduled.push({ id, fn, ms });
      return id;
    },
    clearTimeout: (id) => cleared.push(id),
    fetch: async (_url, init) => {
      if (mode === "timeout-dom-exception") {
        assert.equal(init.signal.aborted, true);
        throw abortError;
      }
      if (mode === "timeout-frozen") {
        assert.equal(init.signal.aborted, true);
        throw frozenError;
      }
      if (mode === "404-not-found") {
        return {
          ok: false,
          status: 404,
          clone: () => ({ json: async () => ({}) }),
          json: async () => ({ detail: "Not Found" }),
        };
      }
      throw new Error("unexpected mode");
    },
  };
  vm.createContext(context);
  vm.runInContext(`"use strict";\n${bodies}\nglobalThis.request = aiTriageRequest;\nglobalThis.VmError = Error;`, context);

  // 1. Timeout rejecting with strict-mode getter-only DOMException("AbortError")
  context.setTimeout = (fn, ms) => {
    const id = nextTimerId++;
    scheduled.push({ id, fn, ms });
    fn();
    return id;
  };
  const timeoutErr = await context.request("/triage/suggest", { content_ids: ["c1"] }).catch((err) => err);
  assert.equal(scheduled[0].ms, 120000);
  assert.equal(timeoutErr instanceof context.VmError, true);
  assert.equal(timeoutErr.message, "请求超时");
  assert.equal(timeoutErr.triageTimeout, true);
  assert.equal(timeoutErr.status, 504);
  assert.equal(timeoutErr.cause, abortError);
  assert.equal(abortError.message, "The operation was aborted.");
  assert.equal(abortError.triageTimeout, undefined);
  assert.equal(abortError.status, undefined);

  // 2. Timeout rejecting with frozen Error
  mode = "timeout-frozen";
  const frozenCaught = await context.request("/triage/suggest", { content_ids: ["c1"] }).catch((err) => err);
  assert.equal(frozenCaught.message, "请求超时");
  assert.equal(frozenCaught.triageTimeout, true);
  assert.equal(frozenCaught.status, 504);
  assert.equal(frozenCaught.cause, frozenError);
  assert.equal(frozenError.message, "frozen failure");
  assert.equal(frozenError.triageTimeout, undefined);

  // 3. 404 Not Found preserves friendly restart message without mutating original error
  mode = "404-not-found";
  context.setTimeout = (fn, ms) => {
    const id = nextTimerId++;
    scheduled.push({ id, fn, ms });
    return id;
  };
  const err404 = await context.request("/triage/suggest", { content_ids: ["c1"] }).catch((err) => err);
  assert.equal(err404.message, "当前服务版本不支持 AI 分拣，请重启产品服务");
  assert.equal(err404.triageUnavailable, true);
  assert.equal(err404.status, 404);
  assert.equal(err404.detail, "Not Found");
  assert.equal(err404.cause?.status, 404);
  assert.equal(err404.cause?.detail, "Not Found");
});

test("aiTriageSuggest renders readable error and supports retry for AbortError timeout, normal Error, and 404 Not Found", async () => {
  const bodies = [
    source.slice(source.indexOf("  const JOB_STAGE_ORDER ="), source.indexOf("  /* R1/R3/R10：")),
    functionSource("api"),
    functionSource("aiTriageCurrentDraft"),
    functionSource("aiTriageRequest"),
    functionSource("aiTriageSuggest"),
    functionSource("renderAiTriageSetup"),
  ].join("\n");

  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

  const makeNodes = () => new Map([
    ["#ai-triage-scope-toggle", { setAttribute() {}, textContent: "" }],
    ["#ai-triage-scope-body", { hidden: true }],
    [".ai-triage-scope", { classList: { toggle() {} } }],
    ["#ai-triage-scope-count", { textContent: "" }],
    ["#ai-triage-scope-title-filter", { value: "" }],
    ["#ai-triage-scope-groups", { hidden: true, innerHTML: "", replaceChildren() {} }],
    ["#ai-triage-existing-groups", { innerHTML: "" }],
    ["#ai-triage-new-groups", { innerHTML: "" }],
    ["#ai-triage-create", { hidden: true }],
    ["#ai-triage-create-open", { textContent: "" }],
    ["#ai-triage-domain-mode", { hidden: true }],
    ["#ai-triage-candidates", { innerHTML: "" }],
    ["#ai-triage-create-name", { value: "" }],
    ["#ai-triage-goal", { value: "" }],
    ["#ai-triage-suggest", { disabled: false, textContent: "让 AI 建议" }],
    ["#ai-triage-suggest-cancel", { hidden: true }],
    ["#ai-triage-suggest-error", { hidden: true, innerHTML: "" }],
    ["#ai-triage-setup-summary", { textContent: "" }],
  ]);

  const scenarios = [
    {
      name: "AbortError/DOMException timeout",
      triggerTimeout: true,
      fetchFail: async () => {
        throw new DOMException("The operation was aborted.", "AbortError");
      },
      expectedError: "请求超时",
    },
    {
      name: "normal Error (HTTP 502)",
      triggerTimeout: false,
      fetchFail: async () => ({
        ok: false,
        status: 502,
        clone: () => ({ json: async () => ({}) }),
        json: async () => ({ detail: "分拣建议失败：总结服务返回错误（HTTP 502）" }),
      }),
      expectedError: "分拣建议失败：总结服务返回错误（HTTP 502）",
    },
    {
      name: "404 Not Found",
      triggerTimeout: false,
      fetchFail: async () => ({
        ok: false,
        status: 404,
        clone: () => ({ json: async () => ({}) }),
        json: async () => ({ detail: "Not Found" }),
      }),
      expectedError: "当前服务版本不支持 AI 分拣，请重启产品服务",
    },
  ];

  for (const scenario of scenarios) {
    const nodes = makeNodes();
    const draft = {
      existingIds: new Set(),
      newGroups: [],
      creating: false,
      createName: "",
      goal: "",
      candidates: [],
      suggestSeq: 0,
      suggesting: false,
      suggestError: "",
      suggestController: null,
    };
    const triage = {
      stage: "setup",
      activeKind: "tag",
      scopeExpanded: false,
      scopeMode: "all",
      scopeGroupIds: new Set(),
      scopeTitleFilter: "",
      scopeContents: new Set(["c1", "c2"]),
      byKind: { tag: draft, domain: { ...draft, existingIds: new Set(), newGroups: [], candidates: [] } },
    };
    let shouldFail = true;
    const context = {
      API: "/api/v1",
      S: { aiTriage: triage, history: [{ id: "c1" }, { id: "c2" }] },
      AbortController,
      DOMException,
      esc,
      $: (sel) => nodes.get(sel),
      $$: () => [],
      setTimeout: (fn, ms) => {
        if (shouldFail && scenario.triggerTimeout && ms === 120000) fn();
        return 1;
      },
      clearTimeout: () => {},
      aiTriageRequireModel: () => true,
      aiTriageExistingGroups: () => [],
      aiTriageTargetGroups: () => [],
      renderAiTriageScopeList: () => {},
      renderAiTriageCandidates: () => {},
      renderAiTriage: () => context.renderAiTriageSetup(),
      fetch: async () => {
        if (shouldFail) return scenario.fetchFail();
        return {
          ok: true,
          status: 200,
          json: async () => ({
            groups: [{ temp_id: "g1", name: "技术复盘", kind: "tag", criterion: "技术方法总结" }],
          }),
        };
      },
    };
    vm.createContext(context);
    vm.runInContext(`"use strict";\n${bodies}\nglobalThis.suggest = aiTriageSuggest;`, context);

    await context.suggest();
    const errorBox = nodes.get("#ai-triage-suggest-error");
    const submitBtn = nodes.get("#ai-triage-suggest");
    assert.equal(draft.suggesting, false, `${scenario.name}: suggesting must reset`);
    assert.equal(draft.suggestError, scenario.expectedError, `${scenario.name}: error text`);
    assert.doesNotMatch(draft.suggestError, /Cannot set property message/, `${scenario.name}: must not leak TypeError`);
    assert.equal(errorBox.hidden, false, `${scenario.name}: error container must be visible`);
    assert.match(errorBox.innerHTML, new RegExp(scenario.expectedError.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")));
    assert.match(errorBox.innerHTML, /data-act="ai-triage-suggest"[^>]*>重试<\/button>/);
    assert.equal(submitBtn.disabled, false, `${scenario.name}: button must be re-enabled`);
    assert.equal(submitBtn.textContent, "让 AI 建议");

    // Retry via the same action handler
    shouldFail = false;
    await context.suggest();
    assert.equal(draft.suggesting, false, `${scenario.name}: retry must finish`);
    assert.equal(draft.suggestError, "", `${scenario.name}: retry clears error`);
    assert.equal(errorBox.hidden, true, `${scenario.name}: error container hides after retry`);
    assert.equal(errorBox.innerHTML, "");
    assert.equal(draft.candidates.length, 1, `${scenario.name}: retry populates candidate`);
    assert.equal(draft.candidates[0].name, "技术复盘");
  }
});

test("aiTriagePriorMaybe keeps multi-group pairs beyond 5 and alreadyInIds stays out of unmatched/continue", () => {
  const bodies = ["aiTriagePriorMaybe", "aiTriageUnassignedIds", "aiTriageApplyRefine"]
    .map(functionSource)
    .join("\n");
  const review = {
    contentIds: ["c1", "c2", "c3", "c4", "c5", "already-tagged"],
    insufficientIds: new Set(),
    alreadyInIds: new Set(["already-tagged"]),
    unmatchedIds: new Set(),
    assignments: new Map([["g1", new Set()], ["g2", new Set()]]),
    assignmentOverrides: new Set(),
    matchesByGroup: new Map([
      ["g1", new Map([
        ["c1", { group_id: "g1", content_id: "c1", tier: "maybe", evidence: "e1" }],
        ["c2", { group_id: "g1", content_id: "c2", tier: "maybe", evidence: "e2" }],
        ["c3", { group_id: "g1", content_id: "c3", tier: "maybe", evidence: "e3" }],
        ["already-tagged", { group_id: "g1", content_id: "already-tagged", tier: "maybe", evidence: "e" }],
      ])],
      ["g2", new Map([
        ["c1", { group_id: "g2", content_id: "c1", tier: "maybe", evidence: "e4" }],
        ["c2", { group_id: "g2", content_id: "c2", tier: "maybe", evidence: "e5" }],
        ["c3", { group_id: "g2", content_id: "c3", tier: "maybe", evidence: "e6" }],
      ])],
    ]),
    rowByPair: new Map(),
    maybeRowByPair: new Map(),
    nonMatchRows: new Map(),
    receipt: null,
  };
  const appendedNonMatch = [];
  const context = {
    S: { aiTriage: { review } },
    aiTriageAppendNonMatch: (bucket, id) => appendedNonMatch.push([bucket, id]),
    aiTriageAppendMatch: () => {},
    renderAiTriageReviewStats: () => {},
  };
  vm.createContext(context);
  vm.runInContext(
    `${bodies}\nglobalThis.prior = aiTriagePriorMaybe; globalThis.remaining = aiTriageUnassignedIds; globalThis.applyRefine = aiTriageApplyRefine;`,
    context,
  );
  assert.equal(context.prior(["c1", "c2", "c3"]).length, 6);
  assert.equal(context.remaining().includes("already-tagged"), false);
  context.applyRefine([{ group_id: "g1", content_id: "already-tagged", tier: "none", evidence: "" }]);
  assert.equal(review.unmatchedIds.has("already-tagged"), false);
  assert.deepEqual(appendedNonMatch, []);
});

test("maybe bucket excludes items already resolved as high or assigned in another group", () => {
  const bodies = [
    "appendAiTriageNode", "aiTriageAppendMatch", "aiTriagePopulateBucket", "renderAiTriageReviewStats",
  ].map(functionSource).join("\n");
  const makeList = () => ({
    children: [],
    appendChild(row) {
      this.children.push(row);
      row.parentElement = this;
      return row;
    },
  });
  const maybeList = makeList();
  const lists = new Map([["maybe", maybeList], ["group:g1", makeList()], ["group:g2", makeList()]]);
  const counts = new Map([
    ["#ai-triage-count-g1", {}], ["#ai-triage-count-g2", {}],
    ["#ai-triage-count-maybe", {}], ["#ai-triage-count-unmatched", {}],
    ["#ai-triage-count-insufficient", {}], ["#ai-triage-count-failed", {}],
    ["#ai-triage-failed-bucket", {}], ["#ai-triage-progress", {}],
    ["#ai-triage-back", {}], ["#ai-triage-review-summary", {}],
    ["#ai-triage-apply", {}], ["#ai-triage-apply-check", {}],
    ["#ai-triage-apply-error", {}], ["#ai-triage-stop", {}],
    ["#ai-triage-retry-failed", {}], ["#ai-triage-continue", {}],
    ["#ai-triage-done-continue", {}],
  ]);
  const matchHigh = { group_id: "g1", content_id: "c-both", tier: "high", evidence: "主命中" };
  const matchMaybeBoth = { group_id: "g2", content_id: "c-both", tier: "maybe", evidence: "边缘沾边" };
  const matchMaybeOnly = { group_id: "g2", content_id: "c-only", tier: "maybe", evidence: "待确认" };
  const review = {
    activeBucket: "group:g1",
    contentIds: ["c-both", "c-only"],
    targetGroups: [{ id: "g1", name: "组一" }, { id: "g2", name: "组二" }],
    matchesByGroup: new Map([
      ["g1", new Map([["c-both", matchHigh]])],
      ["g2", new Map([["c-both", matchMaybeBoth], ["c-only", matchMaybeOnly]])],
    ]),
    assignments: new Map([["g1", new Set(["c-both"])], ["g2", new Set()]]),
    rowByPair: new Map(),
    maybeRowByPair: new Map(),
    nonMatchRows: new Map(),
    unmatchedIds: new Set(),
    insufficientIds: new Set(),
    failedIds: new Map(),
    processedIds: new Set(["c-both", "c-only"]),
    analyzing: false,
    applying: false,
    applyPending: false,
    inputLocked: false,
  };
  const context = {
    S: { aiTriage: { review } },
    aiTriageDomSuffix: (value) => String(value),
    aiTriageList: (bucket) => lists.get(bucket),
    aiTriageMatchCount: () => 1,
    aiTriageUnassignedIds: () => ["c-only"],
    aiTriageReviewRow: (contentId, options) => ({
      contentId, quickAssign: Boolean(options.quickAssign), parentElement: null,
      remove() {
        if (this.parentElement) {
          this.parentElement.children = this.parentElement.children.filter((item) => item !== this);
        }
        this.parentElement = null;
      },
      querySelector: () => null,
    }),
    $: (selector) => counts.get(selector) || {},
    $$: () => [],
  };
  vm.createContext(context);
  vm.runInContext(
    `${bodies}\nglobalThis.addMatch = aiTriageAppendMatch; globalThis.populate = aiTriagePopulateBucket; globalThis.stats = renderAiTriageReviewStats;`,
    context,
  );

  context.addMatch(matchMaybeBoth);
  context.addMatch(matchMaybeOnly);
  context.addMatch(matchHigh);
  context.populate("maybe");
  context.stats();

  assert.equal(counts.get("#ai-triage-count-maybe").textContent, "1");
  assert.deepEqual(maybeList.children.map((row) => row.contentId), ["c-only"]);
  assert.equal(review.maybeRowByPair.has("g2\u0000c-both"), false);
});

test("aiTriageSuggest includes concrete selected domain or tag names in scope_label", async () => {
  const body = functionSource("aiTriageSuggest");
  let capturedBody = null;
  const draft = {
    suggesting: false, suggestSeq: 0, suggestController: null, suggestError: "",
    goal: "", candidates: [], existingIds: new Set(),
  };
  const triage = {
    activeKind: "domain",
    scopeMode: "domain",
    scopeGroupIds: new Set(["T01", "T02"]),
    scopeContents: new Set(["c1"]),
  };
  const context = {
    AbortController,
    S: { aiTriage: triage },
    aiTriageCurrentDraft: () => draft,
    aiTriageRequireModel: () => true,
    aiTriageTargetGroups: () => [],
    aiTriageExistingGroups: () => [
      { id: "T01", name: "研究资料" },
      { id: "T02", name: "产品设计" },
      { id: "T03", name: "未选中组" },
    ],
    aiTriageRequest: async (_path, payload) => {
      capturedBody = payload;
      return { groups: [] };
    },
    renderAiTriage: () => {},
    toast: () => {},
  };
  vm.createContext(context);
  vm.runInContext(`${body}\nglobalThis.runSuggest = aiTriageSuggest;`, context);

  await context.runSuggest();
  assert.equal(capturedBody.scope_label, "领域：研究资料、产品设计");
});

test("aiTriageSelectAllExistingGroups selects all existing groups for active kind and syncs matching candidates", () => {
  assert.match(html, /data-act="ai-triage-targets-all"/);
  assert.match(source, /case "ai-triage-targets-all":\s*return aiTriageSelectAllExistingGroups\(\);/);

  const bodies = [
    "aiTriageCurrentDraft", "aiTriageExistingGroups", "aiTriageSelectAllExistingGroups",
  ].map(functionSource).join("\n");

  const tagDraft = {
    existingIds: new Set(["tag-1"]),
    newGroups: [{ client_id: "new-1", name: "新增标签" }],
    candidates: [
      { id: "cand-existing", existing_group_id: "tag-2", selected: false },
      { id: "cand-new", existing_group_id: null, selected: false },
    ],
  };
  const domainDraft = {
    existingIds: new Set(),
    newGroups: [],
    candidates: [
      { id: "cand-domain", existing_group_id: "T01", selected: false },
    ],
  };
  let renderCount = 0;
  const context = {
    S: {
      tags: [{ id: "tag-1", name: "标签1" }, { id: "tag-2", name: "标签2" }],
      topics: [{ id: "T01", name: "影视综艺" }, { id: "T02", name: "游戏" }],
      aiTriage: { activeKind: "domain", byKind: { tag: tagDraft, domain: domainDraft } },
    },
    renderAiTriage: () => { renderCount += 1; },
  };
  vm.createContext(context);
  vm.runInContext(`${bodies}\nglobalThis.selectAll = aiTriageSelectAllExistingGroups;`, context);

  context.selectAll();
  assert.deepEqual(Array.from(domainDraft.existingIds), ["T01", "T02"]);
  assert.equal(domainDraft.candidates[0].selected, true);
  assert.deepEqual(Array.from(tagDraft.existingIds), ["tag-1"]);
  assert.equal(renderCount, 1);

  context.S.aiTriage.activeKind = "tag";
  context.selectAll();
  assert.deepEqual(Array.from(tagDraft.existingIds), ["tag-1", "tag-2"]);
  assert.equal(tagDraft.candidates[0].selected, true);
  assert.equal(tagDraft.candidates[1].selected, false);
  assert.equal(tagDraft.newGroups.length, 1);
  assert.equal(renderCount, 2);
});

test("triage preview and refine strip forbidden kind field from groups and review list prevents horizontal overflow", async () => {
  const bodies = [
    "aiTriageCurrentDraft", "aiTriageExistingGroups", "aiTriageTargetGroups",
    "aiTriagePreviewGroups", "aiTriageStartPool", "runAiTriageBatchPool",
    "aiTriageRunPreviewBatches", "aiTriageRunRefine",
  ].map(functionSource).join("\n");
  const sent = [];
  const review = {
    targetGroups: [],
    matchesByGroup: new Map(),
    assignments: new Map(),
    needsRefineIds: new Set(["c1"]),
    failedBatches: [],
    failedIds: new Map(),
    processedIds: new Set(),
    analyzing: false,
    refining: false,
    retrying: false,
    refineDone: 0,
    refineTotal: 0,
    retryIds: new Set(),
    retryDone: new Set(),
    activeRun: null,
  };
  const triage = {
    activeKind: "domain",
    byKind: {
      domain: { existingIds: new Set(["T01"]), newGroups: [], candidates: [] },
      tag: { existingIds: new Set(), newGroups: [], candidates: [] },
    },
    review,
  };
  const context = {
    AbortController,
    aiTriageRunSeq: 0,
    S: {
      topics: [{ id: "T01", name: "人工智能" }],
      tags: [],
      aiTriage: triage,
    },
    aiTriageRequest: async (path, payload) => {
      sent.push({ path, payload });
      return path === "/triage/preview" ? { matches: [] } : { updates: [] };
    },
    aiTriageMergePreview: () => {},
    aiTriageApplyRefine: () => {},
    aiTriagePriorMaybe: () => [{ group_id: "existing-T01", content_id: "c1", evidence: "匹配" }],
    aiTriageRecordFailedBatch: () => {},
    aiTriageIsAuthFailure: () => false,
    renderAiTriageReviewStats: () => {},
  };
  vm.createContext(context);
  vm.runInContext(
    `${bodies}\nglobalThis.getTargetGroups = aiTriageTargetGroups;\nglobalThis.runPreview = aiTriageRunPreviewBatches;\nglobalThis.runRefine = aiTriageRunRefine;`,
    context,
  );
  review.targetGroups = context.getTargetGroups();
  assert.equal(review.targetGroups[0].kind, "domain");

  await context.runPreview([["c1"]]);
  await context.runRefine(false, [["c1"]]);

  assert.equal(sent.length, 2);
  assert.equal(sent[0].path, "/triage/preview");
  assert.equal(sent[1].path, "/triage/refine-maybe");
  for (const call of sent) {
    assert.deepEqual(JSON.parse(JSON.stringify(call.payload.groups)), [
      { id: "existing-T01", existing_id: "T01", name: "人工智能", criterion: "" },
    ]);
    assert.equal("kind" in call.payload.groups[0], false);
  }
  assert.match(css, /\.ai-triage-review__list\s*\{[^}]*grid-template-columns:\s*minmax\(0,\s*1fr\)/);
  assert.match(css, /\.ai-triage-review__row\s*\{[^}]*min-width:\s*0/);
});

test("triage scope_label, candidate edits, and extra-instruction inputs stay within backend schema limits", async () => {
  const bodies = [
    "aiTriageCurrentDraft", "aiTriageExistingGroups", "aiTriageTargetGroups",
    "aiTriagePreviewGroups", "renderAiTriageCandidates", "aiTriageSuggest", "summaryConfig",
  ].map(functionSource).join("\n");
  const longTags = Array.from({ length: 25 }, (_, i) => ({
    id: `tag-${i}`,
    name: `很长的标签名称编号${String(i).padStart(2, "0")}测试超长拼接`,
  }));
  const sent = [];
  const candidateBox = { innerHTML: "" };
  const draft = {
    existingIds: new Set(),
    newGroups: [
      { id: "cand-1", client_id: "cand-1", name: "   ", _savedName: "原组名", criterion: "x".repeat(150), selected: true },
      { id: "cand-2", client_id: "cand-2", name: "y".repeat(150), criterion: "z".repeat(150), selected: true },
      { id: "cand-3", client_id: "cand-3", name: "   ", criterion: "无名应跳过", selected: true },
    ],
    candidates: [
      { id: "cand-1", name: "原组名", criterion: "条件", existing_group_id: null, rep_ids: [], selected: true },
    ],
    editingCandidateId: "cand-1",
    goal: "g".repeat(520),
    suggesting: false,
    suggestError: "",
    suggestController: null,
    suggestSeq: 0,
  };
  const triage = {
    activeKind: "tag",
    scopeMode: "tag",
    scopeGroupIds: new Set(longTags.map((t) => t.id)),
    scopeContents: new Set(["c1"]),
    contentById: new Map(),
    byKind: { tag: draft, domain: { ...draft, existingIds: new Set(), newGroups: [], candidates: [] } },
  };
  const elements = new Map([
    ["#ai-triage-candidates", candidateBox],
    ["#import-settings-style", { value: "general" }],
    ["#import-settings-strength", { value: "standard" }],
    ["#import-settings-extra-instruction", { value: "e".repeat(2050) }],
    ["#import-settings-vision-row", { hidden: false }],
    ["#import-settings-vision-enabled", { checked: false }],
  ]);
  const context = {
    AbortController,
    S: { aiTriage: triage, tags: longTags, topics: [], history: [] },
    esc: (v) => String(v ?? ""),
    $: (sel) => elements.get(sel),
    aiTriageRequireModel: () => true,
    renderAiTriage: () => {},
    aiTriageRequest: async (path, body) => {
      sent.push({ path, body });
      return { groups: [] };
    },
  };
  vm.createContext(context);
  vm.runInContext(
    `${bodies}\nglobalThis.renderCands = renderAiTriageCandidates;\nglobalThis.suggest = aiTriageSuggest;\nglobalThis.getTargets = aiTriageTargetGroups;\nglobalThis.toPreview = aiTriagePreviewGroups;\nglobalThis.getSummaryConfig = summaryConfig;`,
    context,
  );

  context.renderCands();
  assert.match(candidateBox.innerHTML, /maxlength="120"[^>]*data-ai-triage-candidate-field="name"/);
  assert.match(candidateBox.innerHTML, /maxlength="120"[^>]*data-ai-triage-candidate-field="criterion"/);

  const targets = context.getTargets();
  assert.equal(targets.length, 2);
  assert.equal(targets[0].name, "原组名");
  assert.equal(targets[0].criterion.length, 120);
  assert.equal(targets[1].name.length, 120);
  assert.equal(targets[1].criterion.length, 120);
  const preview = context.toPreview([{ id: "g1", name: "  ", criterion: "a" }, targets[1]]);
  assert.equal(preview.length, 1);
  assert.equal(preview[0].name.length, 120);

  await context.suggest();
  assert.equal(sent.length, 1);
  assert.equal(sent[0].path, "/triage/suggest");
  assert.ok(sent[0].body.scope_label.length <= 200, `scope_label too long: ${sent[0].body.scope_label.length}`);
  assert.ok(sent[0].body.scope_label.endsWith("…"));
  assert.equal(sent[0].body.goal.length, 500);
  assert.equal(sent[0].body.selected_groups.length, 2);

  assert.equal(context.getSummaryConfig().extra_instruction.length, 2000);
  assert.match(html, /id="import-settings-extra-instruction"[^>]*maxlength="2000"/);
  assert.match(html, /id="restyle-extra-instruction"[^>]*maxlength="2000"/);
});
