// harness/evals/runEvals.ts
// Copyright 2026 YottaAlpha
// Licensed under the Apache License, Version 2.0

import { runAllEvalScenarios } from "./scenarios.js";

const results = await runAllEvalScenarios();
let passed = 0;
console.log("=== Yquant Multi-Agent Pitfall Benchmark Evals ===\n");
for (const r of results) {
  if (r.passed) passed += 1;
  const badge = r.passed ? "PASS" : "FAIL";
  console.log(
    `[${badge}] ${r.name} | verdict=${r.finalStatus} | rounds=${r.roundsUsed} | tokens=${r.tokensUsed}\n      ${r.details}`
  );
}
console.log(`\nSummary: ${passed}/${results.length} scenarios passed.`);
process.exit(passed === results.length ? 0 : 1);
