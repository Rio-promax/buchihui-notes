import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const appScript = readFileSync(new URL("../app/ui/app.js", import.meta.url), "utf8");

function extractDeclaration(startMarker, endMarker) {
  const start = appScript.indexOf(startMarker);
  assert.notEqual(start, -1, `${startMarker} must exist`);
  const end = appScript.indexOf(endMarker, start + startMarker.length);
  assert.notEqual(end, -1, `${endMarker} must follow ${startMarker}`);
  return appScript.slice(start, end);
}

function modelSettingsHarness() {
  const pane = {};
  const url = { value: "https://models.example/v1" };
  const key = { value: "entered-key" };
  const list = {
    id: "summary-model-options", hidden: true, innerHTML: "",
    replaceChildren() { this.innerHTML = ""; },
  };
  const input = {
    id: "summary-model-input", value: "old model",
    dataset: { modelPicker: "summary_model", settingKey: "summary_model" },
    attributes: {}, focused: false,
    setAttribute(name, value) { this.attributes[name] = value; },
    removeAttribute(name) { delete this.attributes[name]; },
    focus() { this.focused = true; },
  };
  const fields = {
    "[data-setting-key='summary_api_url']": url,
    "[data-setting-key='summary_api_key']": key,
    "[data-model-picker='summary_model']": input,
    "#summary-model-input": input,
    "#summary-model-options": list,
    "#set-pane": pane,
  };
  const requests = [];
  const notices = [];
  const context = {
    S: { summaryModels: [], asrModels: [] },
    $: (selector) => fields[selector] || null,
    $$: () => [],
    esc: (value) => String(value),
    post: async (path, body) => {
      requests.push({ path, body });
      return { models: ["Qwen-Plus", "Qwen-Max"] };
    },
    toast: (message) => notices.push(message),
  };
  vm.createContext(context);
  vm.runInContext(`
    ${extractDeclaration("  function modelPickerOptions(input) {", "\n  function moveModelCandidate")}
    ${extractDeclaration("  function selectModelCandidate(input, value) {", "\n  function enhanceProductSelect")}
    ${extractDeclaration("  function settingValue(key) {", "\n  // 服务器凭证")}
    async function handleModelAction(act, target) {
      switch (act) {
        ${extractDeclaration('      case "summary-models": {', '\n      case "summary-test":')}
        ${extractDeclaration('      case "model-candidate": {', '\n      /* 11-22 R5')}
      }
    }
    globalThis.handleModelAction = handleModelAction;
  `, context);
  return { context, input, list, requests, notices };
}

test("explicit model discovery requests the current endpoint and presents returned candidates", async () => {
  const { context, input, list, requests, notices } = modelSettingsHarness();
  assert.equal(requests.length, 0);

  await context.handleModelAction("summary-models", { dataset: {} });

  assert.equal(requests.length, 1);
  assert.equal(requests[0].path, "/settings/summary/models");
  assert.deepEqual(JSON.parse(JSON.stringify(requests[0].body)), {
    summary_api_url: "https://models.example/v1",
    summary_api_key: "entered-key",
  });
  assert.deepEqual(Array.from(context.S.summaryModels), ["Qwen-Plus", "Qwen-Max"]);
  assert.match(list.innerHTML, /data-act="model-candidate"[^>]*data-setting-key="summary_model"[^>]*data-model-value="Qwen-Plus"/);
  assert.match(list.innerHTML, /data-model-value="Qwen-Max"/);
  assert.equal(list.hidden, false);
  assert.equal(input.attributes["aria-expanded"], "true");
  assert.equal(notices.at(-1), "已获取 2 个模型");
});

test("selecting a discovered candidate fills the model field and closes the list", async () => {
  const { context, input, list, requests } = modelSettingsHarness();
  await context.handleModelAction("summary-models", { dataset: {} });
  assert.equal(list.hidden, false);

  await context.handleModelAction("model-candidate", {
    dataset: { settingKey: "summary_model", modelValue: "Qwen-Max" },
  });

  assert.equal(input.value, "Qwen-Max");
  assert.equal(list.hidden, true);
  assert.equal(list.innerHTML, "");
  assert.equal(input.attributes["aria-expanded"], "false");
  assert.equal(input.focused, true);
  assert.equal(requests.length, 1);
});
