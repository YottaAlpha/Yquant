// harness/src/core/compactor.ts
// Copyright 2026 YottaAlpha
// Licensed under the Apache License, Version 2.0

/**
 * Context Compactor & Strategy Line-Diff Utilities.
 *
 * Keeps multi-round agent prompts compact and high-signal without losing
 * deterministic pitfall evidence or previous revision hypotheses.
 */

export interface CompactRoundSummary {
  round: number;
  strategyName: string;
  verdict: string;
  overallSeverity: string;
  totalReturnPct: number;
  sharpeRatio: number;
  maxDrawdownPct: number;
  failedChecks: string[];
  keyTakeaway: string;
}

export function buildCompactedHistory(rounds: CompactRoundSummary[], maxChars = 2400): string {
  if (rounds.length === 0) {
    return "(No prior research rounds yet.)";
  }
  const lines = rounds.map((r) => {
    const fails = r.failedChecks.length > 0 ? r.failedChecks.join(", ") : "none";
    return (
      `Round ${r.round} [${r.strategyName}] -> ${r.verdict} (${r.overallSeverity.toUpperCase()}): ` +
      `Ret=${r.totalReturnPct.toFixed(2)}%, Sharpe=${r.sharpeRatio.toFixed(2)}, ` +
      `MaxDD=-${r.maxDrawdownPct.toFixed(2)}%, Fails=[${fails}]. Note: ${r.keyTakeaway}`
    );
  });
  const combined = lines.join("\n");
  if (combined.length <= maxChars) {
    return combined;
  }
  return `...(older rounds compacted)\n${combined.slice(combined.length - maxChars)}`;
}

/**
 * Compute a compact line-level diff between two strategy code revisions for TUI/trace review.
 */
export function computeSimpleLineDiff(oldCode: string, newCode: string): string[] {
  const oldLines = oldCode.split(/\r?\n/);
  const newLines = newCode.split(/\r?\n/);
  const diff: string[] = [];
  const maxLen = Math.max(oldLines.length, newLines.length);

  for (let i = 0; i < maxLen; i++) {
    const a = oldLines[i];
    const b = newLines[i];
    if (a === b) continue;
    if (a !== undefined) diff.push(`- L${i + 1}: ${a}`);
    if (b !== undefined) diff.push(`+ L${i + 1}: ${b}`);
  }
  return diff;
}
