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
});
