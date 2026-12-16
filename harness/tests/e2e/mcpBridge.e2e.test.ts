// harness/tests/e2e/mcpBridge.e2e.test.ts
// Copyright 2026 YottaAlpha
// Licensed under the Apache License, Version 2.0

/**
 * Cross-process E2E integration test:
 * Spawns ONE real persistent Python yquant-server child process via Stdio MCP
 * and exercises status, profiles, snapshot, AST safety gate, 7-point pitfall
 * diagnostics, and SQLite paper account tools across the OS process boundary.
 */

import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import { McpQuantBridge } from "../../src/bridge/mcpBridge.js";

describe("Cross-Process Stdio MCP Bridge (TypeScript <-> Python yquant-server)", () => {
  let tmpHome = "";
  let bridge: McpQuantBridge;

  beforeAll(async () => {
    tmpHome = fs.mkdtempSync(path.join(os.tmpdir(), "yquant-e2e-"));
    bridge = new McpQuantBridge({
      env: { YQUANT_HOME: tmpHome },
    });
    const status = await bridge.connect();
    expect(status.yquant_version).toBe("0.1.0");
  }, 25000);

  afterAll(async () => {
    await bridge.close();
    fs.rmSync(tmpHome, { recursive: true, force: true });
  });

  it("lists all 4 built-in market profiles over persistent Stdio MCP", async () => {
    const profiles = await bridge.listProfiles();
    const names = profiles.map((p) => p.name);
    expect(names).toEqual(
      expect.arrayContaining(["us_small_cash", "us_margin_pdt", "cn_ashare_t1", "hk_lot"])
    );
  });

  it("pins a snapshot, validates safe/unsafe code, and runs 7-point pitfall audit", async () => {
    const snap = await bridge.createSnapshot({
      symbols: "us:AAPL",
      start_date: "2024-01-02",
      end_date: "2024-12-31",
      snapshot_id: "e2e_snap",
      use_mock: true,
    });
    expect(snap.snapshot_id).toBe("e2e_snap");
    expect(snap.sha256.length).toBeGreaterThan(16);

    const ctx = await bridge.inspectMarketContext({ snapshot_id: "e2e_snap" });
    expect(ctx.assets["us:AAPL"].bars).toBeGreaterThan(200);

    // Unsafe look-ahead code must be rejected by Python ASTSafetyGate.
    const unsafe = await bridge.validateStrategyCode(
      'import yquant as yq\nclass Bad(yq.Strategy):\n    def on_bar(self, ctx):\n        _ = ctx.history()["close"].shift(-1)\n'
    );
    expect(unsafe.is_safe).toBe(false);
    expect(unsafe.errors.some((e) => e.code === "STATIC_LOOKAHEAD_SHIFT")).toBe(true);

    // Clean 10-line strategy passes safety gate and full 7-point pitfall diagnostic.
    const cleanCode = `
import yquant as yq

class E2ESmaTrend(yq.Strategy):
    fast = 10
    slow = 30

    def on_bar(self, ctx):
        if ctx.cross_above(ctx.ma(self.fast), ctx.ma(self.slow)):
            ctx.target_weight(0.85, reason="golden cross")
        elif ctx.cross_below(ctx.ma(self.fast), ctx.ma(self.slow)) and ctx.has_position():
            ctx.sell_all(reason="death cross")
`;
    const safe = await bridge.validateStrategyCode(cleanCode);
    expect(safe.is_safe).toBe(true);
    expect(safe.strategy_classes).toContain("E2ESmaTrend");

    const diag = await bridge.diagnoseStrategy({
      strategy: "E2ESmaTrend",
      snapshot_id: "e2e_snap",
      source_code: cleanCode,
      profile: "us_small_cash",
      record_trial: true,
    });
    expect(diag.report.checks).toHaveLength(7);
    expect(
      diag.report.checks.find((c) => c.check_name === "prefix_invariance_lookahead")?.severity
    ).toBe("pass");
    expect(diag.equity_sparkline.length).toBeGreaterThan(5);
  }, 25000);

  it("creates a SQLite paper account and reads live status over MCP", async () => {
    await bridge.paperCreateAccount("e2e_paper", "us_small_cash", 12000);
    const status = await bridge.paperStatus("e2e_paper");
    expect(status.account_id).toBe("e2e_paper");
    expect(status.equity).toBeCloseTo(12000, 1);
    expect(status.settled_cash).toBeCloseTo(12000, 1);
  });
});
