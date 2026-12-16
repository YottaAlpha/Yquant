#!/usr/bin/env node
// harness/src/index.ts
// Copyright 2026 YottaAlpha
// Licensed under the Apache License, Version 2.0

/**
 * CLI entry point for @yottaalpha/yquant-harness.
 *
 * Modes:
 *   - Interactive TUI (default): ``yquant-agent [--profile us_small_cash] [--symbols us:AAPL]``
 *   - Headless Research:         ``yquant-agent run --idea "..." --symbols us:AAPL --json``
 *   - Headless Diagnose:         ``yquant-agent diagnose --strategy sma_cross --symbols us:AAPL --json``
 */

import React from "react";
import { render } from "ink";
import { FederatedBridge, McpQuantBridge, McpYquoterBridge } from "./bridge/index.js";
import { BudgetTracker, SessionStore } from "./core/index.js";
import { createLLMProvider } from "./llm/providers.js";
import { App } from "./tui/App.js";
import { runResearchWorkflow } from "./workflows/research.js";

function parseArgValue(args: string[], flag: string, fallback?: string): string | undefined {
  const idx = args.indexOf(flag);
  if (idx !== -1 && idx + 1 < args.length) {
    return args[idx + 1];
  }
  return fallback;
}

async function main(): Promise<void> {
  const args = process.argv.slice(2);
  const cmd = args[0] && !args[0].startsWith("-") ? args[0] : "tui";
  const profile = parseArgValue(args, "--profile", "us_small_cash")!;
  const symbols = parseArgValue(args, "--symbols", "us:AAPL")!;
  const startDate = parseArgValue(args, "--start", "2024-01-02")!;
  const endDate = parseArgValue(args, "--end", "2025-06-30")!;
  const pythonPath = parseArgValue(args, "--python");
  const providerName = parseArgValue(args, "--provider");
  const useMockData = args.includes("--mock");
  const disableYquoter = args.includes("--no-yquoter");
  const asJson = args.includes("--json");

  const bridge = new McpQuantBridge({ pythonPath });
  const yquoterBridge = disableYquoter ? null : new McpYquoterBridge({ pythonPath });
  const federated = new FederatedBridge(bridge, yquoterBridge);

  if (cmd === "diagnose") {
    const strategy = parseArgValue(args, "--strategy", "sma_cross")!;
    try {
      await bridge.connect();
      const diag = await bridge.diagnoseStrategy({
        strategy,
        symbols,
        start_date: startDate,
        end_date: endDate,
        profile,
        use_mock: useMockData,
      });
      if (asJson) {
        console.log(JSON.stringify({ status: "ok", data: diag }, null, 2));
      } else {
        console.log(diag.summary_text);
      }
    } finally {
      await bridge.close();
    }
    return;
  }

  if (cmd === "run") {
    const idea = parseArgValue(args, "--idea");
    if (!idea) {
      console.error("Error: --idea is required for headless 'run' mode.");
      process.exit(1);
    }
    const llm = createLLMProvider(providerName);
    if (!llm) {
      console.error(
        "Error: No LLM provider API key configured (set DEEPSEEK_API_KEY, OPENAI_API_KEY, CLAUDE_API_KEY, or GEMINI_API_KEY)."
      );
      process.exit(1);
    }
    const budget = new BudgetTracker();
    const sessionStore = new SessionStore();
    try {
      const fedStatus = await federated.connectAll();
      const outcome = await runResearchWorkflow(
        { idea, symbols, startDate, endDate, profile, useMockData },
        {
          bridge,
          yquoter: !useMockData && fedStatus.yquoter ? yquoterBridge : null,
          llm,
          budget,
          sessionStore,
          onEvent: (ev) => {
            if (!asJson && ev.type !== "llm_delta") {
              console.error(`[${ev.node ?? ev.type}] ${ev.summary}`);
            }
          },
        }
      );
      const output = {
        status: "ok",
        sessionId: outcome.sessionId,
        finalStatus: outcome.state.finalStatus ?? outcome.status,
        strategyName: outcome.state.currentDraft?.strategy_name,
        sourceCode: outcome.state.currentDraft?.source_code,
        diagnostic: outcome.state.lastDiagnostic?.report,
        critique: outcome.state.lastCritique,
        budget: budget.snapshot(),
      };
      console.log(JSON.stringify(output, null, 2));
    } finally {
      await federated.closeAll();
    }
    return;
  }

  // Interactive Dual-MCP Ink TUI mode
  const llm = createLLMProvider(providerName);
  render(
    React.createElement(App, {
      bridge,
      yquoterBridge,
      llm,
      initialProfile: profile,
      initialSymbols: symbols,
      useMockData,
    })
  );
}

void main().catch((err) => {
  console.error(err instanceof Error ? err.message : String(err));
  process.exit(1);
});
