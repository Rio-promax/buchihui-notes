import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import vm from "node:vm";

const source = await readFile(new URL("../app/ui/app.js", import.meta.url), "utf8");

test("library batches cap requests at 200 and continue after a failed batch", async () => {
  const start = source.indexOf("  const LIBRARY_BATCH_SIZE = 200;");
  const end = source.indexOf("\n  function renderLibraryToolbar()", start);
  assert.ok(start >= 0 && end > start, "library batch runner must remain an explicit boundary");
  const context = {};
  vm.createContext(context);
  vm.runInContext(
    `${source.slice(start, end)}\nglobalThis.runLibraryBatches = runLibraryBatches;`,
    context,
  );

  const sizes = [];
  const ids = Array.from({ length: 401 }, (_, index) => `content-${index}`);
  const report = await context.runLibraryBatches(ids, async (batch) => {
    sizes.push(batch.length);
    if (sizes.length === 1) {
      return {
        succeeded: batch.slice(0, 198),
        skipped: [batch[198]],
        failed: [{ id: batch[199], reason: "missing" }],
      };
    }
    if (sizes.length === 2) throw new Error("offline");
    return { succeeded: batch, skipped: [], failed: [] };
  });

  assert.deepEqual(sizes, [200, 200, 1]);
  assert.equal(report.succeeded.length, 199);
  assert.equal(report.skipped.length, 1);
  assert.equal(report.failed.length, 201);
  assert.equal(report.failed[0].id, "content-199");
  assert.equal(report.failed.at(-1).id, "content-399");
  assert.equal(report.succeeded.at(-1), "content-400");
});

test("library star and delete actions use batch endpoints and refresh the recycle bin", () => {
  assert.match(source, /post\("\/contents\/batch-organize"/);
  assert.match(source, /post\("\/contents\/batch-delete"/);
  const start = source.indexOf('case "lib-delete":');
  const end = source.indexOf('case "lib-group-create":', start);
  const deletion = source.slice(start, end);
  assert.match(deletion, /refresh\("trash"\)/);
  assert.match(deletion, /report\.failed\.forEach/);
});

test("group rename/delete and single-item delete keep history, selection, and detail URL in sync", () => {
  const renameBlock = source.slice(source.indexOf('case "lib-group-rename":'), source.indexOf('case "lib-group-delete":'));
  assert.match(renameBlock, /refresh\("history"\)/);

  const groupDeleteBlock = source.slice(source.indexOf('case "lib-group-delete":'), source.indexOf('case "lib-group-more":'));
  assert.match(groupDeleteBlock, /refresh\("history"\)/);

  const tagDeleteBlock = source.slice(source.indexOf('case "tag-delete":'), source.indexOf('case "tag-more":'));
  assert.match(tagDeleteBlock, /refresh\("history"\)/);

  const tileDeleteBlock = source.slice(source.indexOf('case "tile-delete":'), source.indexOf('/* 图四 */'));
  assert.match(tileDeleteBlock, /const deletedId = target\.dataset\.arg/);
  assert.match(tileDeleteBlock, /del\(`\/contents\/\$\{deletedId\}`\)/);
  assert.match(tileDeleteBlock, /S\.selectedContents\.delete\(deletedId\)/);

  const docDeleteBlock = source.slice(source.indexOf('case "doc-delete":'), source.indexOf('case "doc-more":'));
  assert.match(docDeleteBlock, /S\.selectedContents\.delete\(deletedId\)/);
  assert.match(docDeleteBlock, /S\.contentId\s*=\s*null/);
  assert.match(docDeleteBlock, /S\.content\s*=\s*null/);
  assert.match(docDeleteBlock, /url\.searchParams\.delete\("content_id"\)/);
});


test("group checklist reflects saved values and applies only explicit changes to each item", async () => {
  const history = new Map([
    ["one", { domain_ids: ["T01"], tag_ids: ["private"], purposes: ["knowledge"] }],
    ["two", { domain_ids: ["T15"], tag_ids: [], purposes: ["knowledge", "tool"] }],
  ]);
  const nodes = new Map();
  const inputs = ["T01", "T15"].map((id) => ({ dataset: { groupPickId: id } }));
  const tabButtons = ["purpose", "tag", "domain"].map((kind) => ({
    dataset: { kind },
    hidden: false,
    classList: { toggle() {} },
    setAttribute() {},
  }));
  const requests = [];
  const context = vm.createContext({
    S: {
      historyById: history,
      topics: [{ id: "T01", name: "领域一" }, { id: "T15", name: "领域二" }],
      tags: [{ id: "private", name: "私有标签" }],
    },
    PURPOSE_OPTIONS: [
      { id: "knowledge", name: "知识" },
      { id: "tool", name: "工具" },
    ],
    contentOf: (entry) => entry,
    esc: String,
    $: (selector) => {
      if (!nodes.has(selector)) nodes.set(selector, { setAttribute() {} });
      return nodes.get(selector);
    },
    $$: (selector) => {
      if (selector === "[data-group-pick-id]") return inputs;
      if (selector === "[data-act='group-pick-kind']") return tabButtons;
      return [];
    },
    renderLibrary() {},
    toast() {},
    runLibraryBatches: (ids, submit) => submit(ids),
    patch: async (path, payload) => {
      const id = path.split("/").at(-1);
      requests.push([id, JSON.parse(JSON.stringify(payload))]);
      if (id === "two" && requests.length === 2) throw new Error("offline");
      return { ...history.get(id), ...payload };
    },
    patchContentInMemory: (id, content) => history.set(id, content),
  });
  const start = source.indexOf("  const GROUP_PICK_FIELDS");
  const end = source.indexOf("  function libraryCoverOrientation", start);
  vm.runInContext(source.slice(start, end), context);

  context.openGroupPick(["one", "two"], { kind: "domain" });
  assert.equal(inputs[0].indeterminate, true);
  assert.equal(inputs[1].indeterminate, true);

  context.S.groupPick.changes.domain.set("T01", true);
  context.S.groupPick.changes.purpose.set("knowledge", false);
  await context.submitGroupPick();
  assert.deepEqual(requests, [
    ["one", { purposes: [] }],
    ["two", { domain_ids: ["T15", "T01"], purposes: ["tool"] }],
  ]);
  assert.equal(context.S.groupPick.failures.length, 1);
  assert.deepEqual(history.get("one").tag_ids, ["private"]);
  await context.submitGroupPick();
  assert.deepEqual(requests[2], requests[1]);
  assert.equal(context.S.groupPick, null);

  context.openGroupPick(["two"], { scope: "group" });
  assert.equal(context.S.groupPick.kind, "tag");
  assert.deepEqual(Array.from(context.S.groupPick.allowedKinds), ["tag", "domain"]);
  assert.equal(nodes.get("#group-pick-tabs").hidden, false);
  assert.equal(tabButtons[0].hidden, true);
  assert.equal(tabButtons[1].hidden, false);
  assert.equal(tabButtons[2].hidden, false);
  context.S.groupPick.kind = "domain";
  context.renderGroupPickModal();
  assert.equal(inputs[0].indeterminate, false);
  assert.match(nodes.get("#group-pick-list").innerHTML, /data-group-pick-id="T01"\s+checked/);

  context.openGroupPick(["two"], { scope: "purpose" });
  assert.equal(context.S.groupPick.kind, "purpose");
  assert.equal(nodes.get("#group-pick-title").textContent, "选择用处");
  assert.equal(nodes.get("#group-pick-tabs").hidden, true);
  assert.match(nodes.get("#group-pick-list").innerHTML, /data-group-pick-id="tool"\s+checked/);
});
