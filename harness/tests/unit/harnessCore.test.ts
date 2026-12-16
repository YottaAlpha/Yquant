// harness/tests/unit/harnessCore.test.ts
// Copyright 2026 YottaAlpha
// Licensed under the Apache License, Version 2.0

import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { MockQuantBridge, buildMockDiagnoseResponse } from "../../src/bridge/mockBridge.js";
import {
  type AgentRole,
  BudgetExceededError,
  BudgetTracker,
  ScopedToolExecutor,
  SessionStore,
  StagnationDetector,
  ToolPolicyViolationError,
  assertToolAllowed,
  verifyCritiqueGrounding,
} from "../../src/core/index.js";
import { MockLLMProvider } from "../../src/llm/mockProvider.js";
import { runResearchWorkflow } from "../../src/workflows/research.js";

const CLEAN_CODE = `
import yquant as yq

class CleanTrend(yq.Strategy):
    fast = 10
    slow = 30
    def on_bar(self, ctx):
        if ctx.cross_above(ctx.ma(self.fast), ctx.ma(self.slow)):
            ctx.target_weight(0.85, reason="golden cross")
        elif ctx.cross_below(ctx.ma(self.fast), ctx.ma(self.slow)) and ctx.has_position():
            ctx.sell_all(reason="death cross")
`;

const UNSAFE_LOOKAHEAD_CODE = `
import yquant as yq

class BadPeek(yq.Strategy):
    def on_bar(self, ctx):
        _ = ctx.history()["close"].shift(-1)
`;

describe("Tool Policy (Human-Only HITL Isolation)", () => {
  it("blocks paper_approve for every LLM agent role and allows only human_operator", async () => {
    const nonHumanRoles: AgentRole[] = [
      "context_analyst",
      "strategy_architect",
      "critic_coach",
      "paper_operator",
    ];
    for (const role of nonHumanRoles) {
      expect(() => assertToolAllowed(role, "paper_approve")).toThrow(ToolPolicyViolationError);
    }
    expect(() => assertToolAllowed("human_operator", "paper_approve")).not.toThrow();

    const bridge = new MockQuantBridge();
    const exec = new ScopedToolExecutor(bridge);
    await expect(exec.invoke("paper_operator", "paper_approve", { approval_id: "apr_1" })).rejects.toThrow(
      ToolPolicyViolationError
    );
    const ok = await exec.invoke("human_operator", "paper_approve", { approval_id: "apr_1" });
    expect(ok).toBeTruthy();
  });
});

describe("BudgetTracker, StagnationDetector & CitationGrounder", () => {
  it("enforces hard token and LLM call limits", () => {
    const budget = new BudgetTracker({ maxTokens: 500, maxLlmCalls: 2 });
    budget.recordLLMUsage({
      promptTokens: 200,
      completionTokens: 100,
      totalTokens: 300,
      estimatedCostUsd: 0.001,
    });
    expect(() =>
      budget.recordLLMUsage({
        promptTokens: 200,
        completionTokens: 100,
        totalTokens: 300,
        estimatedCostUsd: 0.001,
      })
    ).toThrow(BudgetExceededError);
  });

  it("flags duplicate strategy code as stagnant", () => {
    const stag = new StagnationDetector();
    const hash = StagnationDetector.hashCode(CLEAN_CODE);
    expect(stag.record({ round: 1, codeHash: hash, failCount: 1, warnCount: 0, sharpeRatio: 0.3 }).stagnant).toBe(
      false
    );
    const second = stag.record({ round: 2, codeHash: hash, failCount: 1, warnCount: 0, sharpeRatio: 0.3 });
    expect(second.stagnant).toBe(true);
  });

  it("catches hallucinated numbers and forbidden PASS on failed pitfall reports", () => {
    const diag = buildMockDiagnoseResponse({
      totalReturnPct: 12.0,
      sharpeRatio: 1.1,
      totalTrades: 14,
      checks: [
        {
          check_name: "prefix_invariance_lookahead",
          title: "Look-Ahead",
          severity: "fail",
          score: 0,
          summary: "Look-ahead bias detected",
          plain_explanation: "Cheated",
          suggestion: "Fix",
          evidence: {},
        },
      ],
    });
    const badCheck = verifyCritiqueGrounding(
      {
        verdict: "PASS",
        cited_metrics: { total_return_pct: 45.0, sharpe_ratio: 3.2, total_trades: 99 },
        acknowledged_failed_checks: [],
      },
      diag.report
    );
    expect(badCheck.grounded).toBe(false);
    expect(badCheck.mismatches.length).toBeGreaterThanOrEqual(4);
  });
});

describe("Multi-Agent Research Graph (AST Repair, Grounding Repair & Checkpointing)", () => {
  it("repairs unsafe code via AST gate, repairs hallucinated critique, and checkpoints to JSONL", async () => {
    const tmpSessions = fs.mkdtempSync(path.join(os.tmpdir(), "yquant-sess-"));
    try {
      const store = new SessionStore(tmpSessions);
      const bridge = new MockQuantBridge({
        diagnoseSequence: [
          buildMockDiagnoseResponse({
            strategyName: "CleanTrend",
            totalReturnPct: 14.5,
            benchmarkReturnPct: 10.2,
            sharpeRatio: 1.25,
            maxDrawdownPct: 8.4,
            totalTrades: 16,
            feeDragPct: 0.42,
          }),
        ],
      });

      const llm = new MockLLMProvider([
        // 1. Context Analyst
        {
          text: JSON.stringify({
            regime_summary: "Uptrend with moderate volatility (22.5%).",
            key_risks: ["Earnings gap risk"],
            profile_constraints: ["T+1 settled cash GFV guard"],
            recommended_style: "Low-turnover swing trend following",
          }),
        },
        // 2. Architect Attempt 1 -> intentionally unsafe look-ahead!
        {
          text: JSON.stringify({
            strategy_name: "BadPeek",
            thesis: "Draft with accidental look-ahead.",
            plain_explanation: "Uses shift(-1).",
            source_code: UNSAFE_LOOKAHEAD_CODE,
            expected_turnover: "low",
          }),
        },
        // 3. Architect Attempt 2 (AST repair) -> clean PIT-safe code!
        {
          text: JSON.stringify({
            strategy_name: "CleanTrend",
            thesis: "Dual SMA crossover using PIT-safe ctx.ma().",
            plain_explanation: "Buys when 10d MA crosses above 30d MA.",
            source_code: CLEAN_CODE,
            expected_turnover: "low",
          }),
        },
        // 4. Critic Attempt 1 -> hallucinates total_return_pct = 99% -> caught by CitationGrounder!
        {
          text: JSON.stringify({
            verdict: "PASS",
            headline: "Inflated numbers",
            beginner_feedback: "Claimed 99% return.",
            cited_metrics: { total_return_pct: 99.0, sharpe_ratio: 1.25, total_trades: 16 },
            acknowledged_failed_checks: [],
            strengths: ["Clean trend"],
            weaknesses: [],
            revision_hypothesis: "",
          }),
        },
        // 5. Critic Attempt 2 (grounding repair) -> exact grounded numbers!
        {
          text: JSON.stringify({
            verdict: "PASS",
            headline: "Clean trend strategy passes all 7 checks",
            beginner_feedback: "Beat Buy & Hold (14.5% vs 10.2%) with low 0.42% fee drag.",
            cited_metrics: {
              total_return_pct: 14.5,
              benchmark_return_pct: 10.2,
              sharpe_ratio: 1.25,
              max_drawdown_pct: 8.4,
              total_trades: 16,
              fee_drag_pct: 0.42,
            },
            acknowledged_failed_checks: [],
            strengths: ["All 7 pitfall checks passed"],
            weaknesses: [],
            revision_hypothesis: "",
          }),
        },
      ]);

      const outcome = await runResearchWorkflow(
        {
          idea: "Build a simple moving average trend strategy for AAPL",
          symbols: "us:AAPL",
          startDate: "2024-01-02",
          endDate: "2025-06-30",
          profile: "us_small_cash",
          useMockData: true,
        },
        { bridge, llm, sessionStore: store }
      );

      expect(outcome.status).toBe("completed");
      expect(outcome.state.finalStatus).toBe("PASS");
      expect(outcome.state.currentDraft?.strategy_name).toBe("CleanTrend");
      expect(llm.requests.length).toBe(5);

      const checkpoint = store.loadLatestCheckpoint(outcome.sessionId);
      expect(checkpoint).not.toBeNull();
      const traces = store.readTraces(outcome.sessionId);
      expect(traces.some((t) => t.type === "safety_check")).toBe(true);
      expect(traces.some((t) => t.type === "grounding_check")).toBe(true);
    } finally {
      fs.rmSync(tmpSessions, { recursive: true, force: true });
    }
  });
});
