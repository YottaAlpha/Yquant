// harness/src/bridge/schemas.ts
// Copyright 2026 YottaAlpha
// Licensed under the Apache License, Version 2.0

/**
 * Zod runtime contracts matching Python Pydantic v2 JSON Schemas in contracts/schemas/.
 */

import { z } from "zod";

export const McpErrorEnvelopeSchema = z.object({
  status: z.literal("error"),
  error: z.string(),
});

export function createMcpEnvelopeSchema<T extends z.ZodTypeAny>(dataSchema: T) {
  return z.discriminatedUnion("status", [
    z
      .object({
        status: z.literal("ok"),
        data: dataSchema,
      })
      .passthrough(),
    McpErrorEnvelopeSchema,
  ]);
}

export const StatusDataSchema = z
  .object({
    yquant_version: z.string(),
    yquoter_version: z.string(),
    python_version: z.string(),
    db_path: z.string(),
    snapshot_dir: z.string(),
    allow_live_trading: z.boolean(),
    profiles: z.array(z.string()),
    recent_snapshots: z.array(z.string()),
  })
  .passthrough();

export const ProfileDescriptorSchema = z
  .object({
    name: z.string(),
    market: z.string(),
    currency: z.string(),
    description: z.string(),
    allow_fractional: z.boolean(),
    buy_lot_size: z.number(),
    sell_lot_size: z.number(),
    allow_short: z.boolean(),
    t_plus_share_lock: z.number(),
    t_plus_cash_settlement: z.number(),
    pdt_equity_threshold: z.number().nullable().optional(),
    pdt_max_day_trades_5d: z.number().nullable().optional(),
    slippage_bps: z.number(),
  })
  .passthrough();

export const SnapshotManifestSchema = z
  .object({
    snapshot_id: z.string(),
    created_at: z.string(),
    assets: z.array(z.string()),
    start_date: z.string(),
    end_date: z.string(),
    timeframe: z.string(),
    price_basis: z.string(),
    bar_count: z.number(),
    filing_count: z.number(),
    sources: z.record(z.string()),
    sha256: z.string(),
  })
  .passthrough();

export const MarketContextAssetSchema = z
  .object({
    bars: z.number(),
    suspended_days: z.number(),
    start_close: z.number(),
    end_close: z.number(),
    total_return_pct: z.number(),
    annualized_volatility_pct: z.number(),
    max_drawdown_pct: z.number(),
    avg_daily_dollar_volume: z.number(),
    regime: z.string(),
    data_source: z.string(),
    recent_filings: z.array(z.record(z.unknown())).default([]),
  })
  .passthrough();

export const MarketContextSummarySchema = z
  .object({
    snapshot_id: z.string().nullable().optional(),
    as_of: z.string().optional(),
    strict_pit: z.boolean().optional(),
    start_date: z.string(),
    end_date: z.string(),
    trading_days: z.number(),
    price_basis: z.string(),
    excluded_estimated_financials: z.number().optional(),
    warnings: z.array(z.string()).optional(),
    evidence_sha256: z.string().optional(),
    assets: z.record(MarketContextAssetSchema),
    profile: ProfileDescriptorSchema.optional(),
  })
  .passthrough();

export const StrategyInfoSchema = z
  .object({
    name: z.string(),
    class_name: z.string(),
    description: z.string(),
    default_params: z.record(z.unknown()),
  })
  .passthrough();

export const SafetyViolationSchema = z.object({
  code: z.string(),
  line: z.number(),
  message: z.string(),
});

export const SafetyReportSchema = z.object({
  is_safe: z.boolean(),
  errors: z.array(SafetyViolationSchema).default([]),
  warnings: z.array(SafetyViolationSchema).default([]),
  strategy_classes: z.array(z.string()).default([]),
});

export const PerformanceMetricsSchema = z
  .object({
    total_return_pct: z.number(),
    cagr_pct: z.number(),
    annualized_volatility_pct: z.number(),
    sharpe_ratio: z.number(),
    sortino_ratio: z.number(),
    calmar_ratio: z.number(),
    max_drawdown_pct: z.number(),
    max_drawdown_duration_days: z.number(),
    win_rate_pct: z.number(),
    profit_factor: z.number(),
    total_trades: z.number(),
    closed_trades: z.number(),
    turnover_ratio: z.number(),
    total_fees: z.number(),
    total_slippage: z.number(),
    fee_drag_pct: z.number(),
    benchmark_return_pct: z.number(),
    excess_return_pct: z.number(),
    deflated_sharpe_ratio: z.number().nullable().optional(),
    trials_count: z.number(),
  })
  .passthrough();

export const PitfallCheckResultSchema = z
  .object({
    check_name: z.string(),
    title: z.string(),
    severity: z.enum(["pass", "warn", "fail"]),
    score: z.number().nullable().optional(),
    summary: z.string(),
    plain_explanation: z.string(),
    suggestion: z.string(),
    evidence: z.record(z.unknown()).default({}),
  })
  .passthrough();

export const DiagnosticReportSchema = z
  .object({
    report_id: z.string(),
    backtest_run_id: z.string(),
    strategy_name: z.string(),
    profile_name: z.string(),
    overall_severity: z.enum(["pass", "warn", "fail"]),
    passed_count: z.number(),
    warn_count: z.number(),
    fail_count: z.number(),
    metrics: PerformanceMetricsSchema,
    checks: z.array(PitfallCheckResultSchema),
    trials_count: z.number(),
    multiple_testing_warning: z.string().nullable().optional(),
    created_at: z.string(),
  })
  .passthrough();

export const BacktestResponseSchema = z
  .object({
    run_id: z.string(),
    strategy_name: z.string(),
    strategy_params: z.record(z.unknown()).default({}),
    assets: z.array(z.string()),
    start_date: z.string(),
    end_date: z.string(),
    profile_name: z.string(),
    fill_policy: z.string(),
    price_basis: z.string(),
    data_sources: z.record(z.string()).default({}),
    snapshot_id: z.string().nullable().optional(),
    metrics: PerformanceMetricsSchema,
    equity_curve: z
      .array(
        z.object({
          trade_date: z.string(),
          equity: z.number(),
          drawdown_pct: z.number(),
        })
      )
      .default([]),
    recent_fills: z.array(z.record(z.unknown())).default([]),
  })
  .passthrough();

export const DiagnoseResponseSchema = z
  .object({
    report: DiagnosticReportSchema,
    summary_text: z.string(),
    assets: z.array(z.string()),
    start_date: z.string(),
    end_date: z.string(),
    data_sources: z.record(z.string()).default({}),
    equity_sparkline: z.array(z.number()).default([]),
    markdown_report: z.string().optional(),
  })
  .passthrough();

export const TrialRecordResponseSchema = z.object({
  trial_id: z.string(),
  experiment_key: z.string(),
  trials_count: z.number(),
});

export const PaperStatusSchema = z
  .object({
    account_id: z.string(),
    profile_name: z.string(),
    base_currency: z.string(),
    equity: z.number(),
    settled_cash: z.number(),
    unsettled_cash: z.number(),
    market_value: z.number(),
    drawdown_pct: z.number(),
    realized_pnl: z.number(),
    total_fees_paid: z.number(),
    positions: z.array(z.record(z.unknown())).default([]),
    pending_approvals: z.array(z.record(z.unknown())).default([]),
    recent_fills: z.array(z.record(z.unknown())).default([]),
  })
  .passthrough();

export const PaperStepSummarySchema = z
  .object({
    account_id: z.string(),
    profile_name: z.string(),
    strategy_name: z.string(),
    trade_date: z.string(),
    fill_policy: z.string().default("next_open"),
    intents_emitted: z.number(),
    pending_intents_queued: z.number().default(0),
    pending_intents_executed: z.number().default(0),
    skipped_duplicate: z.boolean().default(false),
    fills: z.array(z.record(z.unknown())).default([]),
    pending_approvals: z.array(z.record(z.unknown())).default([]),
    rejected_evaluations: z.array(z.record(z.unknown())).default([]),
    equity: z.number(),
    settled_cash: z.number(),
    unsettled_cash: z.number(),
    market_value: z.number(),
    drawdown_pct: z.number(),
  })
  .passthrough();

export const PaperApproveOutcomeSchema = z
  .object({
    approval: z.record(z.unknown()),
    fill: z.record(z.unknown()).nullable(),
  })
  .passthrough();

export type StatusData = z.infer<typeof StatusDataSchema>;
export type ProfileDescriptor = z.infer<typeof ProfileDescriptorSchema>;
export type SnapshotManifest = z.infer<typeof SnapshotManifestSchema>;
export type MarketContextSummary = z.infer<typeof MarketContextSummarySchema>;
export type StrategyInfo = z.infer<typeof StrategyInfoSchema>;
export type SafetyReport = z.infer<typeof SafetyReportSchema>;
export type PerformanceMetrics = z.infer<typeof PerformanceMetricsSchema>;
export type PitfallCheckResult = z.infer<typeof PitfallCheckResultSchema>;
export type DiagnosticReport = z.infer<typeof DiagnosticReportSchema>;
export type BacktestResponse = z.infer<typeof BacktestResponseSchema>;
export type DiagnoseResponse = z.infer<typeof DiagnoseResponseSchema>;
export type TrialRecordResponse = z.infer<typeof TrialRecordResponseSchema>;
export type PaperStatus = z.infer<typeof PaperStatusSchema>;
export type PaperStepSummary = z.infer<typeof PaperStepSummarySchema>;
export type PaperApproveOutcome = z.infer<typeof PaperApproveOutcomeSchema>;
