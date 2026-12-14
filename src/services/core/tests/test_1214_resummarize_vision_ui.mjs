import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const APP_JS = fs.readFileSync(path.resolve(__dirname, "../app/ui/app.js"), "utf8");
const INDEX_HTML = fs.readFileSync(path.resolve(__dirname, "../app/ui/index.html"), "utf8");

function sliceBetween(startMarker, endMarker) {
  const start = APP_JS.indexOf(startMarker);
  const end = APP_JS.indexOf(endMarker, start);
  assert.ok(start >= 0, `missing start marker: ${startMarker}`);
  assert.ok(end > start, `missing end marker: ${endMarker}`);
  return APP_JS.slice(start, end);
}

const RESTYLE_BLOCK = sliceBetween(
  "  function openRestyle()",
  "  /* R13：来源链接交系统默认浏览器",
);

function buildHarness(content, { hasWebview = true, readResponse = null, readError = null, postResult = null } = {}) {
  const nodes = {
    "#restyle-vision-control": { hidden: true },
    "#restyle-vision-enabled": { checked: false },
    "#restyle-vision-hint": { hidden: true, textContent: "" },
    "#restyle-sheet": { hidden: true },
    "#restyle-error": { hidden: true, textContent: "" },
    "#restyle-style": { value: "general" },
    "#restyle-strength": { value: "standard" },
    "#restyle-extra-instruction": { value: "" },
    "#restyle-submit": { disabled: false, textContent: "提交" },
  };
  const toasts = [];
  const posts = [];
  const shellCalls = [];
  const context = {
    S: { contentId: "content-1", content, restyleSubmitting: false },
    window: hasWebview ? { chrome: { webview: { postMessage() {} } } } : {},
    $: (selector) => nodes[selector],
    toast(msg) { toasts.push(msg); },
    xhsOperationId() { return "op-1"; },
    async requestDesktopShell(platform, action, _account, payload, options) {
      shellCalls.push({ platform, action, payload, options });
      if (readError) throw readError;
      return readResponse;
    },
    async post(url, payload) {
      posts.push({ url, payload });
      return postResult || { job: { id: "job-9" } };
    },
    invalidateContentSnapshots() {},
    trackUsage() {},
    async refresh() {},
    renderResummarizeStatus() {},
    watchResummarizeJob() {},
  };
  const api = vm.runInNewContext(
    `${RESTYLE_BLOCK}\n({ openRestyle, closeRestyle, needsXhsVisionRefetch, renderRestyleVisionHint, submitRestyle })`,
    context,
  );
  return { api, nodes, toasts, posts, shellCalls, context };
}

test("restyle modal keeps clean checkbox label count and includes hidden hint slot", () => {
  assert.equal((INDEX_HTML.match(/画面识别/g) || []).length, 2);
  assert.match(INDEX_HTML, /id="restyle-vision-hint"\s+hidden/);
});

test("openRestyle shows vision option for video, image, and XHS notes while hiding pure text and audio", () => {
  const visibleCases = [
    { kind: "video", platform: "bilibili" },
    { kind: "image", platform: "local" },
    { kind: "article", platform: "xiaohongshu" },
    { kind: "article", platform: "xiaohongshu", xhs_video_note: true },
    { kind: "article", platform: "web", has_summary_image: true },
  ];
  for (const content of visibleCases) {
    const { api, nodes } = buildHarness(content);
    api.openRestyle();
    assert.equal(nodes["#restyle-vision-control"].hidden, false, `expected visible for ${JSON.stringify(content)}`);
    assert.equal(nodes["#restyle-vision-enabled"].checked, false);
    assert.equal(nodes["#restyle-vision-hint"].hidden, true);
  }

  const hiddenCases = [
    { kind: "article", platform: "local" },
    { kind: "article", platform: "zhihu" },
    { kind: "audio", platform: "local" },
    { kind: "pdf", platform: "local" },
  ];
  for (const content of hiddenCases) {
    const { api, nodes } = buildHarness(content);
    api.openRestyle();
    assert.equal(nodes["#restyle-vision-control"].hidden, true, `expected hidden for ${JSON.stringify(content)}`);
  }
});

test("renderRestyleVisionHint displays contextual guidance only when checked", () => {
  // XHS without archived visual inside desktop shell
  const desktop = buildHarness({
    kind: "article",
    platform: "xiaohongshu",
    canonical_url: "https://www.xiaohongshu.com/explore/67f0abcd1234567890abcd23",
    has_summary_image: false,
    has_reusable_storyboard: false,
  }, { hasWebview: true });
  desktop.api.openRestyle();
  desktop.nodes["#restyle-vision-enabled"].checked = true;
  desktop.api.renderRestyleVisionHint();
  assert.equal(desktop.nodes["#restyle-vision-hint"].hidden, false);
  assert.match(desktop.nodes["#restyle-vision-hint"].textContent, /自动重新读取原小红书笔记/);

  // Outside desktop shell
  const browser = buildHarness({
    kind: "article",
    platform: "xiaohongshu",
    canonical_url: "https://www.xiaohongshu.com/explore/67f0abcd1234567890abcd23",
    has_summary_image: false,
    has_reusable_storyboard: false,
  }, { hasWebview: false });
  browser.api.openRestyle();
  browser.nodes["#restyle-vision-enabled"].checked = true;
  browser.api.renderRestyleVisionHint();
  assert.match(browser.nodes["#restyle-vision-hint"].textContent, /需在桌面应用中补抓/);

  // Archived XHS image already exists -> reuse hint
  const archived = buildHarness({
    kind: "article",
    platform: "xiaohongshu",
    canonical_url: "https://www.xiaohongshu.com/explore/67f0abcd1234567890abcd23",
    has_summary_image: true,
    has_reusable_storyboard: false,
  }, { hasWebview: true });
  archived.api.openRestyle();
  archived.nodes["#restyle-vision-enabled"].checked = true;
  archived.api.renderRestyleVisionHint();
  assert.match(archived.nodes["#restyle-vision-hint"].textContent, /已归档画面/);
});

test("submitRestyle refetches XHS note in desktop shell when vision is checked and archive lacks visuals", async () => {
  const { api, nodes, shellCalls, posts, toasts } = buildHarness(
    {
      kind: "article",
      platform: "xiaohongshu",
      title: "淡淡的幸福感文案2.0",
      canonical_url: "https://www.xiaohongshu.com/explore/67f0abcd1234567890abcd23",
      has_summary_image: false,
      has_reusable_storyboard: false,
    },
    {
      hasWebview: true,
      readResponse: {
        status: "CONNECTED",
        note: {
          url: "https://www.xiaohongshu.com/explore/67f0abcd1234567890abcd23",
          title: "淡淡的幸福感文案2.0",
          text: "#朋友圈文案",
          image_urls: ["https://sns-webpic-qc.xhscdn.com/a1.jpg"],
          media_type: "image",
        },
      },
    },
  );
  api.openRestyle();
  nodes["#restyle-vision-enabled"].checked = true;
  await api.submitRestyle();

  assert.equal(shellCalls.length, 1);
  assert.equal(shellCalls[0].action, "read_note_link");
  assert.equal(posts.length, 1);
  assert.equal(posts[0].payload.vision_enabled, true);
  assert.deepEqual(posts[0].payload.xiaohongshu_source.image_urls, ["https://sns-webpic-qc.xhscdn.com/a1.jpg"]);
  assert.equal(toasts[0], "已重新读取原帖画面并提交重新总结");
});

test("submitRestyle skips shell refetch when archived visual exists and surfaces errors without closing on refetch failure", async () => {
  const reused = buildHarness(
    {
      kind: "article",
      platform: "xiaohongshu",
      canonical_url: "https://www.xiaohongshu.com/explore/67f0abcd1234567890abcd23",
      has_summary_image: true,
    },
    { hasWebview: true },
  );
  reused.api.openRestyle();
  reused.nodes["#restyle-vision-enabled"].checked = true;
  await reused.api.submitRestyle();
  assert.equal(reused.shellCalls.length, 0);
  assert.equal(reused.posts[0].payload.xiaohongshu_source, undefined);
  assert.equal(reused.toasts[0], "已提交重新总结");

  const failed = buildHarness(
    {
      kind: "article",
      platform: "xiaohongshu",
      canonical_url: "https://www.xiaohongshu.com/explore/67f0abcd1234567890abcd23",
      has_summary_image: false,
    },
    {
      hasWebview: true,
      readError: Object.assign(new Error("verify"), { status: "VERIFY_REQUIRED" }),
    },
  );
  failed.api.openRestyle();
  failed.nodes["#restyle-vision-enabled"].checked = true;
  await failed.api.submitRestyle();
  assert.equal(failed.posts.length, 0);
  assert.equal(failed.nodes["#restyle-sheet"].hidden, false);
  assert.equal(failed.nodes["#restyle-error"].hidden, false);
  assert.match(failed.nodes["#restyle-error"].textContent, /小红书窗口完成验证/);

  const fallback = buildHarness(
    {
      kind: "article",
      platform: "xiaohongshu",
      canonical_url: "https://www.xiaohongshu.com/explore/67f0abcd1234567890abcd23",
      has_summary_image: false,
    },
    {
      hasWebview: false,
      postResult: { job: { id: "job-10", vision_status: "unavailable" } },
    },
  );
  fallback.api.openRestyle();
  fallback.nodes["#restyle-vision-enabled"].checked = true;
  await fallback.api.submitRestyle();
  assert.equal(fallback.shellCalls.length, 0);
  assert.equal(fallback.toasts[0], "没有可用画面，请重新导入。已用现有文字提交重新总结");
});
