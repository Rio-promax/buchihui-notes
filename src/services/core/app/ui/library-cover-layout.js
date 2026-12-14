const LibraryCoverLayout = (() => {
  const MIN_CARD_WIDTH = 96;

  function clampRatio(ratio, min, max) {
    return Math.min(max, Math.max(min, ratio));
  }

  function measureMasonry(ratios, width, target, gap, measuredTextHeights) {
    const rowGap = 24;
    const columnCount = Math.max(1, Math.round((width + gap) / (target + gap)));
    const columnWidth = (width + gap) / columnCount - gap;
    const columnTops = Array(columnCount).fill(0);
    const items = ratios.map((ratio, index) => {
      const y = Math.min(...columnTops);
      const column = columnTops.indexOf(y);
      const height = columnWidth / clampRatio(ratio, 0.75, 1.85);
      const textHeight = measuredTextHeights[index] ?? 0;
      columnTops[column] += height + textHeight + rowGap;
      return { x: column * (columnWidth + gap), y, width: columnWidth, height, textHeight };
    });
    return { items, height: Math.max(...columnTops) - rowGap };
  }

  function measureJustified(ratios, width, target, gap, measuredTextHeights) {
    const rowGap = 26;
    const effectiveRatios = ratios.map(ratio => clampRatio(ratio, 0.78, 1.32));
    const items = [];
    let y = 0;

    for (let start = 0; start < effectiveRatios.length;) {
      let end = start + 1;
      let sum = effectiveRatios[start];
      let minRatio = sum;
      let filledHeight = width / sum;
      while (end < effectiveRatios.length) {
        const nextRatio = effectiveRatios[end];
        const nextMinRatio = Math.min(minRatio, nextRatio);
        const nextHeight = (width - (end - start) * gap) / (sum + nextRatio);
        if (nextHeight * nextMinRatio < MIN_CARD_WIDTH) break;
        if (Math.abs(nextHeight - target) > Math.abs(filledHeight - target)) break;
        filledHeight = nextHeight;
        minRatio = nextMinRatio;
        sum += nextRatio;
        end += 1;
      }

      const height = Math.min(filledHeight, target * (end === effectiveRatios.length ? 1 : 1.28));
      let textHeight = 0;
      for (let index = start; index < end; index += 1) {
        textHeight = Math.max(textHeight, measuredTextHeights[index] ?? 0);
      }
      let x = 0;
      for (let index = start; index < end; index += 1) {
        const cardWidth = height * effectiveRatios[index];
        items.push({ x, y, width: cardWidth, height, textHeight });
        x += cardWidth + gap;
      }
      y += height + textHeight + rowGap;
      start = end;
    }
    return { items, height: y - rowGap };
  }

  function measure(layout, ratios, width, target, measuredTextHeights = []) {
    if (width <= 0 || !ratios.length) return { items: [], height: 0 };
    const gap = width < 600 ? 12 : 20;
    return layout === "masonry"
      ? measureMasonry(ratios, width, target, gap, measuredTextHeights)
      : measureJustified(ratios, width, target, gap, measuredTextHeights);
  }

  function sizeTier(width, height) {
    const size = Math.min(width, 1.45 * height);
    if (size >= 205) return "full";
    if (size >= 146) return "compact";
    if (size >= 96) return "title";
    return "cover";
  }

  function fitsCover(width, height, naturalRatio) {
    return Math.abs((width / height) / naturalRatio - 1) < 0.115;
  }

  return { measure, sizeTier, fitsCover };
})();
