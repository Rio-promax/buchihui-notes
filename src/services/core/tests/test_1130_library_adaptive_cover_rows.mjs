import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import vm from "node:vm";

const jsSource = await readFile(new URL("../app/ui/app.js", import.meta.url), "utf8");
const cssSource = await readFile(new URL("../app/ui/style.css", import.meta.url), "utf8");

function loadAdaptiveHelpers() {
  const start = jsSource.indexOf("  function libraryCoverOrientation(platform) {");
  const end = jsSource.indexOf("\n  function readCoverLayout(value) {", start);
  assert.ok(start >= 0 && end > start, "adaptive row helpers must exist in app.js");
  const context = {};
  vm.createContext(context);
  vm.runInContext(
    `${jsSource.slice(start, end)}
globalThis.libraryCoverOrientation = libraryCoverOrientation;
globalThis.currentLibCols = currentLibCols;
globalThis.renderAdaptiveLibraryRows = renderAdaptiveLibraryRows;`,
    context
  );
  return context;
}

test("libraryCoverOrientation classifies xiaohongshu as portrait and others as landscape", () => {
  const { libraryCoverOrientation } = loadAdaptiveHelpers();
  assert.equal(libraryCoverOrientation("xiaohongshu"), "portrait");
  assert.equal(libraryCoverOrientation("XiaoHongShu"), "portrait");
  assert.equal(libraryCoverOrientation("bilibili"), "landscape");
  assert.equal(libraryCoverOrientation("youtube"), "landscape");
  assert.equal(libraryCoverOrientation("local"), "landscape");
  assert.equal(libraryCoverOrientation(""), "landscape");
  assert.equal(libraryCoverOrientation(null), "landscape");
});

test("renderAdaptiveLibraryRows separates pure rows and applies equal-area tracks to mixed rows", () => {
  const { renderAdaptiveLibraryRows } = loadAdaptiveHelpers();
  const makeItems = (orientations) =>
    orientations.map((orientation, idx) => ({
      orientation,
      html: `<article class="tile tile--${orientation}" data-idx="${idx}"></article>`,
    }));

  // 1) Pure portrait (5 + 0)
  const purePortraitHtml = renderAdaptiveLibraryRows(
    makeItems(["portrait", "portrait", "portrait", "portrait", "portrait"]),
    5
  );
  assert.match(purePortraitHtml, /^<div class="lib-cards-row lib-cards-row--pure-portrait">/);
  assert.doesNotMatch(purePortraitHtml, /grid-template-columns/);

  // 2) Pure landscape (0 + 5)
  const pureLandscapeHtml = renderAdaptiveLibraryRows(
    makeItems(["landscape", "landscape", "landscape", "landscape", "landscape"]),
    5
  );
  assert.match(pureLandscapeHtml, /^<div class="lib-cards-row lib-cards-row--pure-landscape">/);
  assert.doesNotMatch(pureLandscapeHtml, /grid-template-columns/);

  // 3) Mixed 4 + 1 (<= 40% landscape -> 20px gap)
  const mixed41 = renderAdaptiveLibraryRows(
    makeItems(["portrait", "portrait", "portrait", "portrait", "landscape"]),
    5
  );
  assert.match(
    mixed41,
    /<div class="lib-cards-row lib-cards-row--mixed" style="grid-template-columns:minmax\(0, 1fr\) minmax\(0, 1fr\) minmax\(0, 1fr\) minmax\(0, 1fr\) minmax\(0, 1\.25fr\);--lib-row-gap:20px">/
  );

  // 4) Mixed 3 + 2 (<= 40% landscape -> 20px gap)
  const mixed32 = renderAdaptiveLibraryRows(
    makeItems(["portrait", "portrait", "portrait", "landscape", "landscape"]),
    5
  );
  assert.match(
    mixed32,
    /grid-template-columns:minmax\(0, 1fr\) minmax\(0, 1fr\) minmax\(0, 1fr\) minmax\(0, 1\.25fr\) minmax\(0, 1\.25fr\);--lib-row-gap:20px/
  );

  // 5) Mixed 2 + 3 (> 40% landscape -> 16px gap)
  const mixed23 = renderAdaptiveLibraryRows(
    makeItems(["portrait", "portrait", "landscape", "landscape", "landscape"]),
    5
  );
  assert.match(
    mixed23,
    /grid-template-columns:minmax\(0, 1fr\) minmax\(0, 1fr\) minmax\(0, 1\.25fr\) minmax\(0, 1\.25fr\) minmax\(0, 1\.25fr\);--lib-row-gap:16px/
  );

  // 6) Mixed 1 + 4 (> 40% landscape -> 16px gap)
  const mixed14 = renderAdaptiveLibraryRows(
    makeItems(["portrait", "landscape", "landscape", "landscape", "landscape"]),
    5
  );
  assert.match(
    mixed14,
    /grid-template-columns:minmax\(0, 1fr\) minmax\(0, 1\.25fr\) minmax\(0, 1\.25fr\) minmax\(0, 1\.25fr\) minmax\(0, 1\.25fr\);--lib-row-gap:16px/
  );

  // 7) Partial mixed last row (1 portrait + 1 landscape in 5-col grid) pads remaining tracks
  const partialMixed = renderAdaptiveLibraryRows(makeItems(["portrait", "landscape"]), 5);
  assert.match(
    partialMixed,
    /grid-template-columns:minmax\(0, 1fr\) minmax\(0, 1\.25fr\) minmax\(0, 1\.125fr\) minmax\(0, 1\.125fr\) minmax\(0, 1\.125fr\);--lib-row-gap:20px/
  );
});

test("style.css defines adaptive cover aspect ratios and preserves --lib-cols contract", () => {
  assert.ok(cssSource.includes("--lib-cols: 5;"));
  assert.ok(cssSource.includes("repeat(var(--lib-cols), minmax(0, 1fr))"));
  assert.ok(cssSource.includes("max-width: 1180px;"));
  assert.ok(cssSource.includes("row-gap: 18px;"));
  assert.ok(cssSource.includes("column-gap: var(--lib-row-gap, 32px);"));
  assert.ok(cssSource.includes("#lib-grid.is-adaptive-rows .lib-cards-row--pure-portrait"));
  assert.ok(cssSource.includes("aspect-ratio: 4 / 5;"));
  assert.ok(cssSource.includes("#lib-grid.is-adaptive-rows .lib-cards-row--pure-landscape"));
  assert.ok(cssSource.includes("aspect-ratio: 3 / 2;"));
  assert.ok(cssSource.includes("aspect-ratio: 4 / 3;"));
  assert.ok(cssSource.includes("margin-top: 12.5%;"));
});
