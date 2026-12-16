// harness/src/llm/mockProvider.ts
// Copyright 2026 YottaAlpha
// Licensed under the Apache License, Version 2.0

/**
 * Deterministic scripted LLMProvider for 100% offline CI tests and benchmark evals.
 */

import type {
  LLMCompletion,
  LLMProvider,
  LLMRequest,
  LLMStreamHandlers,
  LLMToolCall,
} from "./types.js";

export type MockStepReply =
  | { text: string; toolCalls?: LLMToolCall[]; promptTokens?: number; completionTokens?: number }
  | ((request: LLMRequest, callIndex: number) => {
      text: string;
      toolCalls?: LLMToolCall[];
      promptTokens?: number;
      completionTokens?: number;
    });

export class MockLLMProvider implements LLMProvider {
  public readonly name = "mock";
  public readonly model = "mock-quant-v1";
  public readonly requests: LLMRequest[] = [];
  private readonly replies: MockStepReply[];
  private cursor = 0;

  constructor(replies: MockStepReply[]) {
    this.replies = replies;
  }

  async complete(request: LLMRequest, stream?: LLMStreamHandlers): Promise<LLMCompletion> {
    this.requests.push(request);
    if (this.replies.length === 0) {
      throw new Error("MockLLMProvider has no scripted replies.");
    }
    const idx = Math.min(this.cursor, this.replies.length - 1);
    const step = this.replies[idx];
    this.cursor += 1;

    const resolved = typeof step === "function" ? step(request, this.cursor - 1) : step;
    if (resolved.text && stream?.onTextDelta) {
      stream.onTextDelta(resolved.text);
    }
    const pTok = resolved.promptTokens ?? 180;
    const cTok = resolved.completionTokens ?? Math.max(40, Math.ceil(resolved.text.length / 4));
    return {
      text: resolved.text,
      toolCalls: resolved.toolCalls ?? [],
      usage: {
        promptTokens: pTok,
        completionTokens: cTok,
        totalTokens: pTok + cTok,
        estimatedCostUsd: Number(((pTok + cTok) * 0.000001).toFixed(6)),
      },
      provider: this.name,
      model: this.model,
      latencyMs: 5,
      finishReason: resolved.toolCalls && resolved.toolCalls.length > 0 ? "tool_calls" : "stop",
    };
  }
}
