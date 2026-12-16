// harness/tests/e2e/dualMcpFederation.e2e.test.ts
// Copyright 2026 YottaAlpha
// Licensed under the Apache License, Version 2.0

/**
 * Real Dual-MCP Cross-Process E2E Integration Test:
 * Spawns BOTH persistent Python servers simultaneously:
 *   1. yquoter-server (python -m yquoter.interfaces.mcp.server)
 *   2. yquant-server  (python -m yquant.interfaces.mcp.server)
 *
 * Resolves a real CN symbol via yquoter-server (stock_search), then feeds that
 * resolved asset directly into yquant-server (create_snapshot + diagnose_strategy
 * under cn_ashare_t1) across independent OS processes.
 */

import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import { FederatedBridge, McpQuantBridge, McpYquoterBridge } from "../../src/bridge/index.js";

describe("Real Dual-MCP Federation E2E (yquoter-server + yquant-server)", () => {
  let tmpHome = "";
  let federated: FederatedBridge;

  beforeAll(async () => {
    tmpHome = fs.mkdtempSync(path.join(os.tmpdir(), "yquant-dual-mcp-"));
    const yquant = new McpQuantBridge({ env: { YQUANT_HOME: tmpHome } });
    const yquoter = new McpYquoterBridge();
    federated = new FederatedBridge(yquant, yquoter);

    const status = await federated.connectAll();
    expect(status.yquant.yquant_version).toBe("0.1.0");
    expect(status.yquoter).not.toBeNull();
    expect(status.yquoter!.available_sources.length).toBeGreaterThan(0);
  }, 30000);

  afterAll(async () => {
    await federated.closeAll();
    fs.rmSync(tmpHome, { recursive: true, force: true });
  });

  it("resolves ticker via yquoter-server and audits strategy under cn_ashare_t1 on yquant-server", async () => {
    // Step 1: Discover ticker through real yquoter-server (zero-network CN static index fallback).
    const matches = await federated.yquoter!.search("茅台", "cn", 5);
    expect(matches.length).toBeGreaterThan(0);
    const maotai = matches[0];
    const canonicalSymbol = `${String(maotai.market)}:${String(maotai.code)}`;
    expect(canonicalSymbol).toBe("cn:600519");

    // Step 2: Freeze snapshot & inspect context on real yquant-server.
    const snap = await federated.yquant.createSnapshot({
      symbols: canonicalSymbol,
      start_date: "2024-01-02",
      end_date: "2024-12-31",
      profile: "cn_ashare_t1",
      snapshot_id: "dual_cn_snap",
      use_mock: true,
    });
    expect(snap.assets).toContain("cn:600519");

    // Step 3: Run 7-point pitfall diagnostic under cn_ashare_t1 rules.
    const diag = await federated.yquant.diagnoseStrategy({
      strategy: "sma_cross",
      snapshot_id: "dual_cn_snap",
      profile: "cn_ashare_t1",
      initial_cash: 100000,
    });
    expect(diag.report.profile_name).toBe("cn_ashare_t1");
    expect(diag.report.checks).toHaveLength(7);
  }, 30000);
});
