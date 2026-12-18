// harness/src/bridge/mockBridge.ts
// Copyright 2026 YottaAlpha
// Licensed under the Apache License, Version 2.0

/**
 * Deterministic in-memory QuantEngineBridge for zero-process unit tests and evals.
 */

import type {
  CreateSnapshotArgs,
  DiagnoseStrategyArgs,
  InspectMarketContextArgs,
  PaperApproveArgs,
  PaperStepArgs,
  QuantEngineBridge,
  RecordTrialArgs,
  RunBacktestArgs,
} from "./mcpBridge.js";
import type {
  BacktestResponse,
  DiagnoseResponse,
  DiagnosticReport,
  MarketContextSummary,
  PaperApproveOutcome,
  PaperStatus,
  PaperStepSummary,
  PitfallCheckResult,
  ProfileDescriptor,
  SafetyReport,
  SnapshotManifest,
  StatusData,
  StrategyInfo,
  TrialRecordResponse,
} from "./schemas.js";

export interface MockBridgeScenarioConfig {
  forceSafetyErrors?: Array<{ code: string; line: number; message: string }>;
  diagnoseSequence?: DiagnoseResponse[];
}

export function buildMockDiagnoseResponse(overrides: {
  strategyName?: string;
  profileName?: string;
  overallSeverity?: "pass" | "warn" | "fail";
  totalReturnPct?: number;
  benchmarkReturnPct?: number;
  sharpeRatio?: number;
  maxDrawdownPct?: number;
  totalTrades?: number;
  feeDragPct?: number;
  trialsCount?: number;
  checks?: PitfallCheckResult[];
}): DiagnoseResponse {
  const totalReturn = overrides.totalReturnPct ?? 14.5;
  const benchReturn = overrides.benchmarkReturnPct ?? 10.2;
  const sharpe = overrides.sharpeRatio ?? 1.25;
  const maxDd = overrides.maxDrawdownPct ?? 8.4;
  const trades = overrides.totalTrades ?? 16;
  const feeDrag = overrides.feeDragPct ?? 0.42;
  const trials = overrides.trialsCount ?? 1;

  const checks: PitfallCheckResult[] = overrides.checks ?? [
    {
      check_name: "prefix_invariance_lookahead",
      title: "Dynamic Prefix-Invariance Look-Ahead Check",
      severity: "pass",
      score: 1.0,
      summary: "Decisions are 100% invariant across truncated prefixes (no look-ahead detected).",
      plain_explanation: "No future data leaked.",
      suggestion: "",
      evidence: {},
    },
    {
      check_name: "benchmark_beat",
      title: "Buy & Hold Benchmark Comparison",
      severity: totalReturn >= benchReturn ? "pass" : "warn",
      score: Number((totalReturn - benchReturn).toFixed(2)),
      summary: `Strategy ${totalReturn.toFixed(2)}% vs B&H ${benchReturn.toFixed(2)}%.`,
      plain_explanation: "Compared net of fees against passive Buy & Hold.",
      suggestion: totalReturn >= benchReturn ? "" : "Improve risk-adjusted capture.",
      evidence: {},
    },
    {
      check_name: "walk_forward_oos",
      title: "Walk-Forward Out-of-Sample (OOS) Decay",
      severity: "pass",
      score: 0.9,
      summary: "Consistent IS/OOS behavior.",
      plain_explanation: "OOS Sharpe held up.",
      suggestion: "",
      evidence: {},
    },
    {
      check_name: "parameter_sensitivity",
      title: "Parameter Sensitivity (Overfit Cliff) Check",
      severity: "pass",
      score: sharpe,
      summary: "Stable across +-20% parameter nudges.",
      plain_explanation: "No fragile cliff.",
      suggestion: "",
      evidence: {},
    },
    {
      check_name: "cost_stress",
      title: "Fee & Slippage Stress Test (1x / 2x / 3x)",
      severity: "pass",
      score: totalReturn * 0.85,
      summary: "Friction resilient across 2x and 3x costs.",
      plain_explanation: "Low turnover preserves edge.",
      suggestion: "",
      evidence: {},
    },
    {
      check_name: "profit_concentration",
      title: "Profit Concentration & Tail Fragility",
      severity: "pass",
      score: 28.0,
      summary: "Well-distributed returns.",
      plain_explanation: "Returns spread across multiple trades.",
      suggestion: "",
      evidence: {},
    },
    {
      check_name: "rule_risk_clipping",
      title: "Market Rule & HardRiskGate Clipping Audit",
      severity: "pass",
      score: 0.0,
      summary: "All orders passed market profile rules.",
      plain_explanation: "Zero conflicts.",
      suggestion: "",
      evidence: {},
    },
  ];

  const passed = checks.filter((c) => c.severity === "pass").length;
  const warned = checks.filter((c) => c.severity === "warn").length;
  const failed = checks.filter((c) => c.severity === "fail").length;
  const overall = overrides.overallSeverity ?? (failed > 0 ? "fail" : warned > 0 ? "warn" : "pass");

  const report: DiagnosticReport = {
    report_id: `diag_mock_${trials}`,
    backtest_run_id: `bt_mock_${trials}`,
    strategy_name: overrides.strategyName ?? "MockTrendStrategy",
    profile_name: overrides.profileName ?? "us_small_cash",
    overall_severity: overall,
    passed_count: passed,
    warn_count: warned,
    fail_count: failed,
    metrics: {
      total_return_pct: totalReturn,
      cagr_pct: totalReturn,
      annualized_volatility_pct: 14.2,
      sharpe_ratio: sharpe,
      sortino_ratio: sharpe * 1.3,
      calmar_ratio: maxDd > 0 ? totalReturn / maxDd : 0,
      max_drawdown_pct: maxDd,
      max_drawdown_duration_days: 18,
      win_rate_pct: 56.0,
      profit_factor: 1.65,
      total_trades: trades,
      closed_trades: Math.floor(trades / 2),
      turnover_ratio: 2.1,
      total_fees: 18.5,
      total_slippage: 23.5,
      fee_drag_pct: feeDrag,
      benchmark_return_pct: benchReturn,
      excess_return_pct: Number((totalReturn - benchReturn).toFixed(2)),
      deflated_sharpe_ratio: 0.78,
      trials_count: trials,
    },
    checks,
    trials_count: trials,
    multiple_testing_warning: trials >= 5 ? `Anti-p-hacking alert: ${trials} trials.` : null,
    created_at: new Date().toISOString(),
  };

  return {
    report,
    summary_text: `Mock Diagnostic (${overall.toUpperCase()}): return ${totalReturn}%, Sharpe ${sharpe}`,
    assets: ["us:AAPL"],
    start_date: "2024-01-02",
    end_date: "2025-06-30",
    data_sources: { "us:AAPL": "mock" },
    equity_sparkline: [10000, 10200, 10150, 10500, 10850, 11100, 11450],
  };
}

export class MockQuantBridge implements QuantEngineBridge {
  public readonly callLog: Array<{ tool: string; args: Record<string, unknown> }> = [];
  private diagnoseIndex = 0;
  private trialCounter = 0;
  private readonly scenario: MockBridgeScenarioConfig;
  private readonly accounts = new Map<string, PaperStatus>();
  private readonly approvals = new Map<string, Record<string, unknown>>();

  constructor(scenario: MockBridgeScenarioConfig = {}) {
    this.scenario = scenario;
  }

  async connect(): Promise<StatusData> {
    return this.status();
  }

  async close(): Promise<void> {}

  async callRawTool(toolName: string, args: Record<string, unknown>): Promise<unknown> {
    this.callLog.push({ tool: toolName, args });
    switch (toolName) {
      case "yquant_status":
        return this.status();
      case "list_profiles":
        return this.listProfiles();
      case "create_snapshot":
        return this.createSnapshot(args as unknown as CreateSnapshotArgs);
      case "inspect_market_context":
        return this.inspectMarketContext(args as unknown as InspectMarketContextArgs);
      case "list_strategies":
        return this.listStrategies();
      case "validate_strategy_code":
        return this.validateStrategyCode(String(args.source_code ?? ""));
      case "run_backtest":
        return this.runBacktest(args as unknown as RunBacktestArgs);
      case "diagnose_strategy":
        return this.diagnoseStrategy(args as unknown as DiagnoseStrategyArgs);
      case "record_experiment_trial":
        return this.recordExperimentTrial(args as unknown as RecordTrialArgs);
      case "paper_status":
        return this.paperStatus(String(args.account_id ?? "default"));
      case "paper_step":
        return this.paperStep(args as unknown as PaperStepArgs);
      case "paper_approve":
        return this.paperApprove(args as unknown as PaperApproveArgs);
      default:
        throw new Error(`Unknown mock tool '${toolName}'`);
    }
  }

  async status(): Promise<StatusData> {
    return {
      yquant_version: "0.1.0",
      yquoter_version: "0.5.0",
      python_version: "3.10.20",
      db_path: ":mock:",
      snapshot_dir: ":mock:",
      allow_live_trading: false,
      profiles: ["us_small_cash", "us_margin_pdt", "cn_ashare_t1", "hk_lot"],
      recent_snapshots: ["mock_snap"],
    };
  }

  async listProfiles(): Promise<ProfileDescriptor[]> {
    return [
      {
        name: "us_small_cash",
        market: "us",
        currency: "USD",
        description: "US retail cash account with T+1 settled-cash GFV guard.",
        allow_fractional: true,
        buy_lot_size: 1,
        sell_lot_size: 1,
        allow_short: false,
        t_plus_share_lock: 0,
        t_plus_cash_settlement: 1,
        slippage_bps: 5,
      },
      {
        name: "cn_ashare_t1",
        market: "cn",
        currency: "CNY",
        description: "China A-share profile with T+1 share lock and 100-share lots.",
        allow_fractional: false,
        buy_lot_size: 100,
        sell_lot_size: 100,
        allow_short: false,
        t_plus_share_lock: 1,
        t_plus_cash_settlement: 0,
        slippage_bps: 8,
      },
    ];
  }

  async createSnapshot(args: CreateSnapshotArgs): Promise<SnapshotManifest> {
    this.callLog.push({ tool: "create_snapshot", args: { ...args } });
    return {
      snapshot_id: args.snapshot_id ?? "mock_snap_1",
      created_at: new Date().toISOString(),
      assets: args.symbols.split(",").map((s) => s.trim()),
      start_date: args.start_date,
      end_date: args.end_date ?? "2025-06-30",
      timeframe: "1d",
      price_basis: "forward_adjusted",
      bar_count: 380,
      filing_count: 4,
      sources: { [args.symbols]: "mock" },
      sha256: "mock_sha256_deadbeef",
    };
  }

  async inspectMarketContext(args: InspectMarketContextArgs): Promise<MarketContextSummary> {
    this.callLog.push({ tool: "inspect_market_context", args: { ...args } });
    const sym = (args.symbols ?? "us:AAPL").split(",")[0].trim();
    const effectiveEnd = args.as_of ?? args.end_date ?? "2025-06-30";
    return {
      snapshot_id: args.snapshot_id ?? "mock_snap_1",
      as_of: effectiveEnd,
      strict_pit: args.strict_pit ?? false,
      start_date: args.start_date ?? "2024-01-02",
      end_date: effectiveEnd,
      trading_days: 380,
      price_basis: "forward_adjusted",
      excluded_estimated_financials: 0,
      warnings: [],
      assets: {
        [sym]: {
          bars: 380,
          suspended_days: 0,
          start_close: 100,
          end_close: 118,
          total_return_pct: 18.0,
          annualized_volatility_pct: 22.5,
          max_drawdown_pct: 14.2,
          avg_daily_dollar_volume: 150_000_000,
          regime: "uptrend",
          data_source: "mock",
          recent_filings: [{ form_type: "10-Q", filing_date: "2025-05-01", report_date: "2025-03-31" }],
        },
      },
    };
  }

  async listStrategies(): Promise<StrategyInfo[]> {
    return [
      {
        name: "sma_cross",
        class_name: "SMACrossStrategy",
        description: "Dual SMA crossover trend strategy.",
        default_params: { fast: 10, slow: 30, weight: 0.9 },
      },
    ];
  }

  async validateStrategyCode(sourceCode: string): Promise<SafetyReport> {
    this.callLog.push({ tool: "validate_strategy_code", args: { length: sourceCode.length } });
    if (this.scenario.forceSafetyErrors && this.scenario.forceSafetyErrors.length > 0) {
      return {
        is_safe: false,
        errors: this.scenario.forceSafetyErrors,
        warnings: [],
        strategy_classes: [],
      };
    }
    if (sourceCode.includes("import os") || sourceCode.includes(".shift(-")) {
      return {
        is_safe: false,
        errors: [
          {
            code: sourceCode.includes("import os") ? "FORBIDDEN_IMPORT" : "STATIC_LOOKAHEAD_SHIFT",
            line: 1,
            message: "Blocked by AST safety check.",
          },
        ],
        warnings: [],
        strategy_classes: [],
      };
    }
    const match = sourceCode.match(/class\s+(\w+)\s*\(/);
    return {
      is_safe: true,
      errors: [],
      warnings: [],
      strategy_classes: [match ? match[1] : "GeneratedStrategy"],
    };
  }

  async runBacktest(args: RunBacktestArgs): Promise<BacktestResponse> {
    this.callLog.push({ tool: "run_backtest", args: { ...args } });
    const diag = buildMockDiagnoseResponse({
      strategyName: args.strategy ?? "MockStrategy",
      profileName: args.profile ?? "us_small_cash",
    });
    return {
      run_id: diag.report.backtest_run_id,
      strategy_name: diag.report.strategy_name,
      strategy_params: {},
      assets: diag.assets,
      start_date: diag.start_date,
      end_date: diag.end_date,
      profile_name: diag.report.profile_name,
      fill_policy: "next_open",
      price_basis: "forward_adjusted",
      data_sources: diag.data_sources,
      snapshot_id: args.snapshot_id ?? "mock_snap_1",
      metrics: diag.report.metrics,
      equity_curve: [
        { trade_date: "2024-01-02", equity: 10000, drawdown_pct: 0 },
        { trade_date: "2025-06-30", equity: 11450, drawdown_pct: 2.1 },
      ],
      recent_fills: [],
    };
  }

  async diagnoseStrategy(args: DiagnoseStrategyArgs): Promise<DiagnoseResponse> {
    this.callLog.push({ tool: "diagnose_strategy", args: { ...args } });
    this.trialCounter += 1;
    const seq = this.scenario.diagnoseSequence;
    if (seq && seq.length > 0) {
      const idx = Math.min(this.diagnoseIndex, seq.length - 1);
      this.diagnoseIndex += 1;
      return seq[idx];
    }
    return buildMockDiagnoseResponse({
      strategyName: args.strategy ?? "GeneratedStrategy",
      profileName: args.profile ?? "us_small_cash",
      trialsCount: this.trialCounter,
    });
  }

  async recordExperimentTrial(args: RecordTrialArgs): Promise<TrialRecordResponse> {
    this.trialCounter += 1;
    return {
      trial_id: `trial_mock_${this.trialCounter}`,
      experiment_key: args.experiment_key,
      trials_count: this.trialCounter,
    };
  }

  async paperCreateAccount(
    accountId: string,
    profile = "us_small_cash",
    initialCash = 10000
  ): Promise<Record<string, unknown>> {
    const status: PaperStatus = {
      account_id: accountId,
      profile_name: profile,
      base_currency: profile === "cn_ashare_t1" ? "CNY" : "USD",
      equity: initialCash,
      settled_cash: initialCash,
      unsettled_cash: 0,
      market_value: 0,
      drawdown_pct: 0,
      realized_pnl: 0,
      total_fees_paid: 0,
      positions: [],
      pending_approvals: [],
      recent_fills: [],
    };
    this.accounts.set(accountId, status);
    return status;
  }

  async paperStatus(accountId: string): Promise<PaperStatus> {
    return (
      this.accounts.get(accountId) ?? {
        account_id: accountId,
        profile_name: "us_small_cash",
        base_currency: "USD",
        equity: 10000,
        settled_cash: 10000,
        unsettled_cash: 0,
        market_value: 0,
        drawdown_pct: 0,
        realized_pnl: 0,
        total_fees_paid: 0,
        positions: [],
        pending_approvals: [...this.approvals.values()],
        recent_fills: [],
      }
    );
  }

  async paperStep(args: PaperStepArgs): Promise<PaperStepSummary> {
    this.callLog.push({ tool: "paper_step", args: { ...args } });
    const approval = {
      approval_id: "apr_mock_001",
      account_id: args.account_id,
      status: "pending",
      order: { asset: "us:AAPL", side: "buy", qty: 10, reference_price: 200 },
    };
    if (args.require_approval !== false) {
      this.approvals.set(approval.approval_id, approval);
    }
    return {
      account_id: args.account_id,
      profile_name: "us_small_cash",
      strategy_name: args.strategy,
      trade_date: args.as_of ?? "2025-06-30",
      fill_policy: args.fill_policy ?? "next_open",
      intents_emitted: 1,
      pending_intents_queued: args.fill_policy === "same_close" ? 0 : 1,
      pending_intents_executed: 0,
      skipped_duplicate: false,
      fills: [],
      pending_approvals: args.require_approval !== false ? [approval] : [],
      rejected_evaluations: [],
      equity: 10000,
      settled_cash: 10000,
      unsettled_cash: 0,
      market_value: 0,
      drawdown_pct: 0,
    };
  }

  async paperApprove(args: PaperApproveArgs): Promise<PaperApproveOutcome> {
    this.callLog.push({ tool: "paper_approve", args: { ...args } });
    const existing = this.approvals.get(args.approval_id) ?? { approval_id: args.approval_id };
    this.approvals.delete(args.approval_id);
    return {
      approval: { ...existing, status: args.approve !== false ? "approved" : "rejected" },
      fill: args.approve !== false ? { fill_id: "fill_mock_1", qty: 10, price: 200 } : null,
    };
  }
}
