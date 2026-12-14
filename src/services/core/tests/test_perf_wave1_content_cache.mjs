import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import vm from "node:vm";

const source = await readFile(new URL("../app/ui/app.js", import.meta.url), "utf8");
const start = source.indexOf("  const CONTENT_CACHE_MAX_ENTRIES = 20;");
const end = source.indexOf("\n  const thumbSrc", start);
assert.ok(start >= 0 && end > start, "ContentCacheBus must remain a small top-level block");

function createCacheContext() {
  const context = {
    S: { history: [], historyById: new Map(), historyVersion: 0 },
    contentOf: (entry) => entry?.content || entry || {},
    idOf: (entry) => (entry?.content || entry || {}).id,
  };
  vm.createContext(context);
  vm.runInContext(`
    const S = globalThis.S;
    let globalCacheEpoch = 0;
    const contentMutationEpoch = new Map();
    ${source.slice(start, end)}
    globalThis.cacheApi = {
      getValidContentSnapshot, putContentSnapshot, patchContentInMemory,
      invalidateContentSnapshots, replaceHistory,
      epoch: (id) => contentMutationEpoch.get(id) || 0,
      globalEpoch: () => globalCacheEpoch,
      entries: () => Array.from(contentSnapshotCache.keys()),
    };
  `, context);
  return context;
}

test("ContentCacheBus patches metadata, rejects stale writes, and caps the LRU at 20", () => {
  const context = createCacheContext();
  const { cacheApi } = context;
  cacheApi.replaceHistory([
    { content: { id: "content-0", title: "A", updated_at: "2026-12-10T00:00:00Z", tag_ids: [] } },
  ]);
  const expectedEpochs = { content: 0, global: 0 };
  const original = cacheApi.putContentSnapshot("content-0", {
    content: { id: "content-0", title: "A" },
    versions: [{ id: "v1", markdown: "body" }],
    articleSources: [], activeVersionId: "v1",
  }, expectedEpochs);
  assert.equal(cacheApi.getValidContentSnapshot("content-0").content.title, "A");

  cacheApi.patchContentInMemory("content-0", { title: "B", starred: true });
  const patched = cacheApi.getValidContentSnapshot("content-0");
  assert.equal(patched.content.title, "B");
  assert.equal(patched.content.starred, true);
  assert.equal(patched.versions[0].markdown, "body");
  assert.equal(patched.mutationEpoch, 1);
  assert.equal(context.S.historyById.get("content-0").content.title, "B");
  assert.equal(context.S.historyVersion, 2);

  cacheApi.invalidateContentSnapshots(["content-0"], "late-response");
  assert.equal(cacheApi.putContentSnapshot("content-0", original, expectedEpochs), null);
  assert.equal(cacheApi.getValidContentSnapshot("content-0"), null);

  for (let index = 0; index < 21; index += 1) {
    const id = `lru-${index}`;
    cacheApi.replaceHistory([{ content: { id, title: id } }]);
    cacheApi.putContentSnapshot(id, { content: { id }, versions: [], articleSources: [] }, { content: 0, global: 0 });
  }
  assert.equal(cacheApi.entries().length, 20);
  assert.equal(cacheApi.entries().includes("lru-0"), false);
  assert.equal(cacheApi.entries().includes("lru-20"), true);

  const previousGlobalEpoch = cacheApi.globalEpoch();
  cacheApi.invalidateContentSnapshots("all", "full-reset");
  assert.equal(cacheApi.entries().length, 0);
  assert.equal(cacheApi.globalEpoch(), previousGlobalEpoch + 1);
});
