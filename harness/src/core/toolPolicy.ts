// harness/src/core/toolPolicy.ts
// Copyright 2026 YottaAlpha
// Licensed under the Apache License, Version 2.0

/**
 * Principle-of-least-privilege tool policy enforcing process- and role-level
 * safety boundaries between LLM agents and Python execution tools.
 */

import type { QuantEngineBridge } from "../bridge/mcpBridge.js";
import { YQUOTER_TOOL_NAMES, type YquoterBridge } from "../bridge/yquoterBridge.js";

export type AgentRole =
  | "context_analyst"
  | "strategy_architect"
  | "critic_coach"
  | "paper_operator"
  | "human_operator";

/**
 * Tools that NO LLM agent role may ever invoke. Only explicit human interactive
 * confirmation in the TUI or CLI may trigger these tools.
 */
export const HUMAN_ONLY_TOOLS = new Set<string>(["paper_approve"]);

export const ROLE_TOOL_ALLOWLISTS: Record<AgentRole, ReadonlySet<string>> = {
  context_analyst: new Set([
    // Yquant deterministic context tools
    "yquant_status",
    "list_profiles",
    "create_snapshot",
    "inspect_market_context",
    "list_strategies",
    // Federated read-only Yquoter research tools
    "yquoter_status",
    "stock_search",
    "stock_realtime",
    "stock_profile",
    "stock_factors",
    "stock_financials",
    "stock_filings",
    "stock_news",
  ]),
  strategy_architect: new Set(["validate_strategy_code", "list_strategies"]),
  critic_coach: new Set(["record_experiment_trial"]),
  paper_operator: new Set(["paper_status", "paper_step"]),
  human_operator: new Set([
    "yquant_status",
    "yquoter_status",
    "list_profiles",
    "stock_search",
    "stock_realtime",
    "stock_profile",
    "stock_factors",
    "stock_financials",
    "stock_filings",
    "stock_news",
    "stock_report",
    "paper_create_account",
    "paper_status",
    "paper_step",
    "paper_approve",
  ]),
};

export class ToolPolicyViolationError extends Error {
  public readonly role: AgentRole;
  public readonly toolName: string;

  constructor(role: AgentRole, toolName: string, detail: string) {
    super(`Tool policy violation [role=${role}, tool=${toolName}]: ${detail}`);
    this.name = "ToolPolicyViolationError";
    this.role = role;
    this.toolName = toolName;
  }
}

export function assertToolAllowed(role: AgentRole, toolName: string): void {
  if (HUMAN_ONLY_TOOLS.has(toolName) && role !== "human_operator") {
    throw new ToolPolicyViolationError(
      role,
      toolName,
      `'${toolName}' is strictly restricted to human_operator and cannot be invoked by AI agents.`
    );
  }
  const allowlist = ROLE_TOOL_ALLOWLISTS[role];
  if (!allowlist || !allowlist.has(toolName)) {
    throw new ToolPolicyViolationError(
      role,
      toolName,
      `Tool '${toolName}' is not in the allowlist for role '${role}'.`
    );
  }
}

export interface ToolCallLog {
  role: AgentRole;
  toolName: string;
  latencyMs: number;
  ok: boolean;
  error?: string;
}

export class ScopedToolExecutor {
  private readonly bridge: QuantEngineBridge;
  private readonly yquoter: YquoterBridge | null;
  private readonly onToolCall?: (log: ToolCallLog) => void;

  constructor(
    bridge: QuantEngineBridge,
    onToolCall?: (log: ToolCallLog) => void,
    yquoter: YquoterBridge | null = null
  ) {
    this.bridge = bridge;
    this.yquoter = yquoter;
    this.onToolCall = onToolCall;
  }

  async invoke(
    role: AgentRole,
    toolName: string,
    args: Record<string, unknown> = {}
  ): Promise<unknown> {
    assertToolAllowed(role, toolName);
    const started = Date.now();
    try {
      const result = YQUOTER_TOOL_NAMES.has(toolName)
        ? await this.invokeYquoter(toolName, args)
        : await this.bridge.callRawTool(toolName, args);
      this.onToolCall?.({
        role,
        toolName,
        latencyMs: Date.now() - started,
        ok: true,
      });
      return result;
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      this.onToolCall?.({
        role,
        toolName,
        latencyMs: Date.now() - started,
        ok: false,
        error: msg,
      });
      throw err;
    }
  }

  private async invokeYquoter(toolName: string, args: Record<string, unknown>): Promise<unknown> {
    if (!this.yquoter) {
      throw new Error(`Yquoter MCP bridge not configured for federated tool '${toolName}'.`);
    }
    return this.yquoter.callRawTool(toolName, args);
  }
}
