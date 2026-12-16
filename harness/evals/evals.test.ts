// harness/evals/evals.test.ts
// Copyright 2026 YottaAlpha
// Licensed under the Apache License, Version 2.0

import { describe, expect, it } from "vitest";
import { runAllEvalScenarios } from "./scenarios.js";

describe("5-Scenario Multi-Agent Quant Pitfall Benchmark Suite", () => {
  it("passes all 5 canonical trap and baseline scenarios with grounded verdicts", async () => {
    const results = await runAllEvalScenarios();
    expect(results).toHaveLength(5);
    for (const r of results) {
      expect(r.passed, `Eval scenario '${r.name}' failed: ${r.details}`).toBe(true);
    }
  });
});
