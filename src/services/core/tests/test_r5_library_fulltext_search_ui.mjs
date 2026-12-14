import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import vm from "node:vm";

const source = (await readFile(new URL("../app/ui/app.js", import.meta.url), "utf8")).replace(/\r\n/g, "\n");
function extract(start, end) {
  const from = source.indexOf(start);
  const to = source.indexOf(end, from + start.length);
  assert.ok(from >= 0 && to > from, start);
  return source.slice(from, to);
}

function setup() {
  const wrap = (id, fields = {}) => ({
    content: { id, title: "Video " + id, platform: "bilibili", starred: true, ...fields },
  });
  const local = wrap("local", { title: "Needle & thread" });
  const summary = wrap("summary");
  const transcript = wrap("transcript");
  const otherPlatform = wrap("other-platform", { platform: "youtube" });
  const unstarred = wrap("unstarred", { starred: false });
  const S = {
    history: [local, summary, transcript, otherPlatform, unstarred],
    libQuery: "", libSearchRemoteQuery: "", libSearchRemoteIds: null,
    libFilters: { platform: "bilibili" }, starredOnly: true,
  };
  const renders = [];
  const timers = new Map();
  const requests = [];
  let nextTimer = 0;
  const ui = vm.runInNewContext([
    extract("  const API =", "\n"),
    extract("  async function api(", "  const post ="),
    extract("  const contentOf =", "\n"),
    extract("  let libSearchTrackTimer =", "  let lastDuplicatePreviewSnapshot"),
    extract("  function libraryEntries()", "  /* 11-23：进入详情时冻结"),
    "({ libraryEntries, input(event) {",
    extract('      if (event.target.id === "lib-search")', '      if (event.target.id === "doc-quick-search")'),
    "} })",
  ].join("\n"), {
    S,
    renderLibrary: () => renders.push(Array.from(ui.libraryEntries(), ({ content }) => content.id)),
    trackUsage() {},
    setTimeout(callback, delay) {
      timers.set(++nextTimer, { callback, delay });
      return nextTimer;
    },
    clearTimeout: (id) => timers.delete(id),
    fetch: (url) => new Promise((resolve, reject) => {
      requests.push({ url, respond: (entries) => resolve({ ok: true, json: async () => entries }), reject });
    }),
  });
  const searchTimers = () => [...timers].filter(([, timer]) => timer.delay === 180);
  return {
    S, renders, requests, summary, transcript, otherPlatform, unstarred, searchTimers,
    input: (value) => ui.input({ target: { id: "lib-search", value } }),
    startSearch() {
      assert.equal(searchTimers().length, 1);
      const [[id, { callback }]] = searchTimers();
      timers.delete(id);
      return callback();
    },
  };
}

test("renders local matches immediately and merges backend summary and transcript hits through filters", async () => {
  const ui = setup();
  ui.input("N");
  ui.input("  Needle & thread  ");
  assert.deepEqual(ui.renders.at(-1), ["local"]);
  assert.equal(ui.requests.length, 0);

  const search = ui.startSearch();
  assert.equal(ui.requests[0].url, "/api/v1/history?archived_only=true&compact=true&limit=2000&q=Needle%20%26%20thread");
  ui.requests[0].respond([ui.summary, ui.transcript, ui.otherPlatform, ui.unstarred]);
  await search;
  assert.deepEqual(ui.renders.at(-1), ["local", "summary", "transcript"]);
});

test("ignores out-of-order responses, including an earlier request for the same query", async () => {
  const ui = setup();
  ui.input("needle");
  const first = ui.startSearch();
  ui.input("other");
  const second = ui.startSearch();
  ui.input("needle");
  const latest = ui.startSearch();

  ui.requests[2].respond([ui.transcript]);
  await latest;
  ui.requests[1].respond([ui.summary]);
  ui.requests[0].respond([ui.summary]);
  await Promise.all([first, second]);
  assert.deepEqual(ui.renders.at(-1), ["local", "transcript"]);
  assert.deepEqual([...ui.S.libSearchRemoteIds], ["transcript"]);
});

test("clearing search resets remote hits and cancels pending or in-flight results", async () => {
  const ui = setup();
  ui.input("needle");
  const search = ui.startSearch();
  ui.requests[0].respond([ui.summary]);
  await search;
  ui.input(" ");
  assert.equal(ui.S.libSearchRemoteQuery, "");
  assert.equal(ui.S.libSearchRemoteIds, null);
  assert.deepEqual(ui.renders.at(-1), ["local", "summary", "transcript"]);

  ui.input("needle");
  const inFlight = ui.startSearch();
  ui.input("other");
  ui.input("");
  assert.equal(ui.searchTimers().length, 0);
  ui.requests[1].respond([ui.summary]);
  await inFlight;
  assert.equal(ui.S.libSearchRemoteQuery, "");
  assert.equal(ui.S.libSearchRemoteIds, null);
});

test("keeps local results when the remote search fails", async () => {
  const ui = setup();
  ui.input("needle");
  const search = ui.startSearch();
  ui.requests[0].reject(new Error("offline"));
  await search;
  assert.deepEqual(ui.renders, [["local"]]);
  assert.equal(ui.S.libSearchRemoteIds, null);
});
