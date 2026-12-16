// harness/src/llm/types.ts
// Copyright 2026 YottaAlpha
// Licensed under the Apache License, Version 2.0

/**
 * Unified multi-provider streaming & tool-calling LLM types.
 */

export type LLMRole = "system" | "user" | "assistant" | "tool";

export interface LLMToolCall {
  id: string;
  name: string;
  arguments: Record<string, unknown>;
}

export interface LLMMessage {
  role: LLMRole;
  content: string;
  toolCallId?: string;
  toolName?: string;
  toolCalls?: LLMToolCall[];
}

export interface LLMToolDefinition {
  name: string;
  description: string;
  parameters: Record<string, unknown>;
}

export interface LLMUsage {
  promptTokens: number;
  completionTokens: number;
  totalTokens: number;
  estimatedCostUsd: number;
}

export interface LLMRequest {
  systemPrompt: string;
  messages: LLMMessage[];
  tools?: LLMToolDefinition[];
  temperature?: number;
  maxTokens?: number;
  jsonMode?: boolean;
  signal?: AbortSignal;
  roleTag?: string;
}

export interface LLMStreamHandlers {
  onTextDelta?: (delta: string) => void;
}

export interface LLMCompletion {
  text: string;
  toolCalls: LLMToolCall[];
  usage: LLMUsage;
  provider: string;
  model: string;
  latencyMs: number;
  finishReason?: string;
}

export interface LLMProvider {
  readonly name: string;
  readonly model: string;
  complete(request: LLMRequest, stream?: LLMStreamHandlers): Promise<LLMCompletion>;
}
