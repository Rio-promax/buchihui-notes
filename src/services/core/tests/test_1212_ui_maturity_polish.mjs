import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const UI_DIR = path.resolve(__dirname, "../app/ui");
const html = fs.readFileSync(path.join(UI_DIR, "index.html"), "utf8");
const js = fs.readFileSync(path.join(UI_DIR, "app.js"), "utf8");

test("task filters put 待处理 before 已完成 and rename completed action to 查看笔记", () => {
  const runningIdx = html.indexOf('data-job-filter="running"');
  const incompleteIdx = html.indexOf('data-job-filter="incomplete"');
  const completedIdx = html.indexOf('data-job-filter="completed"');
  assert.ok(runningIdx > 0 && incompleteIdx > runningIdx && completedIdx > incompleteIdx);
  assert.match(html, /data-job-filter="incomplete"[^>]*>待处理</);
  assert.match(js, /let action = "查看笔记", act = "job-open";/);
  assert.match(js, /failure && job\.recovery_action === "settings"\s*\?\s*`<button class="link-btn link-btn--primary" type="button" data-act="job-settings"/);
  assert.match(js, /<button class="btn btn--quiet" type="button" data-act="\$\{state\.act\}"/);
});

test("library places 总库 before 分组筛选 and 星标 beside 平台筛选, renames 管理分类/多选/编辑属性, and adds AI 问答 to dock", () => {
  const totalIdx = html.indexOf('data-act="lib-total"');
  const purposeIdx = html.indexOf('data-group-filter="purpose"');
  const tagIdx = html.indexOf('data-group-filter="tag"');
  const domainIdx = html.indexOf('data-group-filter="domain"');
  const starIdx = html.indexOf('id="lib-starred-filter"');
  assert.ok(totalIdx > 0 && purposeIdx > totalIdx && tagIdx > purposeIdx && domainIdx > tagIdx && starIdx > domainIdx);
  assert.match(html, /id="lib-edit-btn">多选</);
  assert.match(html, /data-act="lib-groups-open"[\s\S]{0,80}管理分类/);
  assert.match(html, /data-act="lib-ask-selected"[\s\S]{0,80}AI 问答/);
  assert.match(js, /editBtn\.textContent = editing \? "退出多选" : "多选";/);
  assert.match(js, /hiddenSelectedCount > 0\s*\?\s*`已选 \$\{selCount\} 条（\$\{hiddenSelectedCount\} 条不在当前筛选）`/);
  assert.match(js, /\$\("#lib-batch-edit"\)\.hidden = true;/);
  assert.match(js, /\$\("#lib-delete-btn"\)\.hidden = true;/);
});

test("card menu separates 选择用处 hover submenu, group modal puts 标签 before 领域, and default display order is 用处→标签→领域", () => {
  const tileMoreStart = js.indexOf('case "tile-more":');
  const tileMoreEnd = js.indexOf('case "tile-star":', tileMoreStart);
  const tileMoreBlock = js.slice(tileMoreStart, tileMoreEnd);
  assert.match(tileMoreBlock, /label: "选择用处"/);
  assert.match(tileMoreBlock, /submenu: PURPOSE_OPTIONS\.map/);
  assert.match(tileMoreBlock, /act: "tile-toggle-purpose"/);
  assert.match(tileMoreBlock, /label: "选择分组", act: "tile-edit-groups"/);
  assert.match(tileMoreBlock, /openGroupPick\(\[target\.dataset\.arg\], \{ scope: "group" \}\)/);

  const modalTabsStart = html.indexOf('id="group-pick-tabs"');
  const modalTabsEnd = html.indexOf("</div>", modalTabsStart);
  const modalTabs = html.slice(modalTabsStart, modalTabsEnd);
  const tabPurposeIdx = modalTabs.indexOf('data-kind="purpose"');
  const tabTagIdx = modalTabs.indexOf('data-kind="tag"');
  const tabDomainIdx = modalTabs.indexOf('data-kind="domain"');
  assert.ok(tabPurposeIdx > 0 && tabTagIdx > tabPurposeIdx && tabDomainIdx > tabTagIdx);

  assert.match(js, /return \["purpose", "tag", "domain"\];/);
  assert.doesNotMatch(js, /\|\| \["domain", "purpose", "tag"\]/);
});

test("collection cards remove first-item tile-more and avoid showing first-item introduction", () => {
  const start = js.indexOf("function collectionTileHtml(group)");
  const end = js.indexOf("function renderLibrary()", start);
  assert.ok(start > 0 && end > start);
  const block = js.slice(start, end);
  assert.doesNotMatch(block, /data-act="tile-more"/);
  assert.doesNotMatch(block, /first\.introduction/);
});

test("AI triage inherits current library filter scope", () => {
  assert.match(js, /case "ai-triage-open":\s*\{[\s\S]{0,120}visibleLibraryContentIds\(\)/);
});

test("ask view keeps 问答设置 expand trigger and bottom toggle, separates citations, and cleans legacy folder label", () => {
  assert.match(html, /class="ask-expand"[^>]*data-act="ask-expand"/);
  assert.match(html, /data-act="ask-toggle-scope"/);
  assert.match(html, /<h2 class="pane__title">问答设置<\/h2>/);
  assert.doesNotMatch(js, /收藏根目录/);
  assert.match(js, /引用来源：\$\{citedIds\.length\} 条内容/);
  assert.match(js, /S\.contentReturn = S\.route === "ask"\s*\?\s*\{ route: "ask"/);
  assert.match(js, /if \(context\.route === "ask"\)/);
});

test("detail toolbar adds top back & AI ask, moves delete/refresh into more, merges resummarize into version menu, and exports active version", () => {
  assert.match(html, /id="doc-back-top"/);
  assert.match(html, /data-act="doc-ask"/);
  assert.doesNotMatch(html, /id="doc-refresh-btn"/);
  assert.match(js, /label: "\+ 重新总结", act: "doc-regenerate"/);
  assert.match(js, /label: "移入回收站", act: "doc-delete", danger: true/);
  assert.match(js, /downloadBlob\(text, filename,/);
  assert.match(js, /if \(ctx && Array\.isArray\(ctx\.ids\)\)/);
});

test("ordinary link full-reuse does not jump to empty tasks view", () => {
  const start = js.indexOf("if (!createdItems.length) {");
  const end = js.indexOf('return toast("没有创建新任务");', start);
  assert.ok(start > 0 && end > start);
  const block = js.slice(start, end);
  assert.doesNotMatch(block, /go\("tasks"\)/);
  assert.match(block, /go\("content", \{ contentId: firstReusedId \}\)/);
});
