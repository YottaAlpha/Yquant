// harness/tests/unit/federation.test.ts
// Copyright 2026 YottaAlpha
// Licensed under the Apache License, Version 2.0

import { describe, expect, it } from "vitest";
import {
  FederatedBridge,
  MockQuantBridge,
  MockYquoterBridge,
  buildMockDiagnoseResponse,
} from "../../src/bridge/index.js";
import { ScopedToolExecutor, ToolPolicyViolationError } from "../../src/core/toolPolicy.js";
import { MockLLMProvider } from "../../src/llm/mockProvider.js";
import { runResearchWorkflow } from "../../src/workflows/research.js";

describe("Dual-MCP Federation (Yquoter + Yquant)", () => {
  it("routes stock_* tools to Yquoter and enforces least-privilege role boundaries", async () => {
    const yquant = new MockQuantBridge();
    const yquoter = new MockYquoterBridge();
    const fed = new FederatedBridge(yquant, yquoter);

    const status = await fed.connectAll();
    expect(status.yquant.yquant_version).toBe("0.1.0");
    expect(status.yquoter?.available_sources).toContain("sec_edgar");

    const matches = (await fed.callTool("stock_search", { query: "NVIDIA" })) as Array<{
      code: string;
    }>;
    expect(matches[0].code).toBe("NVDA");

    const scoped = new ScopedToolExecutor(yquant, undefined, yquoter);
    // context_analyst can call read-only Yquoter tools.
    const filings = (await scoped.invoke("context_analyst", "stock_filings", {
      market: "us",
      code: "NVDA",
    })) as Array<{ form_type: string }>;
    expect(filings[0].form_type).toBe("10-Q");

    // strategy_architect cannot call stock_news or paper_approve.
    await expect(
      scoped.invoke("strategy_architect", "stock_news", { market: "us", code: "NVDA" })
    ).rejects.toThrow(ToolPolicyViolationError);
    await expect(
      scoped.invoke("context_analyst", "paper_approve", { approval_id: "apr_1" })
    ).rejects.toThrow(ToolPolicyViolationError);

    await fed.closeAll();
  });

  it("enriches ContextAnalyst with federated Yquoter profile, news, and SEC filings during research", async () => {
    const yquant = new MockQuantBridge({
      diagnoseSequence: [buildMockDiagnoseResponse({ strategyName: "NvdaQualityTrend" })],
    });
    const yquoter = new MockYquoterBridge();
    await yquoter.connect();

    const llm = new MockLLMProvider([
      {
        text: JSON.stringify({
          regime_summary: "Semiconductors uptrend with upcoming product catalyst.",
          key_risks: ["High semiconductor volatility"],
          profile_constraints: ["us_small_cash T+1 GFV"],
          recommended_style: "Low-turnover swing trend",
        }),
      },
      {
        text: JSON.stringify({
          strategy_name: "NvdaQualityTrend",
          thesis: "Trend following with fundamental filter.",
          plain_explanation: "Checks PIT financials and SMA cross.",
          source_code: `
import yquant as yq
class NvdaQualityTrend(yq.Strategy):
    fast = 10
    slow = 30
    def on_bar(self, ctx):
        if ctx.cross_above(ctx.ma(self.fast), ctx.ma(self.slow)):
            ctx.target_weight(0.85, reason="golden cross")
`,
          expected_turnover: "low",
        }),
      },
      {
        text: JSON.stringify({
          verdict: "PASS",
          headline: "Clean federated strategy passes all 7 checks",
          beginner_feedback: "Solid 14.5% return vs 10.2% B&H.",
          cited_metrics: {
            total_return_pct: 14.5,
            benchmark_return_pct: 10.2,
            sharpe_ratio: 1.25,
            max_drawdown_pct: 8.4,
            total_trades: 16,
            fee_drag_pct: 0.42,
          },
          acknowledged_failed_checks: [],
          strengths: ["Grounded in Yquoter filings & profile"],
          weaknesses: [],
          revision_hypothesis: "",
        }),
      },
    ]);

    const outcome = await runResearchWorkflow(
      {
        idea: "Build a swing trend strategy for NVDA",
        symbols: "us:NVDA",
        startDate: "2024-01-02",
        useMockData: true,
      },
      { bridge: yquant, yquoter, llm }
    );

    expect(outcome.state.finalStatus).toBe("PASS");
    expect(outcome.state.yquoterResearchSupplement).toHaveProperty("us:NVDA");
    // Verify the ContextAnalyst LLM prompt actually received federated Yquoter profile/news/filings.
    const analystPrompt = llm.requests[0].messages[0].content;
    expect(analystPrompt).toContain("Semiconductors");
    expect(analystPrompt).toContain("MockWire");
  });

  it("freezes as_of evidence bundle and keeps hashes and LLM prompts identical when future data is appended", async () => {
    const buildLlmResponses = () => [
      {
        text: JSON.stringify({
          regime_summary: "Controlled uptrend as of 2025-06-30.",
          key_risks: ["Volatility"],
          profile_constraints: ["us_small_cash T+1"],
          recommended_style: "Swing trend",
        }),
      },
      {
        text: JSON.stringify({
          strategy_name: "FrozenAsOfTrend",
          thesis: "Simple SMA cross designed strictly on pre-cutoff evidence.",
          plain_explanation: "No future data used.",
          source_code: `
import yquant as yq
class FrozenAsOfTrend(yq.Strategy):
    fast = 10
    slow = 30
    def on_bar(self, ctx):
        if ctx.cross_above(ctx.ma(self.fast), ctx.ma(self.slow)):
            ctx.target_weight(0.8, reason="golden cross")
`,
          expected_turnover: "low",
        }),
      },
      {
        text: JSON.stringify({
          verdict: "PASS",
          headline: "Clean strategy passes all checks",
          beginner_feedback: "Solid 14.5% return vs 10.2% B&H.",
          cited_metrics: {
            total_return_pct: 14.5,
            benchmark_return_pct: 10.2,
            sharpe_ratio: 1.25,
            max_drawdown_pct: 8.4,
            total_trades: 16,
            fee_drag_pct: 0.42,
          },
          acknowledged_failed_checks: [],
          strengths: ["As-of invariant"],
          weaknesses: [],
          revision_hypothesis: "",
        }),
      },
    ];

    class ExtendedFutureYquoterBridge extends MockYquoterBridge {
      override async filings(market: string, code: string) {
        const base = await super.filings(market, code);
        return [
          ...base,
          {
            form_type: "10-Q/A",
            filing_date: "2025-08-10",
            report_date: "2025-03-31",
            title: "FUTURE_RESTATEMENT_LEAK",
          },
          {
            form_type: "8-K",
            title: "UNDATED_FILING_EXCLUDED_IN_STRICT_MODE",
          },
        ];
      }

      override async news(market: string, code: string) {
        const base = await super.news(market, code);
        return [
          ...base,
          {
            published_at: "2025-09-01",
            title: "FUTURE_NEWS_LEAK_AFTER_CUTOFF",
            source: "FutureWire",
          },
          {
            title: "UNDATED_NEWS_EXCLUDED_IN_STRICT_MODE",
            source: "UnknownWire",
          },
        ];
      }
    }

    const yquant1 = new MockQuantBridge({
      diagnoseSequence: [buildMockDiagnoseResponse({ strategyName: "FrozenAsOfTrend" })],
    });
    const yquoter1 = new MockYquoterBridge();
    const llm1 = new MockLLMProvider(buildLlmResponses());
    const out1 = await runResearchWorkflow(
      {
        idea: "Build a swing trend strategy",
        symbols: "us:NVDA",
        startDate: "2024-01-02",
        endDate: "2025-06-30",
        asOf: "2025-06-30",
        strictPit: true,
        snapshotId: "snap_v1",
        useMockData: true,
      },
      { bridge: yquant1, yquoter: yquoter1, llm: llm1 }
    );

    const yquant2 = new MockQuantBridge({
      diagnoseSequence: [buildMockDiagnoseResponse({ strategyName: "FrozenAsOfTrend" })],
    });
    const yquoter2 = new ExtendedFutureYquoterBridge();
    const llm2 = new MockLLMProvider(buildLlmResponses());
    const out2 = await runResearchWorkflow(
      {
        idea: "Build a swing trend strategy",
        symbols: "us:NVDA",
        startDate: "2024-01-02",
        endDate: "2025-09-30",
        asOf: "2025-06-30",
        strictPit: true,
        snapshotId: "snap_v2_with_future_data",
        useMockData: true,
      },
      { bridge: yquant2, yquoter: yquoter2, llm: llm2 }
    );

    expect(out1.state.frozenEvidence?.evidence_sha256).toBeTruthy();
    expect(out2.state.frozenEvidence?.evidence_sha256).toBe(out1.state.frozenEvidence?.evidence_sha256);
    expect(out2.state.contextPromptSha256).toBe(out1.state.contextPromptSha256);
    expect(out2.state.architectPromptSha256).toBe(out1.state.architectPromptSha256);

    const analystPrompt2 = llm2.requests[0].messages[0].content;
    expect(analystPrompt2).not.toContain("FUTURE_RESTATEMENT_LEAK");
    expect(analystPrompt2).not.toContain("FUTURE_NEWS_LEAK_AFTER_CUTOFF");
    expect(analystPrompt2).not.toContain("UNDATED_NEWS_EXCLUDED_IN_STRICT_MODE");
    expect(analystPrompt2).not.toContain("UNDATED_FILING_EXCLUDED_IN_STRICT_MODE");
    expect(out2.state.finalStatus).toBe(out1.state.finalStatus);
  });
});
