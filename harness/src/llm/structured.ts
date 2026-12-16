// harness/src/llm/structured.ts
// Copyright 2026 YottaAlpha
// Licensed under the Apache License, Version 2.0

/**
 * Zod-validated structured JSON output helper with bounded self-repair retries.
 */

import type { z } from "zod";
import type { LLMCompletion, LLMMessage, LLMProvider, LLMRequest, LLMStreamHandlers, LLMUsage } from "./types.js";

export function extractJsonText(raw: string): string {
  const trimmed = raw.trim();
  const fenced = trimmed.match(/```(?:json)?\s*([\s\S]*?)```/i);
  if (fenced && fenced[1]) {
    return fenced[1].trim();
  }
  const firstBrace = trimmed.indexOf("{");
  const lastBrace = trimmed.lastIndexOf("}");
  if (firstBrace !== -1 && lastBrace > firstBrace) {
    return trimmed.slice(firstBrace, lastBrace + 1);
  }
  return trimmed;
}

export interface StructuredResult<T> {
  data: T;
  usage: LLMUsage;
  attempts: number;
  rawText: string;
}

export async function completeStructured<T extends z.ZodTypeAny>(
  provider: LLMProvider,
  request: LLMRequest,
  schema: T,
  options: { maxRepairs?: number; stream?: LLMStreamHandlers } = {}
): Promise<StructuredResult<z.infer<T>>> {
  const maxRepairs = options.maxRepairs ?? 2;
  const messages: LLMMessage[] = [...request.messages];
  const aggUsage: LLMUsage = {
    promptTokens: 0,
    completionTokens: 0,
    totalTokens: 0,
    estimatedCostUsd: 0,
  };

  let lastError = "Unknown schema validation error";
  let lastRaw = "";

  for (let attempt = 1; attempt <= maxRepairs + 1; attempt++) {
    const completion: LLMCompletion = await provider.complete(
      { ...request, messages, jsonMode: true },
      options.stream
    );
    aggUsage.promptTokens += completion.usage.promptTokens;
    aggUsage.completionTokens += completion.usage.completionTokens;
    aggUsage.totalTokens += completion.usage.totalTokens;
    aggUsage.estimatedCostUsd = Number(
      (aggUsage.estimatedCostUsd + completion.usage.estimatedCostUsd).toFixed(6)
    );
    lastRaw = completion.text;

    try {
      const jsonText = extractJsonText(completion.text);
      const parsed = JSON.parse(jsonText);
      const validated = schema.parse(parsed);
      return {
        data: validated,
        usage: aggUsage,
        attempts: attempt,
        rawText: completion.text,
      };
    } catch (err) {
      lastError = err instanceof Error ? err.message : String(err);
      if (attempt <= maxRepairs) {
        messages.push(
          { role: "assistant", content: completion.text },
          {
            role: "user",
            content:
              `Your previous output failed JSON schema validation: ${lastError}. ` +
              "Return ONLY a single valid JSON object matching every required field.",
          }
        );
      }
    }
  }

  throw new Error(
    `Structured LLM output failed after ${maxRepairs + 1} attempts: ${lastError}\nLast output: ${lastRaw.slice(0, 300)}`
  );
}
