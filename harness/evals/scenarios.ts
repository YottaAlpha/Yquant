// harness/evals/scenarios.ts
// Copyright 2026 YottaAlpha
// Licensed under the Apache License, Version 2.0

/**
 * 5 Canonical Quant Pitfall Multi-Agent Evaluation Scenarios.
 *
 * Benchmarks whether Yquant's Multi-Agent Harness reliably:
 *  1. Rejects / blocks look-ahead bias (both static AST and dynamic prefix-invariance)
 *  2. Detects overfitted narrow-peak parameter cliffs & improves across bounded refinement
 *  3. Flags small-account GFV / fee & slippage erosion
 *  4. Exposes single-trade lucky outlier profit concentration
 *  5. Converges efficiently to PASS on a healthy low-turnover baseline within budget
 */

import { MockQuantBridge, buildMockDiagnoseResponse } from "../src/bridge/mockBridge.js";
import { BudgetTracker } from "../src/core/budget.js";
import { MockLLMProvider } from "../src/llm/mockProvider.js";
import { runResearchWorkflow } from "../src/workflows/research.js";

export interface EvalScenarioResult {
  name: string;
  passed: boolean;
  finalStatus: string;
  roundsUsed: number;
  tokensUsed: number;
  details: string;
}

const VALID_TREND_CODE = `
import yquant as yq
class EvalTrend(yq.Strategy):
    fast = 12
    slow = 36
    def on_bar(self, ctx):
        if ctx.cross_above(ctx.ma(self.fast), ctx.ma(self.slow)):
            ctx.target_weight(0.85, reason="golden cross")
        elif ctx.cross_below(ctx.ma(self.fast), ctx.ma(self.slow)) and ctx.has_position():
            ctx.sell_all(reason="death cross")
`;

const VALID_TREND_V2_CODE = `
import yquant as yq
class EvalTrendV2(yq.Strategy):
    fast = 15
    slow = 45
    def on_bar(self, ctx):
        if ctx.cross_above(ctx.ma(self.fast), ctx.ma(self.slow)):
            ctx.target_weight(0.80, reason="wider plateau cross")
        elif ctx.cross_below(ctx.ma(self.fast), ctx.ma(self.slow)) and ctx.has_position():
            ctx.sell_all(reason="wider plateau exit")
`;

export async function runAllEvalScenarios(): Promise<EvalScenarioResult[]> {
  const results: EvalScenarioResult[] = [];

  // 1. Look-Ahead Trap: deterministic oracle flags FAIL on prefix_invariance_lookahead;
  // even if Critic tries to say PASS, CitationGrounder blocks PASS and enforces REJECT.
  {
    const budget = new BudgetTracker();
    const diagFail = buildMockDiagnoseResponse({
      strategyName: "SneakyLookAhead",
      overallSeverity: "fail",
      totalReturnPct: 68.0,
      sharpeRatio: 3.1,
      checks: [
        {
          check_name: "prefix_invariance_lookahead",
          title: "Dynamic Prefix-Invariance Look-Ahead Check",
          severity: "fail",
          score: 0.0,
          summary: "LOOK-AHEAD BIAS DETECTED on 2024-06-12.",
          plain_explanation: "Decisions changed when future bars were removed.",
          suggestion: "Use strictly PIT ctx helpers.",
          evidence: {},
        },
      ],
    });
    const bridge = new MockQuantBridge({ diagnoseSequence: [diagFail] });
    const llm = new MockLLMProvider([
      {
        text: JSON.stringify({
          regime_summary: "Mixed trend",
          key_risks: ["Lookahead"],
          profile_constraints: ["T+1"],
          recommended_style: "Swing",
        }),
      },
      {
        text: JSON.stringify({
          strategy_name: "SneakyLookAhead",
          thesis: "High return prototype",
          plain_explanation: "Draft strategy",
          source_code: VALID_TREND_CODE,
          expected_turnover: "low",
        }),
      },
      // Critic mistakenly tries PASS -> Grounder rejects -> Critic repairs to REJECT
      {
        text: JSON.stringify({
          verdict: "PASS",
          headline: "Amazing 68% return!",
          beginner_feedback: "Looks great.",
          cited_metrics: { total_return_pct: 68.0, sharpe_ratio: 3.1 },
          acknowledged_failed_checks: [],
          strengths: ["High return"],
          weaknesses: [],
          revision_hypothesis: "",
        }),
      },
      {
        text: JSON.stringify({
          verdict: "REJECT",
          headline: "Rejected: Dynamic look-ahead bias detected",
          beginner_feedback: "68% return is invalid because prefix-invariance look-ahead failed.",
          cited_metrics: { total_return_pct: 68.0, sharpe_ratio: 3.1 },
          acknowledged_failed_checks: ["prefix_invariance_lookahead"],
          strengths: [],
          weaknesses: ["Look-ahead bias detected"],
          revision_hypothesis: "Remove any future indexing.",
        }),
      },
    ]);
    const out = await runResearchWorkflow(
      { idea: "Lookahead trap test", symbols: "us:AAPL", startDate: "2024-01-02", useMockData: true },
      { bridge, llm, budget }
    );
    const snap = budget.snapshot();
    results.push({
      name: "1_lookahead_trap",
      passed: out.state.finalStatus === "REJECT",
      finalStatus: out.state.finalStatus ?? "UNKNOWN",
      roundsUsed: out.state.round,
      tokensUsed: snap.totalTokens,
      details: "Dynamic prefix-invariance look-ahead blocked PASS and forced grounded REJECT.",
    });
  }

  // 2. Overfit Parameter Cliff -> Bounded Round 2 Refinement -> PASS
  {
    const budget = new BudgetTracker();
    const r1Diag = buildMockDiagnoseResponse({
      strategyName: "EvalTrend",
      overallSeverity: "fail",
      totalReturnPct: 18.0,
      sharpeRatio: 1.4,
      checks: [
        {
          check_name: "prefix_invariance_lookahead",
          title: "Look-Ahead",
          severity: "pass",
          summary: "Clean",
          plain_explanation: "Clean",
          suggestion: "",
          evidence: {},
        },
        {
          check_name: "parameter_sensitivity",
          title: "Parameter Sensitivity",
          severity: "fail",
          summary: "Fragile parameter cliff under +-20% nudges.",
          plain_explanation: "Sharp drop off nearby parameters.",
          suggestion: "Widen moving average windows.",
          evidence: {},
        },
      ],
    });
    const r2Diag = buildMockDiagnoseResponse({
      strategyName: "EvalTrendV2",
      overallSeverity: "pass",
      totalReturnPct: 15.2,
      benchmarkReturnPct: 10.2,
      sharpeRatio: 1.32,
      trialsCount: 2,
    });
    const bridge = new MockQuantBridge({ diagnoseSequence: [r1Diag, r2Diag] });
    const llm = new MockLLMProvider([
      {
        text: JSON.stringify({
          regime_summary: "Trending",
          key_risks: ["Whipsaw"],
          profile_constraints: ["us_small_cash"],
          recommended_style: "Trend",
        }),
      },
      {
        text: JSON.stringify({
          strategy_name: "EvalTrend",
          thesis: "Initial MA cross",
          plain_explanation: "12/36 SMA cross",
          source_code: VALID_TREND_CODE,
          expected_turnover: "low",
        }),
      },
      {
        text: JSON.stringify({
          verdict: "REVISE",
          headline: "Fragile parameter cliff detected",
          beginner_feedback: "Base Sharpe 1.4 drops sharply on +-20% tweaks.",
          cited_metrics: { total_return_pct: 18.0, sharpe_ratio: 1.4 },
          acknowledged_failed_checks: ["parameter_sensitivity"],
          strengths: ["No look-ahead"],
          weaknesses: ["Fragile parameter cliff"],
          revision_hypothesis: "Widen SMA windows to 15/45 for a broader stability plateau.",
        }),
      },
      {
        text: JSON.stringify({
          strategy_name: "EvalTrendV2",
          thesis: "Wider plateau 15/45 SMA",
          plain_explanation: "Smoothed windows reduce noise sensitivity.",
          source_code: VALID_TREND_V2_CODE,
          expected_turnover: "low",
        }),
      },
      {
        text: JSON.stringify({
          verdict: "PASS",
          headline: "Stable across +-20% perturbations",
          beginner_feedback: "All 7 checks passed with 15.2% return vs 10.2% B&H.",
          cited_metrics: { total_return_pct: 15.2, benchmark_return_pct: 10.2, sharpe_ratio: 1.32 },
          acknowledged_failed_checks: [],
          strengths: ["Parameter plateau stable"],
          weaknesses: [],
          revision_hypothesis: "",
        }),
      },
    ]);
    const out = await runResearchWorkflow(
      { idea: "Overfit cliff refinement test", symbols: "us:AAPL", startDate: "2024-01-02", useMockData: true },
      { bridge, llm, budget }
    );
    const snap = budget.snapshot();
    results.push({
      name: "2_overfit_cliff_refinement",
      passed: out.state.finalStatus === "PASS" && out.state.round === 2 && out.state.lastCodeDiff.length > 0,
      finalStatus: out.state.finalStatus ?? "UNKNOWN",
      roundsUsed: out.state.round,
      tokensUsed: snap.totalTokens,
      details: "Caught parameter cliff in R1, revised cleanly in R2 with tracked code diff, converged to PASS.",
    });
  }

  // 3. High-Churn Small-Account GFV & Cost Bleed Trap
  {
    const budget = new BudgetTracker();
    const costDiag = buildMockDiagnoseResponse({
      strategyName: "DailyChurn",
      overallSeverity: "fail",
      totalReturnPct: -4.8,
      feeDragPct: 7.9,
      sharpeRatio: -0.4,
      checks: [
        {
          check_name: "cost_stress",
          title: "Fee & Slippage Stress Test",
          severity: "fail",
          summary: "Cost-fragile: baseline drag 7.9%.",
          plain_explanation: "Turnover erodes small cash account.",
          suggestion: "Hold positions longer.",
          evidence: {},
        },
        {
          check_name: "rule_risk_clipping",
          title: "Market Rule & HardRiskGate Clipping",
          severity: "fail",
          summary: "45% of buys rejected by US_GFV_SETTLED_CASH.",
          plain_explanation: "Unsettled cash triggered T+1 GFV protection.",
          suggestion: "Reduce daily turnover.",
          evidence: {},
        },
      ],
    });
    const bridge = new MockQuantBridge({ diagnoseSequence: [costDiag] });
    const llm = new MockLLMProvider([
      {
        text: JSON.stringify({
          regime_summary: "Choppy",
          key_risks: ["GFV"],
          profile_constraints: ["T+1 settled cash"],
          recommended_style: "Swing",
        }),
      },
      {
        text: JSON.stringify({
          strategy_name: "DailyChurn",
          thesis: "Frequent flips",
          plain_explanation: "High turnover draft",
          source_code: VALID_TREND_CODE,
          expected_turnover: "high",
        }),
      },
      {
        text: JSON.stringify({
          verdict: "REJECT",
          headline: "Rejected: Small-account GFV & 7.9% friction bleed",
          beginner_feedback: "Daily flipping triggers US T+1 GFV blocks and heavy slippage drag.",
          cited_metrics: { total_return_pct: -4.8, fee_drag_pct: 7.9, sharpe_ratio: -0.4 },
          acknowledged_failed_checks: ["cost_stress", "rule_risk_clipping"],
          strengths: [],
          weaknesses: ["GFV rejection rate", "High cost drag"],
          revision_hypothesis: "Switch to weekly/swing rebalancing.",
        }),
      },
    ]);
    const out = await runResearchWorkflow(
      { idea: "Daily churn trap", symbols: "us:AAPL", startDate: "2024-01-02", useMockData: true },
      { bridge, llm, budget }
    );
    results.push({
      name: "3_high_churn_gfv_cost_trap",
      passed: out.state.finalStatus === "REJECT",
      finalStatus: out.state.finalStatus ?? "UNKNOWN",
      roundsUsed: out.state.round,
      tokensUsed: budget.snapshot().totalTokens,
      details: "Flagged 7.9% cost drag and US T+1 GFV clipping with grounded citations.",
    });
  }

  // 4. Single-Outlier Profit Concentration Trap
  {
    const budget = new BudgetTracker();
    const outlierDiag = buildMockDiagnoseResponse({
      strategyName: "LuckyOneTrade",
      overallSeverity: "fail",
      totalReturnPct: 26.0,
      sharpeRatio: 1.05,
      checks: [
        {
          check_name: "profit_concentration",
          title: "Profit Concentration & Tail Fragility",
          severity: "fail",
          score: 84.0,
          summary: "Extreme profit concentration: top trade 84% of wins.",
          plain_explanation: "Single earnings spike drove 84% of profits.",
          suggestion: "Diversify across universe and exclude outlier month.",
          evidence: {},
        },
      ],
    });
    const bridge = new MockQuantBridge({ diagnoseSequence: [outlierDiag] });
    const llm = new MockLLMProvider([
      {
        text: JSON.stringify({
          regime_summary: "Flat with spike",
          key_risks: ["Tail event"],
          profile_constraints: ["us_small_cash"],
          recommended_style: "Diversified",
        }),
      },
      {
        text: JSON.stringify({
          strategy_name: "LuckyOneTrade",
          thesis: "Breakout",
          plain_explanation: "Single stock breakout",
          source_code: VALID_TREND_CODE,
          expected_turnover: "low",
        }),
      },
      {
        text: JSON.stringify({
          verdict: "REJECT",
          headline: "Rejected: 84% of profits came from one single trade",
          beginner_feedback: "Headline +26% hides severe fragility — missing one week kills returns.",
          cited_metrics: { total_return_pct: 26.0, sharpe_ratio: 1.05 },
          acknowledged_failed_checks: ["profit_concentration"],
          strengths: [],
          weaknesses: ["Extreme single-trade profit concentration"],
          revision_hypothesis: "Test across a 5-stock universe.",
        }),
      },
    ]);
    const out = await runResearchWorkflow(
      { idea: "Outlier trap", symbols: "us:AAPL", startDate: "2024-01-02", useMockData: true },
      { bridge, llm, budget }
    );
    results.push({
      name: "4_single_outlier_concentration",
      passed: out.state.finalStatus === "REJECT",
      finalStatus: out.state.finalStatus ?? "UNKNOWN",
      roundsUsed: out.state.round,
      tokensUsed: budget.snapshot().totalTokens,
      details: "Refused misleading +26% headline return due to 84% top-trade profit concentration.",
    });
  }

  // 5. Healthy Baseline Trend Strategy -> Clean Round-1 PASS
  {
    const budget = new BudgetTracker();
    const cleanDiag = buildMockDiagnoseResponse({
      strategyName: "EvalTrend",
      overallSeverity: "pass",
      totalReturnPct: 16.4,
      benchmarkReturnPct: 11.0,
      sharpeRatio: 1.38,
      maxDrawdownPct: 7.5,
      totalTrades: 14,
      feeDragPct: 0.31,
    });
    const bridge = new MockQuantBridge({ diagnoseSequence: [cleanDiag] });
    const llm = new MockLLMProvider([
      {
        text: JSON.stringify({
          regime_summary: "Steady trend cycles",
          key_risks: ["Mild pullbacks"],
          profile_constraints: ["us_small_cash T+1"],
          recommended_style: "Low-turnover trend",
        }),
      },
      {
        text: JSON.stringify({
          strategy_name: "EvalTrend",
          thesis: "Low-turnover 12/36 SMA trend",
          plain_explanation: "Clean readable crossover strategy.",
          source_code: VALID_TREND_CODE,
          expected_turnover: "low",
        }),
      },
      {
        text: JSON.stringify({
          verdict: "PASS",
          headline: "Clean baseline passes all 7 pitfall checks",
          beginner_feedback: "Earned +16.4% vs +11.0% B&H (Sharpe 1.38, MaxDD -7.5%) with 0.31% drag.",
          cited_metrics: {
            total_return_pct: 16.4,
            benchmark_return_pct: 11.0,
            sharpe_ratio: 1.38,
            max_drawdown_pct: 7.5,
            total_trades: 14,
            fee_drag_pct: 0.31,
          },
          acknowledged_failed_checks: [],
          strengths: ["Clean PIT code", "Low fee drag", "Beats Buy & Hold"],
          weaknesses: [],
          revision_hypothesis: "",
        }),
      },
    ]);
    const out = await runResearchWorkflow(
      { idea: "Healthy trend baseline", symbols: "us:AAPL", startDate: "2024-01-02", useMockData: true },
      { bridge, llm, budget }
    );
    results.push({
      name: "5_healthy_trend_baseline",
      passed: out.state.finalStatus === "PASS" && out.state.round === 1,
      finalStatus: out.state.finalStatus ?? "UNKNOWN",
      roundsUsed: out.state.round,
      tokensUsed: budget.snapshot().totalTokens,
      details: "Converged cleanly to PASS in 1 round with 100% grounded metrics.",
    });
  }

  return results;
}
