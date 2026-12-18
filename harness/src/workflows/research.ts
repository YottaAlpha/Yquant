// harness/src/workflows/research.ts
// Copyright 2026 YottaAlpha
// Licensed under the Apache License, Version 2.0

/**
 * Multi-Agent Quant Research & Beginner Coaching Workflow.
 *
 * State Machine:
 *   intake -> context_analyst -> strategy_architect -> ast_safety_gate
 *     -> deterministic_audit (Python MCP 7-point PitfallDetector)
 *     -> critic_coach -> citation_grounder -> (bounded refine loop | final_verdict)
 */

import crypto from "node:crypto";
import { z } from "zod";
import type {
  DiagnoseResponse,
  MarketContextSummary,
  QuantEngineBridge,
  SafetyReport,
  YquoterBridge,
} from "../bridge/index.js";
import {
  BudgetTracker,
  type CompactRoundSummary,
  GraphRunner,
  type GraphRunOutcome,
  type HarnessTraceEvent,
  ScopedToolExecutor,
  SessionStore,
  StagnationDetector,
  buildCompactedHistory,
  computeSimpleLineDiff,
  verifyCritiqueGrounding,
} from "../core/index.js";
import { type LLMProvider, completeStructured } from "../llm/index.js";

// ----------------------------------------------------------------------
// Versioned Prompt Registry (tracked in traces for prompt A/B evals)
// ----------------------------------------------------------------------

export const PROMPT_VERSIONS = {
  contextAnalyst: "context_analyst_v1",
  strategyArchitect: "strategy_architect_v1",
  criticCoach: "critic_coach_v1",
} as const;

// ----------------------------------------------------------------------
// Typed Handoff Schemas Between Agent Roles
// ----------------------------------------------------------------------

export const MarketContextBriefSchema = z.object({
  regime_summary: z.string(),
  key_risks: z.array(z.string()).default([]),
  profile_constraints: z.array(z.string()).default([]),
  recommended_style: z.string(),
});

export const StrategyDraftSchema = z.object({
  strategy_name: z.string().min(1),
  thesis: z.string(),
  plain_explanation: z.string(),
  source_code: z.string().min(20),
  expected_turnover: z.enum(["low", "medium", "high"]).default("low"),
});

export const CoachCritiqueSchema = z.object({
  verdict: z.enum(["PASS", "REVISE", "REJECT"]),
  headline: z.string(),
  beginner_feedback: z.string(),
  cited_metrics: z
    .object({
      total_return_pct: z.number().optional(),
      benchmark_return_pct: z.number().optional(),
      sharpe_ratio: z.number().optional(),
      max_drawdown_pct: z.number().optional(),
      total_trades: z.number().optional(),
      fee_drag_pct: z.number().optional(),
    })
    .default({}),
  acknowledged_failed_checks: z.array(z.string()).default([]),
  strengths: z.array(z.string()).default([]),
  weaknesses: z.array(z.string()).default([]),
  revision_hypothesis: z.string().default(""),
});

export type MarketContextBrief = z.infer<typeof MarketContextBriefSchema>;
export type StrategyDraft = z.infer<typeof StrategyDraftSchema>;
export type CoachCritique = z.infer<typeof CoachCritiqueSchema>;

export interface FrozenEvidenceBundle {
  as_of: string;
  strict_pit: boolean;
  market_context: Record<string, unknown>;
  yquoter_supplement: Record<string, unknown>;
  evidence_sha256: string;
}

function canonicalizeValue(value: unknown): unknown {
  if (Array.isArray(value)) {
    return value.map(canonicalizeValue);
  }
  if (value !== null && typeof value === "object") {
    const sorted: Record<string, unknown> = {};
    for (const key of Object.keys(value as Record<string, unknown>).sort()) {
      const v = (value as Record<string, unknown>)[key];
      if (v !== undefined) {
        sorted[key] = canonicalizeValue(v);
      }
    }
    return sorted;
  }
  return value;
}

export function canonicalJson(value: unknown): string {
  return JSON.stringify(canonicalizeValue(value));
}

export function sha256Hex(text: string): string {
  return crypto.createHash("sha256").update(text, "utf8").digest("hex");
}

function extractIsoDate(record: Record<string, unknown>, dateFields: string[]): string | null {
  for (const field of dateFields) {
    const raw = record[field];
    if (typeof raw !== "string" || !raw.trim()) {
      continue;
    }
    const trimmed = raw.trim();
    const match = trimmed.match(/^(\d{4}-\d{2}-\d{2})/);
    if (match) {
      return match[1];
    }
    const parsed = Date.parse(trimmed);
    if (!Number.isNaN(parsed)) {
      return new Date(parsed).toISOString().slice(0, 10);
    }
  }
  return null;
}

export function filterRecordsByAsOf(
  records: unknown,
  asOfIso: string,
  dateFields: string[],
  strictPit: boolean
): Array<Record<string, unknown>> {
  if (!Array.isArray(records)) {
    return [];
  }
  const kept: Array<Record<string, unknown>> = [];
  for (const item of records) {
    if (!item || typeof item !== "object" || Array.isArray(item)) {
      continue;
    }
    const rec = item as Record<string, unknown>;
    const itemDate = extractIsoDate(rec, dateFields);
    if (itemDate === null) {
      if (!strictPit) {
        kept.push(rec);
      }
      continue;
    }
    if (itemDate <= asOfIso) {
      kept.push(rec);
    }
  }
  kept.sort((a, b) => canonicalJson(a).localeCompare(canonicalJson(b)));
  return kept;
}

function buildFrozenEvidenceBundle(
  raw: MarketContextSummary,
  yquoterSupplement: Record<string, unknown>,
  asOf: string,
  strictPit: boolean
): FrozenEvidenceBundle {
  // Exclude volatile snapshot_id so identical cutoff-bounded evidence hashes identically across snapshots.
  const { snapshot_id: _ignoredSnapshotId, ...stableMarketContext } = raw;
  const payload = {
    as_of: asOf,
    strict_pit: strictPit,
    market_context: canonicalizeValue(stableMarketContext) as Record<string, unknown>,
    yquoter_supplement: canonicalizeValue(yquoterSupplement) as Record<string, unknown>,
  };
  return {
    ...payload,
    evidence_sha256: sha256Hex(canonicalJson(payload)),
  };
}

export interface ResearchState extends Record<string, unknown> {
  sessionId: string;
  idea: string;
  symbols: string;
  startDate: string;
  endDate: string;
  researchAsOf: string;
  strictPit: boolean;
  profile: string;
  initialCash: number;
  useMockData: boolean;
  mockRegime?: string;
  snapshotId?: string;
  marketContextRaw?: MarketContextSummary;
  yquoterResearchSupplement?: Record<string, unknown>;
  frozenEvidence?: FrozenEvidenceBundle;
  contextPromptSha256?: string;
  architectPromptSha256?: string;
  contextBrief?: MarketContextBrief;
  round: number;
  maxRounds: number;
  astRepairAttempts: number;
  maxAstRepairs: number;
  groundingRepairAttempts: number;
  currentDraft?: StrategyDraft;
  previousCode?: string;
  lastCodeDiff: string[];
  lastSafetyReport?: SafetyReport;
  lastDiagnostic?: DiagnoseResponse;
  lastCritique?: CoachCritique;
  groundingMismatches: string[];
  compactedRounds: CompactRoundSummary[];
  finalStatus?: "PASS" | "REVISE" | "REJECT" | "STOPPED";
  stopNote?: string;
}

export interface ResearchRequest {
  idea: string;
  symbols: string;
  startDate: string;
  endDate?: string;
  asOf?: string;
  strictPit?: boolean;
  profile?: string;
  initialCash?: number;
  maxRounds?: number;
  snapshotId?: string;
  useMockData?: boolean;
  mockRegime?: string;
  sessionId?: string;
}

export interface ResearchRunDependencies {
  bridge: QuantEngineBridge;
  yquoter?: YquoterBridge | null;
  llm: LLMProvider;
  budget?: BudgetTracker;
  sessionStore?: SessionStore;
  onEvent?: (event: HarnessTraceEvent) => void;
}

function buildContextPrompt(
  evidence: FrozenEvidenceBundle,
  idea: string,
  profile: string
): string {
  const blocks = [
    `User trading idea: ${idea}`,
    `Target profile: ${profile}`,
    `Research as-of cutoff: ${evidence.as_of} (strict_pit=${evidence.strict_pit}, evidence_sha256=${evidence.evidence_sha256})`,
    `Deterministic Yquant market context JSON:\n${JSON.stringify(evidence.market_context, null, 2)}`,
  ];
  if (Object.keys(evidence.yquoter_supplement).length > 0) {
    blocks.push(
      `Federated Yquoter Fundamental & Catalyst Research (strictly filtered <= ${evidence.as_of}):\n${JSON.stringify(
        evidence.yquoter_supplement,
        null,
        2
      )}`
    );
  }
  blocks.push(
    "Return JSON with fields: regime_summary, key_risks[], profile_constraints[], recommended_style."
  );
  return blocks.join("\n\n");
}

function buildArchitectPrompt(state: ResearchState): string {
  const sections: string[] = [
    `User trading idea: ${state.idea}`,
    `Symbols: ${state.symbols} | Profile: ${state.profile} | Initial Cash: ${state.initialCash}`,
    `Market Context Brief:\n${JSON.stringify(state.contextBrief ?? {}, null, 2)}`,
    `Prior Research Rounds (Compacted):\n${buildCompactedHistory(state.compactedRounds)}`,
  ];

  if (state.lastSafetyReport && !state.lastSafetyReport.is_safe) {
    sections.push(
      `CRITICAL: Your previous code failed ASTSafetyGate with errors:\n${JSON.stringify(
        state.lastSafetyReport.errors,
        null,
        2
      )}\nFix ALL safety errors. Only import allowed modules (yquant, math, numpy, pandas). Never use .shift(-k) or forbidden builtins.`
    );
  } else if (state.lastCritique) {
    sections.push(
      `Critic Coach Feedback from Round ${state.round - 1}:\n` +
        `Verdict: ${state.lastCritique.verdict}\n` +
        `Weaknesses: ${state.lastCritique.weaknesses.join("; ")}\n` +
        `Revision Hypothesis to test: ${state.lastCritique.revision_hypothesis}`
    );
  }

  sections.push(
    [
      "Write a clean, beginner-readable Python strategy subclassing `yq.Strategy` (import yquant as yq).",
      "Requirements:",
      "- Declare tunable numeric parameters as plain class attributes (e.g., fast = 10, slow = 30).",
      "- Use PIT-safe ctx helpers: ctx.ma(), ctx.ema(), ctx.rsi(), ctx.boll(), ctx.atr(), ctx.roc(), ctx.cross_above(), ctx.cross_below().",
      "- Use ctx.target_weight(), ctx.sell_all(), and ctx.record() with clear reason strings.",
      "- Never use .shift(-k), os/sys/requests, or look-ahead logic.",
      "Return ONLY JSON: { strategy_name, thesis, plain_explanation, source_code, expected_turnover }.",
    ].join("\n")
  );
  return sections.join("\n\n");
}

function buildCriticPrompt(state: ResearchState): string {
  const diag = state.lastDiagnostic!;
  const sections = [
    `Strategy Name: ${state.currentDraft?.strategy_name}`,
    `Thesis: ${state.currentDraft?.thesis}`,
    `Profile: ${state.profile} | Round ${state.round} of ${state.maxRounds}`,
    `Deterministic 7-Point DiagnosticReport JSON (GROUND TRUTH — DO NOT INVENT NUMBERS):\n${JSON.stringify(
      diag.report,
      null,
      2
    )}`,
  ];
  if (state.groundingMismatches.length > 0) {
    sections.push(
      `CRITICAL GROUNDING ERROR ON PREVIOUS CRITIQUE:\n${state.groundingMismatches.join("\n")}\n` +
        "Copy the exact numbers from DiagnosticReport.metrics into cited_metrics and acknowledge every FAIL check in acknowledged_failed_checks. Never output PASS if any pitfall check has severity 'fail'."
    );
  }
  sections.push(
    "Return ONLY JSON: { verdict ('PASS'|'REVISE'|'REJECT'), headline, beginner_feedback, " +
      "cited_metrics: { total_return_pct, benchmark_return_pct, sharpe_ratio, max_drawdown_pct, total_trades, fee_drag_pct }, " +
      "acknowledged_failed_checks: string[], strengths: string[], weaknesses: string[], revision_hypothesis: string }."
  );
  return sections.join("\n\n");
}

export async function runResearchWorkflow(
  request: ResearchRequest,
  deps: ResearchRunDependencies
): Promise<GraphRunOutcome<ResearchState>> {
  const sessionId =
    request.sessionId ?? `res_${crypto.randomBytes(4).toString("hex")}_${Date.now().toString(36)}`;
  const budget = deps.budget ?? new BudgetTracker({ maxRounds: request.maxRounds ?? 3 });
  const stagnation = new StagnationDetector();
  const scoped = new ScopedToolExecutor(
    deps.bridge,
    (log) => {
      budget.recordToolCall();
      deps.onEvent?.({
        timestamp: new Date().toISOString(),
        sessionId,
        type: "tool_call",
        role: log.role,
        summary: `${log.toolName} (${log.ok ? "ok" : "err"}, ${log.latencyMs}ms)`,
        data: { ...log },
      });
    },
    deps.yquoter ?? null
  );

  const runner = new GraphRunner<ResearchState>({ maxTransitions: 40 });

  // Node 1: Intake & immutable snapshot pinning
  runner.addNode("intake", async (state, ctx) => {
    let snapshotId = state.snapshotId;
    if (!snapshotId) {
      const snap = (await scoped.invoke("context_analyst", "create_snapshot", {
        symbols: state.symbols,
        start_date: state.startDate,
        end_date: state.endDate,
        profile: state.profile,
        use_mock: state.useMockData,
        mock_regime: state.mockRegime,
      })) as { snapshot_id: string };
      snapshotId = snap.snapshot_id;
    }
    const rawContext = (await scoped.invoke("context_analyst", "inspect_market_context", {
      snapshot_id: snapshotId,
      profile: state.profile,
      as_of: state.researchAsOf,
      strict_pit: state.strictPit,
    })) as MarketContextSummary;

    // Optional federated Yquoter enrichment strictly bounded by researchAsOf cutoff.
    const yquoterSupplement: Record<string, unknown> = {};
    if (deps.yquoter) {
      const symbolList = state.symbols
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean)
        .slice(0, 3);
      for (const rawSym of symbolList) {
        const [mkt, code] = rawSym.includes(":")
          ? rawSym.split(":", 2)
          : [state.profile.startsWith("cn") ? "cn" : state.profile.startsWith("hk") ? "hk" : "us", rawSym];
        const entry: Record<string, unknown> = {};
        try {
          entry.profile = await scoped.invoke("context_analyst", "stock_profile", {
            market: mkt.toLowerCase(),
            code: code.toUpperCase(),
            compact: true,
          });
        } catch {
          // Non-fatal: proceed with available tools.
        }
        try {
          const rawNews = await scoped.invoke("context_analyst", "stock_news", {
            market: mkt.toLowerCase(),
            code: code.toUpperCase(),
            limit: 10,
          });
          entry.news = filterRecordsByAsOf(
            rawNews,
            state.researchAsOf,
            ["published_at", "publish_time", "date", "time", "datetime"],
            state.strictPit
          );
        } catch {
          // Non-fatal.
        }
        if (mkt.toLowerCase() === "us") {
          try {
            const rawFilings = await scoped.invoke("context_analyst", "stock_filings", {
              market: "us",
              code: code.toUpperCase(),
              form_types: "10-K,10-Q,8-K",
              limit: 10,
            });
            entry.filings = filterRecordsByAsOf(
              rawFilings,
              state.researchAsOf,
              ["filing_date", "available_at", "date"],
              state.strictPit
            );
          } catch {
            // Non-fatal.
          }
        }
        if (Object.keys(entry).length > 0) {
          yquoterSupplement[`${mkt.toLowerCase()}:${code.toUpperCase()}`] = entry;
        }
      }
    }

    const frozenEvidence = buildFrozenEvidenceBundle(
      rawContext,
      yquoterSupplement,
      state.researchAsOf,
      state.strictPit
    );

    ctx.emit({
      type: "checkpoint",
      node: "intake",
      role: "context_analyst",
      summary:
        `Frozen evidence '${frozenEvidence.evidence_sha256.slice(0, 12)}' ` +
        `(as_of=${state.researchAsOf}, strict_pit=${state.strictPit}, ${rawContext.trading_days} days)` +
        (Object.keys(yquoterSupplement).length > 0 ? " + Yquoter PIT filings/news." : "."),
      data: {
        snapshotId,
        asOf: state.researchAsOf,
        strictPit: state.strictPit,
        evidenceSha256: frozenEvidence.evidence_sha256,
      },
    });

    return {
      state: {
        ...state,
        snapshotId,
        marketContextRaw: rawContext,
        yquoterResearchSupplement: yquoterSupplement,
        frozenEvidence,
      },
      nextNode: "context_analyst",
    };
  });

  // Node 2: Context Analyst Agent (grounded regime & profile briefing)
  runner.addNode("context_analyst", async (state, ctx) => {
    const contextPrompt = buildContextPrompt(state.frozenEvidence!, state.idea, state.profile);
    const contextPromptSha256 = sha256Hex(contextPrompt);
    const res = await completeStructured(
      deps.llm,
      {
        roleTag: "context_analyst",
        systemPrompt:
          `You are Yquant's Context Analyst (${PROMPT_VERSIONS.contextAnalyst}). ` +
          "Summarize market regime, volatility, filings, news catalysts, and account constraints honestly from the frozen as-of evidence bundle.",
        messages: [
          {
            role: "user",
            content: contextPrompt,
          },
        ],
      },
      MarketContextBriefSchema,
      {
        stream: {
          onTextDelta: (delta) =>
            ctx.emit({
              type: "llm_delta",
              node: "context_analyst",
              role: "context_analyst",
              summary: delta,
            }),
        },
      }
    );
    ctx.budget.recordLLMUsage(res.usage);
    ctx.emit({
      type: "llm_complete",
      node: "context_analyst",
      role: "context_analyst",
      summary: `Context brief ready (${res.data.recommended_style}).`,
      data: {
        usage: res.usage,
        promptVersion: PROMPT_VERSIONS.contextAnalyst,
        promptSha256: contextPromptSha256,
        evidenceSha256: state.frozenEvidence?.evidence_sha256,
      },
    });
    return {
      state: { ...state, contextBrief: res.data, contextPromptSha256, round: 1, astRepairAttempts: 0 },
      nextNode: "strategy_architect",
    };
  });

  // Node 3: Strategy Architect Agent (generates readable annotated Python Strategy)
  runner.addNode("strategy_architect", async (state, ctx) => {
    const architectPrompt = buildArchitectPrompt(state);
    const architectPromptSha256 = sha256Hex(architectPrompt);
    const res = await completeStructured(
      deps.llm,
      {
        roleTag: "strategy_architect",
        systemPrompt:
          `You are Yquant's Strategy Architect (${PROMPT_VERSIONS.strategyArchitect}). ` +
          "Translate ideas into transparent, readable, PIT-safe yquant.Strategy Python code so beginners learn by reading.",
        messages: [{ role: "user", content: architectPrompt }],
      },
      StrategyDraftSchema,
      {
        stream: {
          onTextDelta: (delta) =>
            ctx.emit({
              type: "llm_delta",
              node: "strategy_architect",
              role: "strategy_architect",
              summary: delta,
            }),
        },
      }
    );
    ctx.budget.recordLLMUsage(res.usage);
    const diff = state.previousCode
      ? computeSimpleLineDiff(state.previousCode, res.data.source_code)
      : [];
    ctx.emit({
      type: "llm_complete",
      node: "strategy_architect",
      role: "strategy_architect",
      summary: `Drafted '${res.data.strategy_name}' (Round ${state.round}/${state.maxRounds}).`,
      data: {
        usage: res.usage,
        diffLines: diff.length,
        promptVersion: PROMPT_VERSIONS.strategyArchitect,
        promptSha256: architectPromptSha256,
      },
    });
    return {
      state: {
        ...state,
        currentDraft: res.data,
        architectPromptSha256,
        lastCodeDiff: diff,
      },
      nextNode: "ast_safety_gate",
    };
  });

  // Node 4: Deterministic AST Safety Gate (Python MCP validate_strategy_code)
  runner.addNode("ast_safety_gate", async (state, ctx) => {
    const code = state.currentDraft!.source_code;
    const report = (await scoped.invoke("strategy_architect", "validate_strategy_code", {
      source_code: code,
      dry_instantiate: true,
    })) as SafetyReport;

    ctx.emit({
      type: "safety_check",
      node: "ast_safety_gate",
      summary: report.is_safe
        ? `ASTSafetyGate PASSED (${report.strategy_classes.join(", ")})`
        : `ASTSafetyGate REJECTED (${report.errors.map((e) => e.code).join(", ")})`,
      data: { report },
    });

    if (!report.is_safe) {
      const repairs = state.astRepairAttempts + 1;
      if (repairs <= state.maxAstRepairs) {
        return {
          state: { ...state, lastSafetyReport: report, astRepairAttempts: repairs },
          nextNode: "strategy_architect",
        };
      }
      return {
        state: {
          ...state,
          lastSafetyReport: report,
          finalStatus: "STOPPED",
          stopNote: `Strategy code failed ASTSafetyGate after ${state.maxAstRepairs} repair attempts.`,
        },
        nextNode: null,
      };
    }

    return {
      state: { ...state, lastSafetyReport: report, astRepairAttempts: 0 },
      nextNode: "deterministic_audit",
    };
  });

  // Node 5: Deterministic Verification Oracle (Python MCP diagnose_strategy — 7-Point PitfallDetector)
  runner.addNode("deterministic_audit", async (state, ctx) => {
    const draft = state.currentDraft!;
    const diag = await deps.bridge.diagnoseStrategy({
      strategy: draft.strategy_name,
      snapshot_id: state.snapshotId,
      source_code: draft.source_code,
      profile: state.profile,
      initial_cash: state.initialCash,
      strict_pit: state.strictPit,
      record_trial: true,
    });
    ctx.budget.recordToolCall();

    ctx.emit({
      type: "diagnostic_complete",
      node: "deterministic_audit",
      summary:
        `7-Point Audit [${diag.report.overall_severity.toUpperCase()}]: ` +
        `Ret ${diag.report.metrics.total_return_pct.toFixed(2)}% vs B&H ${diag.report.metrics.benchmark_return_pct.toFixed(2)}%, ` +
        `Sharpe ${diag.report.metrics.sharpe_ratio.toFixed(2)}, MaxDD -${diag.report.metrics.max_drawdown_pct.toFixed(2)}% ` +
        `(Pass ${diag.report.passed_count} / Warn ${diag.report.warn_count} / Fail ${diag.report.fail_count})`,
      data: {
        overallSeverity: diag.report.overall_severity,
        metrics: diag.report.metrics,
        checks: diag.report.checks,
      },
    });

    return {
      state: { ...state, lastDiagnostic: diag, groundingRepairAttempts: 0, groundingMismatches: [] },
      nextNode: "critic_coach",
    };
  });

  // Node 6: Critic / Quant Coach Agent (adversarial beginner-friendly feedback)
  runner.addNode("critic_coach", async (state, ctx) => {
    const res = await completeStructured(
      deps.llm,
      {
        roleTag: "critic_coach",
        systemPrompt:
          `You are Yquant's Critic & Quant Coach (${PROMPT_VERSIONS.criticCoach}). ` +
          "Give blunt, honest, educational feedback grounded STRICTLY in DiagnosticReport JSON. " +
          "Never hide overfitting, look-ahead bias, or fee erosion.",
        messages: [{ role: "user", content: buildCriticPrompt(state) }],
      },
      CoachCritiqueSchema,
      {
        stream: {
          onTextDelta: (delta) =>
            ctx.emit({
              type: "llm_delta",
              node: "critic_coach",
              role: "critic_coach",
              summary: delta,
            }),
        },
      }
    );
    ctx.budget.recordLLMUsage(res.usage);
    ctx.emit({
      type: "llm_complete",
      node: "critic_coach",
      role: "critic_coach",
      summary: `Coach Verdict: ${res.data.verdict} — ${res.data.headline}`,
      data: { usage: res.usage, promptVersion: PROMPT_VERSIONS.criticCoach },
    });
    return {
      state: { ...state, lastCritique: res.data },
      nextNode: "citation_grounder",
    };
  });

  // Node 7: Programmatic Citation Grounding Verifier & Bounded Refine Controller
  runner.addNode("citation_grounder", async (state, ctx) => {
    const critique = state.lastCritique!;
    const report = state.lastDiagnostic!.report;
    const check = verifyCritiqueGrounding(critique, report);

    ctx.emit({
      type: "grounding_check",
      node: "citation_grounder",
      summary: check.grounded
        ? "Citation grounding PASSED (all numbers & failed checks verified against Python report)."
        : `Citation grounding FAILED (${check.mismatches.length} mismatch(es)).`,
      data: { ...check },
    });

    if (!check.grounded) {
      if (state.groundingRepairAttempts < 1) {
        return {
          state: {
            ...state,
            groundingMismatches: check.mismatches,
            groundingRepairAttempts: state.groundingRepairAttempts + 1,
          },
          nextNode: "critic_coach",
        };
      }
      // Enforce deterministic override if LLM still tries to PASS a failed report.
      const forcedVerdict = report.fail_count > 0 ? "REJECT" : critique.verdict;
      state = {
        ...state,
        lastCritique: { ...critique, verdict: forcedVerdict },
        groundingMismatches: check.mismatches,
      };
    }

    const finalCritique = state.lastCritique!;
    const failedChecks = report.checks.filter((c) => c.severity === "fail").map((c) => c.check_name);
    const roundSummary: CompactRoundSummary = {
      round: state.round,
      strategyName: state.currentDraft!.strategy_name,
      verdict: finalCritique.verdict,
      overallSeverity: report.overall_severity,
      totalReturnPct: report.metrics.total_return_pct,
      sharpeRatio: report.metrics.sharpe_ratio,
      maxDrawdownPct: report.metrics.max_drawdown_pct,
      failedChecks,
      keyTakeaway: finalCritique.revision_hypothesis || finalCritique.headline,
    };
    const updatedRounds = [...state.compactedRounds, roundSummary];

    const stag = stagnation.record({
      round: state.round,
      codeHash: StagnationDetector.hashCode(state.currentDraft!.source_code),
      failCount: report.fail_count,
      warnCount: report.warn_count,
      sharpeRatio: report.metrics.sharpe_ratio,
    });

    if (finalCritique.verdict === "PASS" || finalCritique.verdict === "REJECT") {
      return {
        state: {
          ...state,
          compactedRounds: updatedRounds,
          finalStatus: finalCritique.verdict,
        },
        nextNode: null,
      };
    }

    if (stag.stagnant) {
      return {
        state: {
          ...state,
          compactedRounds: updatedRounds,
          finalStatus: "STOPPED",
          stopNote: stag.reason,
        },
        nextNode: null,
      };
    }

    if (state.round >= state.maxRounds) {
      return {
        state: {
          ...state,
          compactedRounds: updatedRounds,
          finalStatus: "REVISE",
          stopNote: `Reached max refinement rounds (${state.maxRounds}) to prevent p-hacking.`,
        },
        nextNode: null,
      };
    }

    // Proceed to next bounded refinement round.
    return {
      state: {
        ...state,
        compactedRounds: updatedRounds,
        previousCode: state.currentDraft!.source_code,
        round: state.round + 1,
        astRepairAttempts: 0,
        groundingMismatches: [],
      },
      nextNode: "strategy_architect",
    };
  });

  const effectiveEndDate = request.endDate ?? "2025-06-30";
  const initialState: ResearchState = {
    sessionId,
    idea: request.idea,
    symbols: request.symbols,
    startDate: request.startDate,
    endDate: effectiveEndDate,
    researchAsOf: request.asOf ?? effectiveEndDate,
    strictPit: request.strictPit ?? true,
    profile: request.profile ?? "us_small_cash",
    initialCash: request.initialCash ?? 10000,
    useMockData: request.useMockData ?? false,
    mockRegime: request.mockRegime,
    snapshotId: request.snapshotId,
    round: 0,
    maxRounds: request.maxRounds ?? budget.limits.maxRounds,
    astRepairAttempts: 0,
    maxAstRepairs: 2,
    groundingRepairAttempts: 0,
    lastCodeDiff: [],
    groundingMismatches: [],
    compactedRounds: [],
  };

  return runner.run({
    sessionId,
    startNode: "intake",
    initialState,
    budget,
    sessionStore: deps.sessionStore,
    onEvent: deps.onEvent,
  });
}
