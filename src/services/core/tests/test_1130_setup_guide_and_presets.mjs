import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import vm from "node:vm";

const html = await readFile(new URL("../app/ui/index.html", import.meta.url), "utf8");
const source = await readFile(new URL("../app/ui/app.js", import.meta.url), "utf8");

function makeClassList(initial = []) {
  const set = new Set(initial);
  return {
    toggle(name, force) {
      if (force === undefined) {
        if (set.has(name)) set.delete(name);
        else set.add(name);
        return set.has(name);
      }
      if (force) set.add(name);
      else set.delete(name);
      return Boolean(force);
    },
    contains(name) {
      return set.has(name);
    },
  };
}

function loadGuideHelpers() {
  const start = source.indexOf("  const PLATFORM_LABELS =");
  const end = source.indexOf("\n  function setField(", start);
  assert.ok(start >= 0 && end > start, "setup guide and preset helpers must exist");

  const railSettings = { classList: makeClassList() };
  const navModel = { classList: makeClassList() };
  const guideEl = { hidden: true, innerHTML: "" };
  const presetButtons = [
    { dataset: { url: "https://api.deepseek.com/v1" }, classList: makeClassList() },
    { dataset: { url: "https://api.siliconflow.cn/v1" }, classList: makeClassList() },
  ];

  const context = {
    S: {
      settings: {},
      connections: [],
      setupGuideDismissed: false,
      setupGuideOrigin: false,
    },
    esc: (value) => String(value ?? ""),
    $: (selector) => {
      if (selector === ".rail__item[data-route='settings']") return railSettings;
      if (selector === ".set-nav__item[data-section='model']") return navModel;
      if (selector === "#setup-guide") return guideEl;
      if (selector === "[data-preset-group='summary_api_url']") return { presetGroup: true };
      return null;
    },
    $$: (selector, root) => {
      if (selector === "[data-act='settings-preset']" && root?.presetGroup) return presetButtons;
      return [];
    },
  };
  vm.createContext(context);
  vm.runInContext(
    `${source.slice(start, end)}
    globalThis.SUMMARY_PROVIDER_PRESETS = SUMMARY_PROVIDER_PRESETS;
    globalThis.ASR_PROVIDER_PRESETS = ASR_PROVIDER_PRESETS;
    globalThis.normalizePresetUrl = normalizePresetUrl;
    globalThis.providerPresetsHtml = providerPresetsHtml;
    globalThis.syncPresetHighlight = syncPresetHighlight;
    globalThis.isSummaryModelReady = isSummaryModelReady;
    globalThis.isAsrReady = isAsrReady;
    globalThis.syncSetupGuide = syncSetupGuide;`,
    context,
  );
  return { context, railSettings, navModel, guideEl, presetButtons };
}

test("setup guide shows on first run, hides on dismiss while keeping attention dot, and clears when configured", () => {
  const { context, railSettings, navModel, guideEl } = loadGuideHelpers();

  context.syncSetupGuide();
  assert.equal(guideEl.hidden, false);
  assert.match(guideEl.innerHTML, /初始化配置/);
  assert.match(guideEl.innerHTML, /大语言模型/);
  assert.match(guideEl.innerHTML, /必需 · 未配置/);
  assert.match(guideEl.innerHTML, /data-act="setup-guide-dismiss"/);
  assert.match(guideEl.innerHTML, /data-act="setup-guide-go" data-section="model"/);
  assert.equal(railSettings.classList.contains("has-attention"), true);
  assert.equal(navModel.classList.contains("has-attention"), true);

  context.S.setupGuideDismissed = true;
  context.syncSetupGuide();
  assert.equal(guideEl.hidden, true);
  assert.equal(railSettings.classList.contains("has-attention"), true);
  assert.equal(navModel.classList.contains("has-attention"), true);

  context.S.setupGuideDismissed = false;
  context.S.settings = { summary_model: "deepseek-chat", summary_api_key_configured: true };
  context.syncSetupGuide();
  assert.equal(guideEl.hidden, true);
  assert.equal(railSettings.classList.contains("has-attention"), false);
  assert.equal(navModel.classList.contains("has-attention"), false);
});

test("preset URL normalization matches both base URLs and full endpoints", () => {
  const { context, presetButtons } = loadGuideHelpers();

  assert.equal(
    context.normalizePresetUrl("https://api.deepseek.com/v1/chat/completions"),
    context.normalizePresetUrl("https://api.deepseek.com/v1"),
  );
  assert.equal(
    context.normalizePresetUrl("https://api.siliconflow.cn/v1/audio/transcriptions/"),
    context.normalizePresetUrl("https://api.siliconflow.cn/v1/audio/transcriptions"),
  );

  const rendered = context.providerPresetsHtml(
    "summary_api_url",
    context.SUMMARY_PROVIDER_PRESETS,
    "https://api.siliconflow.cn/v1/chat/completions",
  );
  assert.match(rendered, /class="set-preset is-current"[^>]*data-url="https:\/\/api\.siliconflow\.cn\/v1"/);

  context.syncPresetHighlight({}, "summary_api_url", "https://api.deepseek.com/v1/responses");
  assert.equal(presetButtons[0].classList.contains("is-current"), true);
  assert.equal(presetButtons[1].classList.contains("is-current"), false);
});

test("settings-preset action updates input, highlights preset, resets model cache, and focuses empty key", async () => {
  const start = source.indexOf('      case "setup-guide-dismiss":');
  const end = source.indexOf('      case "settings-back":', start);
  assert.ok(start >= 0 && end > start, "settings-preset handler must exist");

  let keyFocused = false;
  const urlInput = { value: "" };
  const keyInput = { value: "", focus() { keyFocused = true; } };
  const highlighted = [];
  const context = {
    S: {
      settings: { summary_api_key_configured: false },
      summaryModels: ["old-model"],
      modelDrafts: { llm: {}, speech: {}, rerank: {}, embedding: {} },
      modelTab: "speech", retrievalSettings: { rerank: {}, embedding: {} },
      summaryValidation: { token: "stale" },
      asrModels: ["old-asr"],
      setupGuideDismissed: false,
      setupGuideOrigin: false,
      settingsSection: "platform",
    },
    $: (selector) => {
      if (selector === "#set-pane") return { pane: true };
      if (selector === "[data-setting-key='summary_api_url']") return urlInput;
      if (selector === "[data-setting-key='summary_api_key']") return keyInput;
      return null;
    },
    syncPresetHighlight: (_pane, targetKey, value) => highlighted.push({ targetKey, value }),
    modelProvider: () => "", retrievalConfig: () => ({}), captureModelTabDraft() {},
    syncSetupGuide: () => {},
    go: () => {},
  };
  vm.createContext(context);
  vm.runInContext(
    `async function run(act, target) { switch (act) {\n${source.slice(start, end)}\n} }\nglobalThis.run = run;`,
    context,
  );

  await context.run("settings-preset", {
    dataset: { target: "summary_api_url", url: "https://api.deepseek.com/v1" },
  });
  assert.equal(urlInput.value, "https://api.deepseek.com/v1");
  assert.deepEqual(highlighted, [{ targetKey: "summary_api_url", value: "https://api.deepseek.com/v1" }]);
  assert.deepEqual([...context.S.summaryModels], []);
  assert.equal(context.S.summaryValidation, null);
  assert.equal(keyFocused, true);
});

test("setup guide wiring keeps intake and account import free of pre-submit API gates", () => {
  assert.match(html, /<section class="setup-guide" id="setup-guide" aria-label="初始化配置" hidden><\/section>/);
  const intakeSubmitStart = source.indexOf("  async function intakeSubmit() {");
  const intakeSubmitEnd = source.indexOf("\n  const accountImportTitles =", intakeSubmitStart);
  assert.ok(intakeSubmitStart >= 0 && intakeSubmitEnd > intakeSubmitStart);
  const intakeSubmitBody = source.slice(intakeSubmitStart, intakeSubmitEnd);
  assert.doesNotMatch(intakeSubmitBody, /isSummaryModelReady|summary_api_key_configured/);

  const accountSubmitStart = source.indexOf("  async function submitAccountImport() {");
  const accountSubmitEnd = source.indexOf("\n  async function reconcileBilibiliUnknown", accountSubmitStart);
  assert.ok(accountSubmitStart >= 0 && accountSubmitEnd > accountSubmitStart);
  const accountSubmitBody = source.slice(accountSubmitStart, accountSubmitEnd);
  assert.doesNotMatch(accountSubmitBody, /isSummaryModelReady|summary_api_key_configured/);
});
