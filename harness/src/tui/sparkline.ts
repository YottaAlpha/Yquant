// harness/src/tui/sparkline.ts
// Copyright 2026 YottaAlpha
// Licensed under the Apache License, Version 2.0

/**
 * Pure Unicode sparkline renderer for inline terminal equity curves.
 */

const BLOCKS = ["▁", "▂", "▃", "▄", "▅", "▆", "▇", "█"];

export function renderSparkline(values: number[]): string {
  if (values.length === 0) return "";
  const min = Math.min(...values);
  const max = Math.max(...values);
  const span = max - min;
  if (span <= 1e-9) {
    return BLOCKS[3].repeat(values.length);
  }
  return values
    .map((v) => {
      const idx = Math.min(
        BLOCKS.length - 1,
        Math.max(0, Math.round(((v - min) / span) * (BLOCKS.length - 1)))
      );
      return BLOCKS[idx];
    })
    .join("");
}
