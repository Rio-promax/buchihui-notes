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

test("library classify and delete actions use batch endpoints and refresh the recycle bin", () => {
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
  assert.match(tileDeleteBlock, /S\.pickedContents\.delete\(deletedId\)/);

  const docDeleteBlock = source.slice(source.indexOf('case "doc-delete":'), source.indexOf('case "doc-more":'));
  assert.match(docDeleteBlock, /S\.selectedContents\.delete\(deletedId\)/);
  assert.match(docDeleteBlock, /S\.pickedContents\.delete\(deletedId\)/);
  assert.match(docDeleteBlock, /S\.contentId\s*=\s*null/);
  assert.match(docDeleteBlock, /S\.content\s*=\s*null/);
  assert.match(docDeleteBlock, /url\.searchParams\.delete\("content_id"\)/);
});
