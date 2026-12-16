// harness/tests/unit/llm.test.ts
// Copyright 2026 YottaAlpha
// Licensed under the Apache License, Version 2.0

import { describe, expect, it } from "vitest";
import { z } from "zod";
import {
  MockLLMProvider,
  completeStructured,
  createLLMProvider,
  extractJsonText,
  listConfiguredProviders,
} from "../../src/llm/index.js";

describe("LLM Runtime & Structured Output Repair", () => {
  it("extracts JSON from markdown fences and prose wrappers", () => {
    const raw = 'Here is your JSON:\n```json\n{"verdict": "PASS", "score": 9}\n```';
    expect(JSON.parse(extractJsonText(raw))).toEqual({ verdict: "PASS", score: 9 });
  });

  it("recovers via bounded self-repair when initial LLM JSON fails Zod schema", async () => {
    const schema = z.object({
      verdict: z.enum(["PASS", "REVISE", "REJECT"]),
      confidence: z.number().min(0).max(1),
    });

    const mock = new MockLLMProvider([
      { text: "not valid json at all" },
      { text: '{"verdict": "INVALID_VAL", "confidence": 0.8}' },
      { text: '{"verdict": "PASS", "confidence": 0.85}' },
    ]);

    const res = await completeStructured(
      mock,
      {
        systemPrompt: "Return JSON.",
        messages: [{ role: "user", content: "Judge strategy" }],
      },
      schema,
      { maxRepairs: 2 }
    );
    expect(res.data).toEqual({ verdict: "PASS", confidence: 0.85 });
    expect(res.attempts).toBe(3);
    expect(res.usage.totalTokens).toBeGreaterThan(0);
  });

  it("detects configured providers from Yquoter-compatible env vars", () => {
    const fakeEnv = { DEEPSEEK_API_KEY: "sk-test", GEMINI_API_KEY: "gem-test" };
    expect(listConfiguredProviders(fakeEnv)).toEqual(["deepseek", "gemini"]);
    const provider = createLLMProvider(undefined, fakeEnv);
    expect(provider?.name).toBe("deepseek");
    const explicit = createLLMProvider("gemini", fakeEnv);
    expect(explicit?.name).toBe("gemini");
  });
});
