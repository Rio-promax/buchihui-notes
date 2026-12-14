import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import vm from "node:vm";

const source = await readFile(new URL("../app/ui/library-cover-layout.js", import.meta.url), "utf8");
const { measure, sizeTier, fitsCover } = vm.runInNewContext(source + "\nLibraryCoverLayout;");

test("masonry fills the shortest column, breaking ties left and including measured text", () => {
  const { items, height } = measure("masonry", [1.5, 1.5, 1.5, 1.5], 620, 300, [0, 48, 24, 0]);
  assert.deepEqual(Array.from(items, card => [card.x, card.y, card.width, card.height, card.textHeight]), [
    [0, 0, 300, 200, 0], [320, 0, 300, 200, 48], [0, 224, 300, 200, 24], [320, 272, 300, 200, 0],
  ]);
  assert.equal(height, 472);
});

test("masonry clamps both ends of the original ratio and fits one column in a narrow window", () => {
  const { items, height } = measure("masonry", [0.01, 9], 75, 254);
  assert.deepEqual(Array.from(items, card => [card.x, card.y, card.width, Math.round(card.height * 100) / 100]), [
    [0, 0, 75, 100], [0, 124, 75, 40.54],
  ]);
  assert.equal(Math.round(height * 100) / 100, 164.54);
});

test("justified accepts a tie and uses the taller text block when positioning the next row", () => {
  const { items, height } = measure("justified", [1, 1, 1], 412, 306, [21, 42, 21]);
  assert.deepEqual(Array.from(items, card => [card.x, card.y, card.width, card.height, card.textHeight]), [
    [0, 0, 200, 200, 42], [212, 0, 200, 200, 42], [0, 268, 306, 306, 21],
  ]);
  assert.equal(height, 595);
});

test("justified rejects a tighter target match when the next card would narrow the row below 96 px", () => {
  const rejected = measure("justified", [1, 1], 200, 98);
  assert.equal(rejected.items[0].height, 98 * 1.28);
  assert.ok(rejected.items[1].y > 0);
  const accepted = measure("justified", [1, 1], 204, 98);
  assert.deepEqual(Array.from(accepted.items, card => [card.x, card.y, card.width]), [[0, 0, 96], [108, 0, 96]]);
});

test("justified clamps effective ratios and keeps the last row left-aligned without stretching", () => {
  const { items, height } = measure("justified", [0.01, 9], 700, 214);
  assert.equal(height, 214);
  assert.equal(items[0].width, 214 * 0.78);
  assert.equal(items[1].width, 214 * 1.32);
  assert.equal(items[1].x, items[0].width + 20);
  assert.ok(items[1].x + items[1].width < 700);
  const narrow = measure("justified", [1], 45, 214);
  assert.equal(narrow.items[0].width, 45);
  for (const layout of ["masonry", "justified"]) {
    assert.equal(measure(layout, [], 700, 214).height, 0);
  }
});

test("card tiers follow effective size and light cropping uses original image ratio", () => {
  assert.deepEqual([205, 146, 96, 95].map(width => sizeTier(width, 400)), ["full", "compact", "title", "cover"]);
  assert.equal(sizeTier(280, 90), "title");
  assert.equal(fitsCover(111, 100, 1), true);
  assert.equal(fitsCover(112, 100, 1), false);
  assert.equal(fitsCover(84, 100, 0.45), false);
});
