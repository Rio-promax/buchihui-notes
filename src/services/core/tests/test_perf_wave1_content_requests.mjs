import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import vm from "node:vm";

const source = await readFile(new URL("../app/ui/app.js", import.meta.url), "utf8");
const cacheStart = source.indexOf("  const CONTENT_CACHE_MAX_ENTRIES = 20;");
const cacheEnd = source.indexOf("\n  const thumbSrc", cacheStart);
const loadStart = source.indexOf("  function contentLoadTargetIsCurrent(");
const loadEnd = source.indexOf("\n  async function openContent", loadStart);
assert.ok(cacheStart >= 0 && cacheEnd > cacheStart && loadStart >= 0 && loadEnd > loadStart);

function makeContext(api) {
  const context = {
    S: { route: "content", contentId: "content-1", history: [], historyById: new Map(), historyVersion: 0 },
    api,
    contentOf: (entry) => entry?.content || entry || {},
    idOf: (entry) => (entry?.content || entry || {}).id,
  };
  vm.createContext(context);
  vm.runInContext(`
    const S = globalThis.S;
    let globalCacheEpoch = 0;
    let contentLoadSequence = 0;
    const contentMutationEpoch = new Map();
    ${source.slice(cacheStart, cacheEnd)}
    ${source.slice(loadStart, loadEnd)}
    globalThis.loadApi = {
      requestContentSnapshot, contentLoadTargetIsCurrent,
      contentLoadEpochsAreCurrent,
      invalidateContentSnapshots, replaceHistory, putContentSnapshot,
      getValidContentSnapshot,
    };
  `, context);
  return context;
}

test("content result uses exact 409 and missing-versions fallbacks, while 404 stops", async () => {
  const calls409 = [];
  const notReady = new Error("not ready");
  notReady.status = 409;
  notReady.detail = "archive_not_available";
  const fallback = makeContext(async (path) => {
    calls409.push(path);
    if (path.endsWith("/result")) throw notReady;
    if (path.endsWith("/summary-versions")) return [{ id: "v2", markdown: "latest" }];
    return { id: "content-1", title: "fallback" };
  });
  const fallbackResult = await fallback.loadApi.requestContentSnapshot("content-1");
  assert.deepEqual(calls409, [
    "/contents/content-1/result",
    "/contents/content-1/summary-versions",
    "/contents/content-1",
  ]);
  assert.equal(fallbackResult.snapshot.content.title, "fallback");
  assert.equal(fallbackResult.snapshot.versions[0].id, "v2");
  assert.equal(fallbackResult.snapshot.markdown, "latest");

  const callsMissingVersions = [];
  const missingVersions = makeContext(async (path) => {
    callsMissingVersions.push(path);
    if (path.endsWith("/result")) return { content: { id: "content-1" }, markdown: "summary" };
    return [{ id: "v1", markdown: "from-version" }];
  });
  const missingResult = await missingVersions.loadApi.requestContentSnapshot("content-1");
  assert.deepEqual(callsMissingVersions, [
    "/contents/content-1/result", "/contents/content-1/summary-versions",
  ]);
  assert.equal(missingResult.snapshot.markdown, "summary");

  const calls404 = [];
  const missingContent = new Error("missing");
  missingContent.status = 404;
  missingContent.detail = "content_not_found";
  const missing = makeContext(async (path) => { calls404.push(path); throw missingContent; });
  await assert.rejects(missing.loadApi.requestContentSnapshot("content-1"), /missing/);
  assert.deepEqual(calls404, ["/contents/content-1/result"]);
});

test("late content response cannot repopulate a snapshot after invalidation", async () => {
  let resolveResult;
  const calls = [];
  const context = makeContext((path) => {
    calls.push(path);
    if (path.endsWith("/result")) return new Promise((resolve) => { resolveResult = resolve; });
    throw new Error(`unexpected request ${path}`);
  });
  const pending = context.loadApi.requestContentSnapshot("content-1");
  await Promise.resolve();
  context.loadApi.invalidateContentSnapshots(["content-1"], "concurrent-write");
  resolveResult({
    content: { id: "content-1", title: "old" },
    versions: [{ id: "v1", markdown: "old body" }],
    record: { source_contents: [] },
  });
  const loaded = await pending;
  assert.deepEqual(calls, ["/contents/content-1/result"]);
  assert.equal(loaded.snapshot, null);
  assert.equal(context.loadApi.contentLoadTargetIsCurrent("content-1", loaded), true);
  assert.equal(context.loadApi.contentLoadEpochsAreCurrent("content-1", loaded.epochs), false);
});

test("older same-content request cannot replace the latest snapshot", async () => {
  let resolveFirst;
  let resolveSecond;
  let resultCalls = 0;
  const context = makeContext((path) => {
    assert.equal(path, "/contents/content-1/result");
    resultCalls += 1;
    return new Promise((resolve) => {
      if (resultCalls === 1) resolveFirst = resolve;
      else resolveSecond = resolve;
    });
  });
  const first = context.loadApi.requestContentSnapshot("content-1");
  await Promise.resolve();
  const second = context.loadApi.requestContentSnapshot("content-1");
  await Promise.resolve();
  resolveSecond({ content: { id: "content-1", title: "latest" }, versions: [] });
  const latest = await second;
  resolveFirst({ content: { id: "content-1", title: "old" }, versions: [] });
  const stale = await first;
  assert.equal(latest.snapshot.content.title, "latest");
  assert.equal(stale.snapshot, null);
  assert.equal(context.loadApi.getValidContentSnapshot("content-1").content.title, "latest");
});
