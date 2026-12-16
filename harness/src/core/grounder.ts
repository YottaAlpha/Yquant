// harness/src/core/grounder.ts
// Copyright 2026 YottaAlpha
// Licensed under the Apache License, Version 2.0

/**
 * Programmatic Citation Grounding Verifier.
 *
 * Cross-checks numeric claims and failed-check citations in CriticCoach output
 * directly against the deterministic Python DiagnosticReport JSON so hallucinated
 * backtest statistics are caught before reaching the user.
 */

import type { DiagnosticReport } from "../bridge/schemas.js";

export interface CitedMetrics {
  total_return_pct?: number;
  benchmark_return_pct?: number;
  sharpe_ratio?: number;
  max_drawdown_pct?: number;
  total_trades?: number;
  fee_drag_pct?: number;
}

export interface GroundableCritique {
  verdict: "PASS" | "REVISE" | "REJECT";
  cited_metrics: CitedMetrics;
  acknowledged_failed_checks: string[];
}

export interface GroundingResult {
  grounded: boolean;
  mismatches: string[];
}

export function verifyCritiqueGrounding(
  critique: GroundableCritique,
  report: DiagnosticReport
): GroundingResult {
  const mismatches: string[] = [];
  const actual = report.metrics;
  const cited = critique.cited_metrics;

  const checkFloat = (
    field: keyof CitedMetrics,
    actualVal: number,
    tolerance: number,
    label: string
  ) => {
    const claimed = cited[field];
    if (claimed === undefined) return;
    if (Math.abs(claimed - actualVal) > tolerance) {
      mismatches.push(
        `${label}: critic cited ${claimed}, deterministic engine reported ${actualVal.toFixed(2)} (tol +-${tolerance}).`
      );
    }
  };

  checkFloat("total_return_pct", actual.total_return_pct, 0.3, "total_return_pct");
  checkFloat("benchmark_return_pct", actual.benchmark_return_pct, 0.3, "benchmark_return_pct");
  checkFloat("sharpe_ratio", actual.sharpe_ratio, 0.06, "sharpe_ratio");
  checkFloat("max_drawdown_pct", actual.max_drawdown_pct, 0.3, "max_drawdown_pct");
  checkFloat("fee_drag_pct", actual.fee_drag_pct, 0.25, "fee_drag_pct");

  if (cited.total_trades !== undefined && Math.round(cited.total_trades) !== actual.total_trades) {
    mismatches.push(
      `total_trades: critic cited ${cited.total_trades}, deterministic engine reported ${actual.total_trades}.`
    );
  }

  // Every FAIL pitfall check in the deterministic report must be acknowledged,
  // and a strategy with a FAIL look-ahead check must NEVER receive verdict PASS.
  const actualFails = report.checks.filter((c) => c.severity === "fail").map((c) => c.check_name);
  const ackSet = new Set(critique.acknowledged_failed_checks.map((s) => s.trim().toLowerCase()));
  for (const failedName of actualFails) {
    if (!ackSet.has(failedName.toLowerCase())) {
      mismatches.push(
        `Missing acknowledgment of failed pitfall check '${failedName}' from DiagnosticReport.`
      );
    }
  }

  if (actualFails.includes("prefix_invariance_lookahead") && critique.verdict === "PASS") {
    mismatches.push(
      "Policy violation: cannot issue verdict 'PASS' when 'prefix_invariance_lookahead' FAILED."
    );
  }

  if (actualFails.length > 0 && critique.verdict === "PASS") {
    mismatches.push(
      `Policy violation: cannot issue verdict 'PASS' while ${actualFails.length} pitfall checks FAILED (${actualFails.join(", ")}).`
    );
  }

  return {
    grounded: mismatches.length === 0,
    mismatches,
  };
}
