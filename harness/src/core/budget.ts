// harness/src/core/budget.ts
// Copyright 2026 YottaAlpha
// Licensed under the Apache License, Version 2.0

/**
 * Hard resource budget enforcement and refinement stagnation detection.
 */

import crypto from "node:crypto";
import type { LLMUsage } from "../llm/types.js";

export interface BudgetLimits {
  maxTokens: number;
  maxCostUsd: number;
  maxLlmCalls: number;
  maxToolCalls: number;
  maxRounds: number;
  maxWallTimeMs: number;
}

export const DEFAULT_BUDGET_LIMITS: BudgetLimits = {
  maxTokens: 60_000,
  maxCostUsd: 1.0,
  maxLlmCalls: 20,
  maxToolCalls: 40,
  maxRounds: 3,
  maxWallTimeMs: 180_000,
};

export interface BudgetSnapshot {
  promptTokens: number;
  completionTokens: number;
  totalTokens: number;
  estimatedCostUsd: number;
  llmCalls: number;
  toolCalls: number;
  elapsedMs: number;
  limits: BudgetLimits;
}

export class BudgetExceededError extends Error {
  public readonly metric: string;

  constructor(metric: string, detail: string) {
    super(`Budget exceeded (${metric}): ${detail}`);
    this.name = "BudgetExceededError";
    this.metric = metric;
  }
}

export class BudgetTracker {
  public readonly limits: BudgetLimits;
  private readonly startedAt: number;
  private promptTokens = 0;
  private completionTokens = 0;
  private estimatedCostUsd = 0;
  private llmCalls = 0;
  private toolCalls = 0;

  constructor(limits: Partial<BudgetLimits> = {}) {
    this.limits = { ...DEFAULT_BUDGET_LIMITS, ...limits };
    this.startedAt = Date.now();
  }

  recordLLMUsage(usage: LLMUsage): void {
    this.llmCalls += 1;
    this.promptTokens += usage.promptTokens;
    this.completionTokens += usage.completionTokens;
    this.estimatedCostUsd = Number((this.estimatedCostUsd + usage.estimatedCostUsd).toFixed(6));
    this.assertWithinLimits();
  }

  recordToolCall(): void {
    this.toolCalls += 1;
    this.assertWithinLimits();
  }

  assertWithinLimits(): void {
    const totalTokens = this.promptTokens + this.completionTokens;
    if (totalTokens > this.limits.maxTokens) {
      throw new BudgetExceededError("maxTokens", `${totalTokens} > ${this.limits.maxTokens}`);
    }
    if (this.estimatedCostUsd > this.limits.maxCostUsd) {
      throw new BudgetExceededError(
        "maxCostUsd",
        `$${this.estimatedCostUsd.toFixed(4)} > $${this.limits.maxCostUsd.toFixed(4)}`
      );
    }
    if (this.llmCalls > this.limits.maxLlmCalls) {
      throw new BudgetExceededError("maxLlmCalls", `${this.llmCalls} > ${this.limits.maxLlmCalls}`);
    }
    if (this.toolCalls > this.limits.maxToolCalls) {
      throw new BudgetExceededError("maxToolCalls", `${this.toolCalls} > ${this.limits.maxToolCalls}`);
    }
    const elapsed = Date.now() - this.startedAt;
    if (elapsed > this.limits.maxWallTimeMs) {
      throw new BudgetExceededError("maxWallTimeMs", `${elapsed}ms > ${this.limits.maxWallTimeMs}ms`);
    }
  }

  snapshot(): BudgetSnapshot {
    return {
      promptTokens: this.promptTokens,
      completionTokens: this.completionTokens,
      totalTokens: this.promptTokens + this.completionTokens,
      estimatedCostUsd: this.estimatedCostUsd,
      llmCalls: this.llmCalls,
      toolCalls: this.toolCalls,
      elapsedMs: Date.now() - this.startedAt,
      limits: { ...this.limits },
    };
  }
}

export interface RoundProgress {
  round: number;
  codeHash: string;
  failCount: number;
  warnCount: number;
  sharpeRatio: number;
}

/**
 * Detects repeated duplicate code or zero-improvement loops across rounds so
 * multi-agent refinement stops cleanly instead of burning tokens.
 */
export class StagnationDetector {
  private readonly history: RoundProgress[] = [];

  static hashCode(sourceCode: string): string {
    return crypto.createHash("sha256").update(sourceCode.trim()).digest("hex").slice(0, 12);
  }

  record(entry: RoundProgress): { stagnant: boolean; reason?: string } {
    const prev = this.history[this.history.length - 1];
    this.history.push(entry);
    if (!prev) {
      return { stagnant: false };
    }
    if (prev.codeHash === entry.codeHash) {
      return {
        stagnant: true,
        reason: `Round ${entry.round} produced identical strategy code to Round ${prev.round}.`,
      };
    }
    if (
      entry.failCount >= prev.failCount &&
      entry.failCount > 0 &&
      entry.sharpeRatio <= prev.sharpeRatio + 0.02
    ) {
      return {
        stagnant: true,
        reason:
          `No measurable improvement between Round ${prev.round} ` +
          `(fails=${prev.failCount}, Sharpe=${prev.sharpeRatio.toFixed(2)}) and Round ${entry.round} ` +
          `(fails=${entry.failCount}, Sharpe=${entry.sharpeRatio.toFixed(2)}).`,
      };
    }
    return { stagnant: false };
  }
}
