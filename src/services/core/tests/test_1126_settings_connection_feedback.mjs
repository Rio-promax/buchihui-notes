import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import vm from "node:vm";

const source = await readFile(new URL("../app/ui/app.js", import.meta.url), "utf8");
const markup = await readFile(new URL("../app/ui/index.html", import.meta.url), "utf8");

function runSettingsSave({ section, fields, saved, responseSettings, selectedAsrEngine = null }) {
  const start = source.indexOf('case "settings-save":');
  const end = source.indexOf('case "summary-models":', start);
  assert.ok(start >= 0 && end > start, "settings-save must remain a callable UI action");
  const requests = [];
  const notices = [];
  const pane = {};
  const context = {
    S: {
      settingsSection: section === "asr" ? "model" : section,
      modelTab: section === "asr" ? "speech" : "llm",
      modelDrafts: { speech: {}, llm: {}, rerank: {}, embedding: {} },
      settings: saved,
    },
    $: (selector) => {
      if (selector === "#set-pane") return pane;
      const setting = selector.match(/^\[data-setting-key='([^']+)'\]$/)?.[1];
      if (setting) return fields[setting] || null;
      if (selector === "input[name='asr-engine']:checked") {
        return selectedAsrEngine ? { value: selectedAsrEngine } : null;
      }
      if (selector === "#asr-local-model") return fields.asr_local_model || null;
      return null;
    },
    api: async (path, options) => {
      requests.push({ path, body: options.body });
      return { ...saved, ...responseSettings };
    },
    toast: (message) => notices.push(message),
    renderSettingsPane() {},
    syncSetupGuide() {},
    isSummaryModelReady: () => false,
    summaryValidationIdentity: () => "identity",
    modelProvider: () => "",
    providerForUrl: () => "",
    canonicalModelProvider: (_category, provider) => provider || "",
    requireModelApiKey: () => true,
    modelExtensionProvider: () => "",
    resetModelDrafts() {},
    requestConfirmation: (_message, _label, action) => action(),
    withSettingsBusy: (_action, action) => action(),
  };
  vm.createContext(context);
  vm.runInContext(
    `async function runSettingsSave() { switch ("settings-save") { ${source.slice(start, end)} } }`,
    context,
  );
  return context.runSettingsSave().then(() => ({ requests, notices }));
}

function runAskEntryWithoutKey() {
  const guardStart = source.indexOf("  function requireAskCloudKey() {");
  const sendStart = source.indexOf("  async function askSend()", guardStart);
  const stopStart = source.indexOf("  async function stopAskQuery(", sendStart);
  const continueStart = source.indexOf("  async function continueAskQuery(", stopStart);
  const settingsStart = source.indexOf("  /* ------------------------- 图五", continueStart);
  assert.ok(guardStart >= 0 && sendStart > guardStart && stopStart > sendStart
    && continueStart > stopStart && settingsStart > continueStart);
  const questionInput = { value: "保留的草稿问题" };
  const query = { id: "q1", session_id: "s1", status: "failed" };
  const changes = [];
  const posts = [];
  const notices = [];
  const context = {
    S: {
      settings: { ai_ask_cloud_configured: false },
      sessionId: "s1",
      askPending: null,
      askSubmitting: false,
      askQueries: new Map([["q1", query]]),
    },
    $: () => questionInput,
    toast: (message) => notices.push(message),
    askMessagesForCurrentSession: () => { throw new Error("must stop before reading session state"); },
    post: async (...args) => posts.push(args),
    updateAskQuery: (change) => changes.push(change),
  };
  vm.createContext(context);
  vm.runInContext(
    `${source.slice(guardStart, stopStart)}\n${source.slice(continueStart, settingsStart)}\n`
      + "globalThis.askSend = askSend; globalThis.continueAskQuery = continueAskQuery;",
    context,
  );
  return { context, questionInput, query, changes, posts, notices };
}

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((done, fail) => { resolve = done; reject = fail; });
  return { promise, resolve, reject };
}

test("connection checks run concurrently and update each platform as it completes", async () => {
  const start = source.indexOf("  async function checkAllConnections() {");
  const end = source.indexOf("\n  function collectXhsProgress", start);
  assert.ok(start >= 0 && end > start, "connection check must remain an explicit UI entrypoint");
  const pending = [];
  const renders = [];
  let renderedFastConnection;
  const fastConnectionRendered = new Promise((resolve) => { renderedFastConnection = resolve; });
  const context = {
    S: {
      route: "settings",
      connections: [
        { platform: "bilibili", display_name: "B站", status: "NOT_CONNECTED" },
        { platform: "zhihu", display_name: "知乎", status: "NOT_CONNECTED" },
      ],
      platformConnectionBusy: new Set(),
    },
    PLATFORM_LABELS: { bilibili: "B站", zhihu: "知乎" },
    post(path) {
      const request = deferred();
      pending.push({ path, request });
      return request.promise;
    },
    checkXhsConnection() { throw new Error("not used"); },
    refresh: async () => true,
    renderSettingsPane() {
      const statuses = context.S.connections.map((item) => item.status);
      renders.push(statuses);
      if (context.S.connections.find((item) => item.platform === "zhihu")?.status === "CONNECTED") {
        renderedFastConnection();
      }
    },
    toast() {},
  };
  vm.createContext(context);
  vm.runInContext(`${source.slice(start, end)}\nglobalThis.checkAllConnections = checkAllConnections;`, context);

  const checking = context.checkAllConnections();
  assert.equal(pending.length, 2);
  assert.equal(context.S.connectionChecks.size, 2);
  pending[1].request.resolve({ platform: "zhihu", display_name: "知乎", status: "CONNECTED" });
  await fastConnectionRendered;
  assert.equal(context.S.connections.find((item) => item.platform === "zhihu").status, "CONNECTED");
  assert.ok(renders.length > 0);
  assert.equal(context.S.connectionChecks.has("zhihu"), false);
  assert.equal(context.S.connectionChecks.has("bilibili"), true);
  assert.equal(context.S.connections.find((item) => item.platform === "bilibili").status, "NOT_CONNECTED");

  pending[0].request.reject(new Error("offline"));
  await checking;
  assert.equal(context.S.connectionChecks.size, 0);
  assert.equal(context.S.connections.find((item) => item.platform === "bilibili").status, "NOT_CONNECTED");
  assert.match(source, /S\.connectionChecks\.has\(conn\.platform\)/);
  assert.match(source, /checking \? "检查中…"/);
});

test("summary validation cache binds the complete target and expires conservatively", () => {
  const start = source.indexOf("  const MODEL_PROVIDER_ALIASES");
  const end = source.indexOf("\n  function platformPane()", start);
  assert.ok(start >= 0 && end > start, "summary validation helpers must remain a direct settings boundary");
  const context = {
    S: {
      settings: {
        summary_provider: "qwen",
        summary_api_url: "https://example.test/v1",
        summary_api_mode: "chat_completions",
        summary_model: "qwen-plus",
        summary_api_key_configured: true,
      },
      summaryValidation: null,
    },
    Date,
  };
  vm.createContext(context);
  vm.runInContext(
    `${source.slice(start, end)}\nglobalThis.summaryValidationIdentity = summaryValidationIdentity;\nglobalThis.cachedSummaryValidationToken = cachedSummaryValidationToken;`,
    context,
  );

  const identity = context.summaryValidationIdentity("", "", "");
  const enteredMarkerValue = context.summaryValidationIdentity("", "", "saved-key");
  assert.notEqual(enteredMarkerValue, identity);
  context.S.summaryValidation = {
    identity, token: "one-time-token", expiresAt: Date.now() + 1000,
  };
  assert.equal(context.cachedSummaryValidationToken(identity), "one-time-token");
  for (const changed of [
    { settings: { summary_provider: "grok" } },
    { settings: { summary_api_url: "https://other.test/v1" } },
    { settings: { summary_api_mode: "responses" } },
    { settings: { summary_model: "qwen-max" } },
    { apiKey: "different-key" },
  ]) {
    if (changed.settings) context.S.settings = { ...context.S.settings, ...changed.settings };
    const current = context.summaryValidationIdentity("", "", changed.apiKey || "");
    assert.notEqual(current, identity);
    context.S.settings = {
      summary_provider: "qwen",
      summary_api_url: "https://example.test/v1",
      summary_api_mode: "chat_completions",
      summary_model: "qwen-plus",
      summary_api_key_configured: true,
    };
  }
  context.S.summaryValidation.expiresAt = Date.now() - 1;
  assert.equal(context.cachedSummaryValidationToken(identity), null);
});

test("summary save reuses cached validation, falls back to a fresh test, and stays busy after confirmation", () => {
  const start = source.indexOf('case "settings-save":');
  const end = source.indexOf('case "summary-models":', start);
  const save = source.slice(start, end);
  assert.match(save, /cachedSummaryValidationToken\(summaryIdentity\)/);
  assert.match(save, /post\("\/settings\/summary\/test"/);
  assert.match(save, /withSettingsBusy\("settings-save", save\)/);
  const summaryTestStart = source.indexOf('case "summary-test":');
  const summaryTestEnd = source.indexOf('case "asr-models":', summaryTestStart);
  assert.match(source.slice(summaryTestStart, summaryTestEnd), /S\.summaryValidation\s*=/);
  assert.match(source, /S\.summaryValidation = null;\s*S\.summaryModels = \[\];/);
});

test("model and storage saves submit no ASR fields", async () => {
  const saved = {
    asr_engine: "local", asr_local_model: "small",
    summary_prompt: "旧提示词", archive_root: "old-root",
  };
  for (const [section, fields, expectedBody] of [
    ["model", {
      summary_prompt: { value: "新提示词" },
    }, { summary_prompt: "新提示词" }],
    ["storage", { archive_root: { value: "new-root" } }, { archive_root: "new-root" }],
  ]) {
    const { requests } = await runSettingsSave({
      section, fields, saved, responseSettings: saved,
    });
    assert.equal(requests.length, 1);
    assert.deepEqual(JSON.parse(JSON.stringify(requests[0].body)), expectedBody);
    assert.equal(Object.keys(requests[0].body).some((key) => key.startsWith("asr_")), false);
  }
});

test("model navigation has four tabs and retrieval credentials are outside the LLM pane", () => {
  const html = source.slice(source.indexOf("  function modelPane() {"), source.indexOf("  function storagePane()"));
  assert.match(markup, /<button class="set-nav__item" type="button" data-section="model">模型<\/button>/);
  for (const label of ["语音模型", "大语言模型", "重排模型", "嵌入模型"]) assert.ok(source.includes(`label: "${label}"`));
  const llmStart = source.indexOf("  function llmPane() {");
  const llmEnd = source.indexOf("  function retrievalPane(", llmStart);
  assert.ok(llmStart >= 0 && llmEnd > llmStart);
  assert.doesNotMatch(source.slice(llmStart, llmEnd), /ai_ask_siliconflow_api_key/);
  assert.match(source.slice(llmEnd, source.indexOf("  function modelPane()", llmEnd)), /data-setting-key="api_key"/);
  assert.match(html, /data-model-tab="\$\{item.id\}"/);
});

test("send without a retrieval key preserves the composer draft", async () => {
  const { context, questionInput, notices, posts } = runAskEntryWithoutKey();
  await context.askSend();
  assert.equal(questionInput.value, "保留的草稿问题");
  assert.equal(context.S.sessionId, "s1");
  assert.equal(context.S.askPending, null);
  assert.equal(posts.length, 0);
  assert.match(notices[0], /无法使用 AI 问答/);
  assert.match(notices[0], /设置 → 模型/);
});

test("continue without a retrieval key leaves the failed query untouched", async () => {
  const { context, query, changes, posts, notices } = runAskEntryWithoutKey();
  await context.continueAskQuery("q1");
  assert.equal(query.status, "failed");
  assert.equal(query.continuing, undefined);
  assert.deepEqual(changes, []);
  assert.equal(posts.length, 0);
  assert.match(notices[0], /无法使用 AI 问答/);
});

test("incomplete cloud ASR save reports whether local ASR is ready", async () => {
  const saved = {
    asr_engine: "cloud", asr_cloud_api_url: "old-url", asr_cloud_model: "old-model",
  };
  const fields = {
    asr_api_url: { value: "new-url" },
    asr_model: { value: "new-model" },
  };
  for (const [localReady, expectedNotice] of [
    [true, "云端 ASR 未配置，已按本地识别"],
    [false, "云端 ASR 未配置完整，本地 ASR 未就绪"],
  ]) {
    const { requests, notices } = await runSettingsSave({
      section: "asr",
      fields,
      saved,
      responseSettings: {
        asr_engine: "cloud", asr_cloud_configured: false,
        asr_local_configured: localReady,
      },
      selectedAsrEngine: "cloud",
    });
    assert.equal(requests.length, 1);
    assert.equal(requests[0].body.asr_api_url, "new-url");
    assert.equal(requests[0].body.asr_model, "new-model");
    assert.equal(notices.at(-1), expectedNotice);
  }
});

test("regenerating an expired Bilibili QR continues the original favorite action once", async () => {
  const qrStart = source.indexOf("  let bilibiliQrAttempt = null;");
  const qrEnd = source.indexOf("  async function saveXhsSession", qrStart);
  const regenerate = source.match(/case "bili-qr-regen":\s*([^]*?)case "conn-check-all":/)[1];
  const elements = new Map(["dialog", "status", "box", "regen"].map((name) =>
    ["#bili-qr-" + name, { hidden: true, replaceChildren() {}, append() {} }]));
  let generated = 0;
  let continued = 0;
  let refreshed = false;
  const context = {
    S: { route: "intake" },
    $: (selector) => elements.get(selector),
    post: async (endpoint, body) => endpoint.endsWith("/poll")
      ? { status: body.qrcode_key === "1" ? "EXPIRED" : "CONNECTED" }
      : { qrcode_key: String(++generated), qrcode_svg: "<svg/>" },
    del: async () => {},
    document: { createElement: () => ({}) },
    setTimeout: (callback) => callback(),
    toast() {},
    refresh: async () => { refreshed = true; },
    continueFavorites: () => { assert.ok(refreshed); continued++; },
  };
  vm.createContext(context);
  vm.runInContext(source.slice(qrStart, qrEnd) + `\nasync function regenerate() { ${regenerate} }`, context);
  await vm.runInContext("openBilibiliQrDialog(continueFavorites)", context);
  assert.equal(elements.get("#bili-qr-regen").hidden, false);
  assert.equal(continued, 0);
  await vm.runInContext("regenerate()", context);
  assert.equal(generated, 2);
  assert.equal(continued, 1);
  assert.equal(elements.get("#bili-qr-dialog").hidden, true);
});

test("local file upload sends the selected strength under the API parameter name", async () => {
  const start = source.indexOf("  async function submitLocalFiles() {");
  const end = source.indexOf("\n  const accountImportTitles", start);
  assert.ok(start >= 0 && end > start, "submitLocalFiles must remain the upload entrypoint");
  for (const strength of ["quick", "standard", "deep"]) {
    const file = { name: "test.txt" };
    const fields = {
      "#intake-file": { files: [file], value: "test.txt" },
      "#intake-style": { value: "general" },
      "#intake-strength": { value: strength },
      "#intake-extra-instruction": { value: "Use English" },
      "#intake-local-count": { textContent: "" },
    };
    const requests = [];
    const context = {
      S: { localUploading: false }, API: "/api/v1", URLSearchParams, encodeURIComponent,
      $: (selector) => fields[selector],
      fetch: async (url, options) => {
        requests.push({ url, options });
        return { ok: true };
      },
      renderIntakeControls() {}, renderLocalFileList() {}, trackUsage() {},
      localFilesSnapshot: JSON.stringify, isVideoFile: () => false,
      requestImportSettings: async () => ({ summary_style: "general", strength, extra_instruction: "Use English" }),
      refresh: async () => {}, toast() {},
    };
    vm.createContext(context);
    vm.runInContext(`${source.slice(start, end)}\nglobalThis.submitLocalFiles = submitLocalFiles;`, context);
    await context.submitLocalFiles();
    assert.equal(requests.length, 1);
    const url = new URL(requests[0].url, "https://example.test");
    assert.equal(url.pathname, "/api/v1/imports/local-file");
    assert.equal(url.searchParams.get("strength"), strength);
    assert.equal(url.searchParams.get("summary_style"), "general");
    assert.equal(url.searchParams.get("extra_instruction"), "Use English");
    assert.equal(requests[0].options.body, file);
    assert.equal(requests[0].options.method, "POST");
    assert.equal(context.S.localUploading, false);
  }
});
