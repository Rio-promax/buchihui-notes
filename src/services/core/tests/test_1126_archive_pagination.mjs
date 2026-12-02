import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import vm from "node:vm";

const source = await readFile(new URL("../app/ui/app.js", import.meta.url), "utf8");

function archiveLoader(api) {
  const start = source.indexOf("  async function loadArchivedHistory() {");
  const end = source.indexOf("\n  async function loadBase()", start);
  assert.ok(start >= 0 && end > start, "archive history loader must remain an explicit UI entrypoint");
  const context = { api };
  vm.createContext(context);
  vm.runInContext(`${source.slice(start, end)}\nglobalThis.loadArchivedHistory = loadArchivedHistory;`, context);
  return context.loadArchivedHistory;
}

test("archive loader uses a large bounded page and preserves entries across the page boundary", async () => {
  const entries = Array.from({ length: 2001 }, (_, index) => ({ id: `entry-${index}` }));
  const requests = [];
  const load = archiveLoader(async (path) => {
    requests.push(path);
    const query = new URLSearchParams(path.split("?")[1]);
    const limit = Number(query.get("limit"));
    const offset = Number(query.get("offset"));
    return entries.slice(offset, offset + limit);
  });

  const result = await load();

  assert.equal(result.length, entries.length);
  assert.equal(result[0].id, "entry-0");
  assert.equal(result.at(-1).id, "entry-2000");
  assert.equal(requests.length, 2);
  assert.match(requests[0], /limit=2000&offset=0/);
  assert.match(requests[1], /limit=2000&offset=2000/);
});

test("archive loader returns an empty result after one empty page", async () => {
  const requests = [];
  const load = archiveLoader(async (path) => { requests.push(path); return []; });

  const result = await load();
  assert.equal(result.length, 0);
  assert.equal(requests.length, 1);
});

function refreshRunner({ S, loadArchivedHistory, api = async () => ({}), toast = () => {} }) {
  const start = source.indexOf("  async function refresh(key, options = {}) {");
  const end = source.indexOf("\n  /* 11-22：", start);
  assert.ok(start >= 0 && end > start, "refresh must remain an explicit UI entrypoint");
  const context = { S, loadArchivedHistory, api, toast };
  vm.createContext(context);
  vm.runInContext(`${source.slice(start, end)}\nglobalThis.refresh = refresh;`, context);
  return context.refresh;
}

test("refresh('history') updates S.history and clears S.historyLoadFailed", async () => {
  const S = { history: [{ id: "old-1" }, { id: "deleted-2" }], historyLoadFailed: true };
  const refresh = refreshRunner({
    S,
    loadArchivedHistory: async () => [{ id: "old-1" }],
  });

  const ok = await refresh("history");

  assert.equal(ok, true);
  assert.equal(S.historyLoadFailed, false);
  assert.deepEqual(S.history, [{ id: "old-1" }]);
});
