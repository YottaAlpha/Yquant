// harness/src/bridge/mcpBridge.ts
// Copyright 2026 YottaAlpha
// Licensed under the Apache License, Version 2.0

/**
 * Persistent Stdio MCP Client bridging the TypeScript Agent Harness to the
 * deterministic Python Yquant kernel (one long-lived child process per session).
 */

import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";
import { z } from "zod";
import { resolvePythonExecutable } from "./pythonResolver.js";
import {
  type BacktestResponse,
  BacktestResponseSchema,
  type DiagnoseResponse,
  DiagnoseResponseSchema,
  type MarketContextSummary,
  MarketContextSummarySchema,
  type PaperApproveOutcome,
  PaperApproveOutcomeSchema,
  type PaperStatus,
  PaperStatusSchema,
  type PaperStepSummary,
  PaperStepSummarySchema,
  type ProfileDescriptor,
  ProfileDescriptorSchema,
  type SafetyReport,
  SafetyReportSchema,
  type SnapshotManifest,
  SnapshotManifestSchema,
  type StatusData,
  StatusDataSchema,
  type StrategyInfo,
  StrategyInfoSchema,
  type TrialRecordResponse,
  TrialRecordResponseSchema,
} from "./schemas.js";

export interface CreateSnapshotArgs {
  symbols: string;
  start_date: string;
  end_date?: string;
  profile?: string;
  snapshot_id?: string;
  include_filings?: boolean;
  use_mock?: boolean;
  mock_regime?: string;
}

export interface InspectMarketContextArgs {
  symbols?: string;
  start_date?: string;
  end_date?: string;
  as_of?: string;
  strict_pit?: boolean;
  profile?: string;
  snapshot_id?: string;
  use_mock?: boolean;
  mock_regime?: string;
}

export interface RunBacktestArgs {
  strategy?: string;
  symbols?: string;
  start_date?: string;
  end_date?: string;
  profile?: string;
  initial_cash?: number;
  params_json?: string;
  snapshot_id?: string;
  source_code?: string;
  max_position_weight?: number;
  strict_pit?: boolean;
  use_mock?: boolean;
  mock_regime?: string;
}

export interface DiagnoseStrategyArgs {
  strategy?: string;
  symbols?: string;
  start_date?: string;
  end_date?: string;
  profile?: string;
  initial_cash?: number;
  params_json?: string;
  snapshot_id?: string;
  source_code?: string;
  strict_pit?: boolean;
  trials_count?: number;
  record_trial?: boolean;
  include_markdown?: boolean;
  use_mock?: boolean;
  mock_regime?: string;
}

export interface RecordTrialArgs {
  experiment_key: string;
  strategy_name: string;
  sharpe_ratio: number;
  total_return_pct?: number;
  max_drawdown_pct?: number;
  verdict?: string;
  notes?: string;
  params_json?: string;
}

export interface PaperStepArgs {
  account_id: string;
  strategy: string;
  symbols?: string;
  start_date?: string;
  end_date?: string;
  as_of?: string;
  params_json?: string;
  snapshot_id?: string;
  require_approval?: boolean;
  fill_policy?: "next_open" | "same_close";
  use_mock?: boolean;
  mock_regime?: string;
}

export interface PaperApproveArgs {
  approval_id: string;
  approve?: boolean;
  decided_by?: string;
  note?: string;
}

/**
 * Port interface shared by the live Stdio MCP Bridge and offline MockQuantBridge.
 */
export interface QuantEngineBridge {
  connect(): Promise<StatusData>;
  close(): Promise<void>;
  callRawTool(toolName: string, args: Record<string, unknown>): Promise<unknown>;

  status(): Promise<StatusData>;
  listProfiles(): Promise<ProfileDescriptor[]>;
  createSnapshot(args: CreateSnapshotArgs): Promise<SnapshotManifest>;
  inspectMarketContext(args: InspectMarketContextArgs): Promise<MarketContextSummary>;
  listStrategies(): Promise<StrategyInfo[]>;
  validateStrategyCode(sourceCode: string, dryInstantiate?: boolean): Promise<SafetyReport>;
  runBacktest(args: RunBacktestArgs): Promise<BacktestResponse>;
  diagnoseStrategy(args: DiagnoseStrategyArgs): Promise<DiagnoseResponse>;
  recordExperimentTrial(args: RecordTrialArgs): Promise<TrialRecordResponse>;
  paperCreateAccount(
    accountId: string,
    profile?: string,
    initialCash?: number,
    overwrite?: boolean
  ): Promise<Record<string, unknown>>;
  paperStatus(accountId: string): Promise<PaperStatus>;
  paperStep(args: PaperStepArgs): Promise<PaperStepSummary>;
  paperApprove(args: PaperApproveArgs): Promise<PaperApproveOutcome>;
}

export interface McpBridgeOptions {
  pythonPath?: string;
  env?: Record<string, string>;
  cwd?: string;
}

function stripUndefined(input: Record<string, unknown>): Record<string, unknown> {
  const cleaned: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(input)) {
    if (v !== undefined) {
      cleaned[k] = v;
    }
  }
  return cleaned;
}

/**
 * Long-lived Stdio MCP Client connected to ``python -m yquant.interfaces.mcp.server``.
 */
export class McpQuantBridge implements QuantEngineBridge {
  private client: Client | null = null;
  private transport: StdioClientTransport | null = null;
  private readonly options: McpBridgeOptions;
  public readonly pythonExecutable: string;

  constructor(options: McpBridgeOptions = {}) {
    this.options = options;
    this.pythonExecutable = resolvePythonExecutable({
      explicitPython: options.pythonPath,
      cwd: options.cwd,
    });
  }

  async connect(): Promise<StatusData> {
    if (this.client) {
      return this.status();
    }

    const childEnv: Record<string, string> = {};
    for (const [k, v] of Object.entries(process.env)) {
      if (v !== undefined) {
        childEnv[k] = v;
      }
    }
    if (this.options.env) {
      Object.assign(childEnv, this.options.env);
    }

    this.transport = new StdioClientTransport({
      command: this.pythonExecutable,
      args: ["-m", "yquant.interfaces.mcp.server"],
      env: childEnv,
      cwd: this.options.cwd,
      stderr: "pipe",
    });

    this.client = new Client(
      { name: "yquant-ts-harness", version: "0.1.0" },
      { capabilities: {} }
    );
    await this.client.connect(this.transport);
    return this.status();
  }

  async close(): Promise<void> {
    const client = this.client;
    const transport = this.transport;
    this.client = null;
    this.transport = null;
    if (client) {
      await client.close().catch(() => {});
    }
    if (transport) {
      await transport.close().catch(() => {});
    }
  }

  private async invoke<T extends z.ZodTypeAny>(
    toolName: string,
    args: Record<string, unknown>,
    dataSchema: T
  ): Promise<z.infer<T>> {
    if (!this.client) {
      await this.connect();
    }
    const result = await this.client!.callTool({
      name: toolName,
      arguments: stripUndefined(args),
    });

    const contentList = Array.isArray(result.content) ? result.content : [];
    const textBlock = contentList.find(
      (item): item is { type: "text"; text: string } =>
        typeof item === "object" && item !== null && "type" in item && item.type === "text"
    );
    if (!textBlock) {
      throw new Error(`MCP tool '${toolName}' returned no text payload.`);
    }

    let parsedJson: unknown;
    try {
      parsedJson = JSON.parse(textBlock.text);
    } catch {
      throw new Error(`MCP tool '${toolName}' returned non-JSON text: ${textBlock.text.slice(0, 200)}`);
    }

    const baseEnvelope = z
      .object({
        status: z.enum(["ok", "error"]),
        data: z.unknown().optional(),
        error: z.string().optional(),
      })
      .passthrough()
      .parse(parsedJson);

    if (baseEnvelope.status === "error") {
      throw new Error(`Python kernel error in '${toolName}': ${baseEnvelope.error ?? "Unknown error"}`);
    }
    return dataSchema.parse(baseEnvelope.data);
  }

  async callRawTool(toolName: string, args: Record<string, unknown>): Promise<unknown> {
    return this.invoke(toolName, args, z.unknown());
  }

  async status(): Promise<StatusData> {
    return this.invoke("yquant_status", {}, StatusDataSchema);
  }

  async listProfiles(): Promise<ProfileDescriptor[]> {
    return this.invoke("list_profiles", {}, z.array(ProfileDescriptorSchema));
  }

  async createSnapshot(args: CreateSnapshotArgs): Promise<SnapshotManifest> {
    return this.invoke("create_snapshot", { ...args }, SnapshotManifestSchema);
  }

  async inspectMarketContext(args: InspectMarketContextArgs): Promise<MarketContextSummary> {
    return this.invoke("inspect_market_context", { ...args }, MarketContextSummarySchema);
  }

  async listStrategies(): Promise<StrategyInfo[]> {
    return this.invoke("list_strategies", {}, z.array(StrategyInfoSchema));
  }

  async validateStrategyCode(sourceCode: string, dryInstantiate = true): Promise<SafetyReport> {
    return this.invoke(
      "validate_strategy_code",
      { source_code: sourceCode, dry_instantiate: dryInstantiate },
      SafetyReportSchema
    );
  }

  async runBacktest(args: RunBacktestArgs): Promise<BacktestResponse> {
    return this.invoke("run_backtest", { ...args }, BacktestResponseSchema);
  }

  async diagnoseStrategy(args: DiagnoseStrategyArgs): Promise<DiagnoseResponse> {
    return this.invoke("diagnose_strategy", { ...args }, DiagnoseResponseSchema);
  }

  async recordExperimentTrial(args: RecordTrialArgs): Promise<TrialRecordResponse> {
    return this.invoke("record_experiment_trial", { ...args }, TrialRecordResponseSchema);
  }

  async paperCreateAccount(
    accountId: string,
    profile = "us_small_cash",
    initialCash = 10000,
    overwrite = false
  ): Promise<Record<string, unknown>> {
    return this.invoke(
      "paper_create_account",
      { account_id: accountId, profile, initial_cash: initialCash, overwrite },
      z.record(z.unknown())
    );
  }

  async paperStatus(accountId: string): Promise<PaperStatus> {
    return this.invoke("paper_status", { account_id: accountId }, PaperStatusSchema);
  }

  async paperStep(args: PaperStepArgs): Promise<PaperStepSummary> {
    return this.invoke("paper_step", { ...args }, PaperStepSummarySchema);
  }

  async paperApprove(args: PaperApproveArgs): Promise<PaperApproveOutcome> {
    return this.invoke("paper_approve", { ...args }, PaperApproveOutcomeSchema);
  }
}
