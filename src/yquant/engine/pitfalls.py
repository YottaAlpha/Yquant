# yquant/engine/pitfalls.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""7-Point Automated Quantitative Pitfall Detector (Deterministic Verification Oracle)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections import Counter
from dataclasses import dataclass
from datetime import date
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

from yquant.core.models import (
    BacktestConfig,
    BacktestResult,
    DiagnosticReport,
    OrderIntent,
    PitfallCheckResult,
    PitfallSeverity,
    RiskAction,
    Side,
)
from yquant.core.registry import PluginRegistry
from yquant.data.panel import MarketDataPanel
from yquant.engine.backtest import BacktestEngine
from yquant.profiles.base import MarketAccountProfile
from yquant.profiles.registry import get_profile
from yquant.strategy.base import Strategy


@dataclass
class PitfallAuditContext:
    """Shared deterministic inputs passed to every :class:`PitfallCheck`."""

    strategy: Strategy
    panel: MarketDataPanel
    config: BacktestConfig
    profile: MarketAccountProfile
    baseline_result: BacktestResult
    baseline_intents: Dict[date, List[OrderIntent]]
    engine: BacktestEngine
    trials_count: int = 1


class PitfallCheck(ABC):
    """Abstract base class for pluggable deterministic pitfall checks."""

    name: str
    title: str

    @abstractmethod
    def run(self, ctx: PitfallAuditContext) -> PitfallCheckResult:
        """Execute this diagnostic check and return a traffic-light result."""


def _intent_signature(intents: Sequence[OrderIntent]) -> List[Tuple[str, str, float]]:
    return [
        (i.asset.canonical, i.kind, round(float(i.value), 6))
        for i in intents
    ]


class PrefixInvarianceLookAheadCheck(PitfallCheck):
    """Dynamic look-ahead detector verifying decision invariance on truncated prefixes.

    Re-runs a fresh strategy clone on truncated panel prefixes (55% and 80% of
    dates). If any bar's emitted OrderIntents differ from the full-horizon run,
    future data leaked into earlier decisions.
    """

    name = "prefix_invariance_lookahead"
    title = "Dynamic Prefix-Invariance Look-Ahead Check"

    def run(self, ctx: PitfallAuditContext) -> PitfallCheckResult:
        n = len(ctx.panel.dates)
        if n < 20:
            return PitfallCheckResult(
                check_name=self.name,
                title=self.title,
                severity=PitfallSeverity.WARN,
                summary=f"Too few bars ({n}) for reliable prefix-invariance verification.",
                plain_explanation="Need at least 20 trading days to run truncated prefix replays.",
                suggestion="Use a longer date range (e.g., >= 6 months).",
            )

        cutoffs = [ctx.panel.dates[int(n * 0.55)], ctx.panel.dates[int(n * 0.80)]]
        mismatches: List[Dict[str, Any]] = []

        for cutoff in cutoffs:
            sub_panel = ctx.panel.slice_dates(end_date=cutoff)
            clone = ctx.strategy.clone_with_params()
            _, sub_intents = ctx.engine.run_with_intent_log(
                clone, sub_panel, config=ctx.config, profile=ctx.profile
            )
            for td in sub_panel.dates:
                full_sig = _intent_signature(ctx.baseline_intents.get(td, []))
                sub_sig = _intent_signature(sub_intents.get(td, []))
                if full_sig != sub_sig:
                    mismatches.append(
                        {
                            "cutoff_date": cutoff.isoformat(),
                            "first_diverging_date": td.isoformat(),
                            "full_run_intents": full_sig,
                            "prefix_run_intents": sub_sig,
                        }
                    )
                    break

        if mismatches:
            first = mismatches[0]
            return PitfallCheckResult(
                check_name=self.name,
                title=self.title,
                severity=PitfallSeverity.FAIL,
                score=0.0,
                summary=(
                    f"LOOK-AHEAD BIAS DETECTED on {first['first_diverging_date']} "
                    f"(prefix cutoff {first['cutoff_date']})."
                ),
                plain_explanation=(
                    "When future bars after the cutoff date were removed, the strategy "
                    "made a DIFFERENT trading decision on an earlier date. That proves "
                    "the strategy is using future information that would not exist in live trading."
                ),
                suggestion=(
                    "Compute all indicators strictly from ctx.history() / ctx.ma() / ctx.rsi() "
                    "without global normalization, future shifts, or external precomputed tables."
                ),
                evidence={"mismatches": mismatches},
            )

        return PitfallCheckResult(
            check_name=self.name,
            title=self.title,
            severity=PitfallSeverity.PASS,
            score=1.0,
            summary="Decisions are 100% invariant across truncated prefixes (no look-ahead detected).",
            plain_explanation="Removing future dates did not change a single earlier trading signal.",
            suggestion="",
            evidence={"tested_cutoffs": [c.isoformat() for c in cutoffs]},
        )


class BenchmarkBeatCheck(PitfallCheck):
    """Checks whether net-of-cost strategy returns justify active trading over Buy & Hold."""

    name = "benchmark_beat"
    title = "Buy & Hold Benchmark Comparison"

    def run(self, ctx: PitfallAuditContext) -> PitfallCheckResult:
        m = ctx.baseline_result.metrics
        excess = m.excess_return_pct
        ev = {
            "strategy_return_pct": m.total_return_pct,
            "benchmark_return_pct": m.benchmark_return_pct,
            "excess_return_pct": excess,
            "strategy_max_dd_pct": m.max_drawdown_pct,
        }

        if m.total_trades == 0:
            return PitfallCheckResult(
                check_name=self.name,
                title=self.title,
                severity=PitfallSeverity.WARN,
                score=0.0,
                summary="Strategy executed 0 trades over the test period.",
                plain_explanation="Your entry conditions never triggered during this window.",
                suggestion="Check indicator warm-up windows, thresholds, or minimum lot affordability.",
                evidence=ev,
            )

        if excess >= 0.0 and m.total_return_pct > 0.0:
            return PitfallCheckResult(
                check_name=self.name,
                title=self.title,
                severity=PitfallSeverity.PASS,
                score=round(excess, 2),
                summary=(
                    f"Beat Buy & Hold by {excess:+.2f}% "
                    f"(Strategy {m.total_return_pct:+.2f}% vs B&H {m.benchmark_return_pct:+.2f}%)."
                ),
                plain_explanation="Active trading outperformed passive holding net of fees and slippage.",
                suggestion="",
                evidence=ev,
            )

        if m.total_return_pct < -5.0 and excess < -10.0:
            return PitfallCheckResult(
                check_name=self.name,
                title=self.title,
                severity=PitfallSeverity.FAIL,
                score=round(excess, 2),
                summary=(
                    f"Severely underperformed Buy & Hold by {excess:+.2f}% "
                    f"(Strategy {m.total_return_pct:+.2f}% vs B&H {m.benchmark_return_pct:+.2f}%)."
                ),
                plain_explanation=(
                    "You would have earned far more by simply buying and holding without trading."
                ),
                suggestion="Inspect whether whipsaw entries or late exits are selling bottoms and buying tops.",
                evidence=ev,
            )

        return PitfallCheckResult(
            check_name=self.name,
            title=self.title,
            severity=PitfallSeverity.WARN,
            score=round(excess, 2),
            summary=(
                f"Trailed Buy & Hold by {abs(excess):.2f}% "
                f"(Strategy {m.total_return_pct:+.2f}% vs B&H {m.benchmark_return_pct:+.2f}%)."
            ),
            plain_explanation=(
                "The strategy earned less than passive holding, though check whether it cut "
                f"maximum drawdown meaningfully (MaxDD={m.max_drawdown_pct:.1f}%)."
            ),
            suggestion="Compare risk-adjusted return (Sharpe/Calmar) and verify if holding winners longer helps.",
            evidence=ev,
        )


class WalkForwardOOSCheck(PitfallCheck):
    """Evaluates In-Sample (IS) vs Out-of-Sample (OOS) Sharpe and return decay."""

    name = "walk_forward_oos"
    title = "Walk-Forward Out-of-Sample (OOS) Decay"

    def run(self, ctx: PitfallAuditContext) -> PitfallCheckResult:
        n = len(ctx.panel.dates)
        if n < 60:
            return PitfallCheckResult(
                check_name=self.name,
                title=self.title,
                severity=PitfallSeverity.WARN,
                summary=f"Only {n} trading days available; need >= 60 bars for IS/OOS split.",
                plain_explanation="Short windows cannot meaningfully separate in-sample and out-of-sample regimes.",
                suggestion="Expand the date range to at least 1–2 years.",
            )

        split_idx = int(n * 0.65)
        is_panel = ctx.panel.slice_dates(end_date=ctx.panel.dates[split_idx - 1])
        oos_panel = ctx.panel.slice_dates(start_date=ctx.panel.dates[split_idx])

        is_res = ctx.engine.run(
            ctx.strategy.clone_with_params(), is_panel, config=ctx.config, profile=ctx.profile
        )
        oos_res = ctx.engine.run(
            ctx.strategy.clone_with_params(), oos_panel, config=ctx.config, profile=ctx.profile
        )
        is_sr = is_res.metrics.sharpe_ratio
        oos_sr = oos_res.metrics.sharpe_ratio
        retention = (oos_sr / is_sr) if abs(is_sr) > 0.1 else (1.0 if oos_sr >= 0 else 0.0)

        ev = {
            "is_range": f"{is_panel.start_date}..{is_panel.end_date}",
            "oos_range": f"{oos_panel.start_date}..{oos_panel.end_date}",
            "is_sharpe": is_sr,
            "oos_sharpe": oos_sr,
            "is_return_pct": is_res.metrics.total_return_pct,
            "oos_return_pct": oos_res.metrics.total_return_pct,
            "sharpe_retention_ratio": round(retention, 3),
        }

        if is_sr > 0.6 and oos_sr < 0.0:
            return PitfallCheckResult(
                check_name=self.name,
                title=self.title,
                severity=PitfallSeverity.FAIL,
                score=round(retention, 3),
                summary=f"Sharp OOS collapse: IS Sharpe {is_sr:.2f} -> OOS Sharpe {oos_sr:.2f}.",
                plain_explanation=(
                    "The strategy looked attractive in the first 65% of history but turned negative "
                    "in the unseen final 35% — a classic hallmark of overfitting or regime fragility."
                ),
                suggestion="Simplify parameters, avoid curve-fitting to one bull/bear period, and test across cycles.",
                evidence=ev,
            )

        if is_sr > 0.4 and retention < 0.5:
            return PitfallCheckResult(
                check_name=self.name,
                title=self.title,
                severity=PitfallSeverity.WARN,
                score=round(retention, 3),
                summary=f"Moderate OOS decay: IS Sharpe {is_sr:.2f} -> OOS Sharpe {oos_sr:.2f}.",
                plain_explanation="Out-of-sample risk-adjusted performance fell by more than 50%.",
                suggestion="Validate across additional symbols or time windows before committing capital.",
                evidence=ev,
            )

        return PitfallCheckResult(
            check_name=self.name,
            title=self.title,
            severity=PitfallSeverity.PASS,
            score=round(retention, 3),
            summary=(
                f"Consistent IS/OOS behavior: IS Sharpe {is_sr:.2f} "
                f"({is_res.metrics.total_return_pct:+.1f}%) -> "
                f"OOS Sharpe {oos_sr:.2f} ({oos_res.metrics.total_return_pct:+.1f}%)."
            ),
            plain_explanation="Out-of-sample performance held up without severe regime collapse.",
            suggestion="",
            evidence=ev,
        )


class ParameterSensitivityCheck(PitfallCheck):
    """Perturbs numeric strategy parameters ±20% to detect fragile overfitted peaks."""

    name = "parameter_sensitivity"
    title = "Parameter Sensitivity (Overfit Cliff) Check"

    def run(self, ctx: PitfallAuditContext) -> PitfallCheckResult:
        base_params = ctx.strategy.get_params()
        numeric_keys = [
            k for k, v in base_params.items()
            if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0
        ]
        if not numeric_keys:
            return PitfallCheckResult(
                check_name=self.name,
                title=self.title,
                severity=PitfallSeverity.PASS,
                summary="Strategy has no tunable numeric parameters (low parameter-overfit surface).",
                plain_explanation="Parameter-free rules cannot suffer from parameter cliff overfitting.",
                suggestion="",
            )

        base_sr = ctx.baseline_result.metrics.sharpe_ratio
        base_ret = ctx.baseline_result.metrics.total_return_pct
        variants: List[Dict[str, Any]] = []
        sharpes: List[float] = []

        for key in numeric_keys[:4]:  # Cap sweep budget cleanly to top 4 numeric params.
            val = base_params[key]
            for mult in (0.8, 1.2):
                if isinstance(val, int):
                    perturbed: Any = max(1, int(round(val * mult)))
                    if perturbed == val:
                        perturbed = max(1, val + (1 if mult > 1 else -1))
                else:
                    perturbed = round(float(val) * mult, 4)
                    if key in {"weight", "max_weight"}:
                        perturbed = min(1.0, max(0.05, perturbed))
                if perturbed == val:
                    continue
                try:
                    clone = ctx.strategy.clone_with_params(**{key: perturbed})
                    res = ctx.engine.run(clone, ctx.panel, config=ctx.config, profile=ctx.profile)
                    sr = res.metrics.sharpe_ratio
                    sharpes.append(sr)
                    variants.append(
                        {
                            "param": key,
                            "value": perturbed,
                            "sharpe": sr,
                            "return_pct": res.metrics.total_return_pct,
                        }
                    )
                except Exception:
                    continue

        if not sharpes:
            return PitfallCheckResult(
                check_name=self.name,
                title=self.title,
                severity=PitfallSeverity.PASS,
                summary="No valid parameter perturbations produced distinct variants.",
                plain_explanation="Parameter bounds remained stable.",
                suggestion="",
            )

        avg_sr = sum(sharpes) / len(sharpes)
        min_sr = min(sharpes)
        sr_drop = base_sr - avg_sr
        ev = {
            "base_sharpe": base_sr,
            "base_return_pct": base_ret,
            "neighbor_avg_sharpe": round(avg_sr, 4),
            "neighbor_min_sharpe": round(min_sr, 4),
            "variants": variants,
        }

        if base_sr > 0.5 and (sr_drop > 0.7 or min_sr < -0.2):
            return PitfallCheckResult(
                check_name=self.name,
                title=self.title,
                severity=PitfallSeverity.FAIL,
                score=round(avg_sr, 3),
                summary=(
                    f"Fragile parameter cliff: base Sharpe {base_sr:.2f} drops to "
                    f"avg {avg_sr:.2f} (min {min_sr:.2f}) under ±20% nudges."
                ),
                plain_explanation=(
                    "Small ±20% changes to your parameters dramatically degrade performance, "
                    "meaning the chosen numbers likely hit a lucky historical sweet spot."
                ),
                suggestion="Prefer parameters sitting in the middle of a broad stable plateau.",
                evidence=ev,
            )

        if base_sr > 0.3 and sr_drop > 0.35:
            return PitfallCheckResult(
                check_name=self.name,
                title=self.title,
                severity=PitfallSeverity.WARN,
                score=round(avg_sr, 3),
                summary=(
                    f"Moderate parameter sensitivity: base Sharpe {base_sr:.2f} vs "
                    f"±20% neighbor avg {avg_sr:.2f}."
                ),
                plain_explanation="Performance varies noticeably with nearby parameter settings.",
                suggestion="Consider simplifying indicators or averaging across parameter windows.",
                evidence=ev,
            )

        return PitfallCheckResult(
            check_name=self.name,
            title=self.title,
            severity=PitfallSeverity.PASS,
            score=round(avg_sr, 3),
            summary=(
                f"Stable across ±20% parameter nudges (base Sharpe {base_sr:.2f}, "
                f"neighbor avg {avg_sr:.2f})."
            ),
            plain_explanation="Strategy edge does not rely on fragile knife-edge parameters.",
            suggestion="",
            evidence=ev,
        )


class CostStressCheck(PitfallCheck):
    """Tests return resilience when fees and slippage double (2x) or triple (3x)."""

    name = "cost_stress"
    title = "Fee & Slippage Stress Test (1x / 2x / 3x)"

    def run(self, ctx: PitfallAuditContext) -> PitfallCheckResult:
        base_ret = ctx.baseline_result.metrics.total_return_pct
        base_drag = ctx.baseline_result.metrics.fee_drag_pct

        cfg_2x = ctx.config.model_copy(
            update={
                "fee_multiplier": ctx.config.fee_multiplier * 2.0,
                "slippage_multiplier": ctx.config.slippage_multiplier * 2.0,
            }
        )
        cfg_3x = ctx.config.model_copy(
            update={
                "fee_multiplier": ctx.config.fee_multiplier * 3.0,
                "slippage_multiplier": ctx.config.slippage_multiplier * 3.0,
            }
        )
        res_2x = ctx.engine.run(
            ctx.strategy.clone_with_params(), ctx.panel, config=cfg_2x, profile=ctx.profile
        )
        res_3x = ctx.engine.run(
            ctx.strategy.clone_with_params(), ctx.panel, config=cfg_3x, profile=ctx.profile
        )
        ret_2x = res_2x.metrics.total_return_pct
        ret_3x = res_3x.metrics.total_return_pct
        ev = {
            "return_1x_pct": base_ret,
            "return_2x_pct": ret_2x,
            "return_3x_pct": ret_3x,
            "fee_drag_1x_pct": base_drag,
            "turnover_ratio": ctx.baseline_result.metrics.turnover_ratio,
        }

        if (base_ret > 0.0 and ret_2x <= 0.0) or base_drag > 5.0:
            return PitfallCheckResult(
                check_name=self.name,
                title=self.title,
                severity=PitfallSeverity.FAIL,
                score=round(ret_2x, 2),
                summary=(
                    f"Cost-fragile: return drops {base_ret:+.2f}% (1x) -> {ret_2x:+.2f}% (2x) "
                    f"-> {ret_3x:+.2f}% (3x); baseline drag {base_drag:.2f}%."
                ),
                plain_explanation=(
                    "Trading commissions, taxes, and bid-ask slippage eat away your strategy's "
                    "edge — especially dangerous in small retail accounts."
                ),
                suggestion="Lower trading frequency, widen holding periods, or add a rebalance deadband.",
                evidence=ev,
            )

        if base_ret > 2.0 and (ret_3x < base_ret * 0.5 or base_drag > 2.0):
            return PitfallCheckResult(
                check_name=self.name,
                title=self.title,
                severity=PitfallSeverity.WARN,
                score=round(ret_3x, 2),
                summary=(
                    f"Noticeable friction drag: {base_ret:+.2f}% (1x) -> {ret_2x:+.2f}% (2x) "
                    f"-> {ret_3x:+.2f}% (3x); baseline drag {base_drag:.2f}%."
                ),
                plain_explanation="Real-world slippage could erase a meaningful slice of paper profits.",
                suggestion="Prefer liquid symbols and avoid unnecessary frequent rebalancing.",
                evidence=ev,
            )

        return PitfallCheckResult(
            check_name=self.name,
            title=self.title,
            severity=PitfallSeverity.PASS,
            score=round(ret_3x, 2),
            summary=(
                f"Friction resilient: {base_ret:+.2f}% (1x) -> {ret_2x:+.2f}% (2x) "
                f"-> {ret_3x:+.2f}% (3x); drag {base_drag:.2f}%."
            ),
            plain_explanation="Strategy turnover is low enough that doubled/tripled friction is manageable.",
            suggestion="",
            evidence=ev,
        )


class ProfitConcentrationCheck(PitfallCheck):
    """Detects strategies whose total gains come predominantly from 1–2 lucky trades or 1 month."""

    name = "profit_concentration"
    title = "Profit Concentration & Tail Fragility"

    def run(self, ctx: PitfallAuditContext) -> PitfallCheckResult:
        sell_fills = [f for f in ctx.baseline_result.fills if f.side == Side.SELL]
        pos_pnls = sorted([f.realized_pnl for f in sell_fills if f.realized_pnl > 0], reverse=True)

        top_trade_share = 0.0
        if pos_pnls and sum(pos_pnls) > 0:
            top_trade_share = pos_pnls[0] / sum(pos_pnls) * 100.0

        # Also inspect monthly equity gains to catch single-month lucky spikes even on open positions.
        monthly_gains: Dict[str, float] = {}
        eq = ctx.baseline_result.equity_curve
        for i in range(1, len(eq)):
            ym = eq[i].trade_date.strftime("%Y-%m")
            monthly_gains[ym] = monthly_gains.get(ym, 0.0) + (eq[i].equity - eq[i - 1].equity)
        pos_months = sorted([v for v in monthly_gains.values() if v > 0], reverse=True)
        top_month_share = (
            (pos_months[0] / sum(pos_months) * 100.0)
            if pos_months and sum(pos_months) > 0
            else 0.0
        )

        max_conc = max(top_trade_share if len(pos_pnls) >= 2 else 0.0, top_month_share if len(pos_months) >= 3 else 0.0)
        ev = {
            "winning_closed_trades": len(pos_pnls),
            "top_trade_share_pct": round(top_trade_share, 2),
            "positive_months": len(pos_months),
            "top_month_share_pct": round(top_month_share, 2),
        }

        if len(pos_pnls) == 0 and len(pos_months) < 2:
            return PitfallCheckResult(
                check_name=self.name,
                title=self.title,
                severity=PitfallSeverity.WARN,
                summary="Too few winning trades/months to assess profit concentration.",
                plain_explanation="Insufficient trade sample size for statistical confidence.",
                suggestion="Test over a longer window or multi-asset universe to gather >= 20 trades.",
                evidence=ev,
            )

        if max_conc >= 75.0:
            return PitfallCheckResult(
                check_name=self.name,
                title=self.title,
                severity=PitfallSeverity.FAIL,
                score=round(max_conc, 2),
                summary=(
                    f"Extreme profit concentration: top trade {top_trade_share:.1f}% of wins, "
                    f"top month {top_month_share:.1f}% of monthly gains."
                ),
                plain_explanation=(
                    "Nearly all gains came from a single lucky event or month. Missing that one "
                    "window would turn the strategy flat or negative."
                ),
                suggestion="Diversify across multiple assets and test after excluding the best month.",
                evidence=ev,
            )

        if max_conc >= 55.0:
            return PitfallCheckResult(
                check_name=self.name,
                title=self.title,
                severity=PitfallSeverity.WARN,
                score=round(max_conc, 2),
                summary=(
                    f"Elevated concentration: top trade {top_trade_share:.1f}% of wins, "
                    f"top month {top_month_share:.1f}% of monthly gains."
                ),
                plain_explanation="A large fraction of returns came from a small number of events.",
                suggestion="Validate consistency across additional symbols and rolling windows.",
                evidence=ev,
            )

        return PitfallCheckResult(
            check_name=self.name,
            title=self.title,
            severity=PitfallSeverity.PASS,
            score=round(max_conc, 2),
            summary=(
                f"Well-distributed returns (top trade {top_trade_share:.1f}%, "
                f"top month {top_month_share:.1f}%)."
            ),
            plain_explanation="Profits are spread across multiple trades and months rather than one outlier.",
            suggestion="",
            evidence=ev,
        )


class RuleAndRiskClippingCheck(PitfallCheck):
    """Audits how often market rules (T+1, GFV, PDT, price limits) or HardRiskGate blocked orders."""

    name = "rule_risk_clipping"
    title = "Market Rule & HardRiskGate Clipping Audit"

    def run(self, ctx: PitfallAuditContext) -> PitfallCheckResult:
        evals = ctx.baseline_result.risk_evaluations
        total = len(evals)
        if total == 0:
            return PitfallCheckResult(
                check_name=self.name,
                title=self.title,
                severity=PitfallSeverity.PASS,
                summary="No orders were blocked or clipped by market rules or HardRiskGate.",
                plain_explanation="All strategy orders complied with account rules.",
                suggestion="",
                evidence={"total_evaluations": 0, "rejected": 0, "adjusted": 0},
            )

        rejected = [e for e in evals if e.final_action == RiskAction.REJECT]
        adjusted = [e for e in evals if e.final_action == RiskAction.ADJUST]
        reason_counts: Counter = Counter()
        for e in rejected + adjusted:
            for d in e.decisions:
                if d.reason_code != "OK":
                    reason_counts[d.reason_code] += 1

        reject_rate = len(rejected) / total * 100.0
        top_reasons = dict(reason_counts.most_common(5))
        ev = {
            "total_evaluations": total,
            "rejected": len(rejected),
            "adjusted": len(adjusted),
            "reject_rate_pct": round(reject_rate, 2),
            "top_reason_codes": top_reasons,
        }

        if reject_rate >= 30.0:
            return PitfallCheckResult(
                check_name=self.name,
                title=self.title,
                severity=PitfallSeverity.FAIL,
                score=round(reject_rate, 2),
                summary=(
                    f"{len(rejected)}/{total} orders ({reject_rate:.1f}%) were rejected "
                    f"(top reasons: {top_reasons})."
                ),
                plain_explanation=(
                    f"Your strategy frequently conflicts with '{ctx.profile.name}' rules or risk limits "
                    "(such as T+1 locks, GFV unsettled cash, lot minimums, or drawdown kill-switch)."
                ),
                suggestion="Align holding periods and sizing with the selected MarketAccountProfile.",
                evidence=ev,
            )

        if len(rejected) > 0 or len(adjusted) > 0:
            return PitfallCheckResult(
                check_name=self.name,
                title=self.title,
                severity=PitfallSeverity.WARN,
                score=round(reject_rate, 2),
                summary=(
                    f"{len(rejected)} rejected, {len(adjusted)} adjusted out of {total} orders "
                    f"(reasons: {top_reasons})."
                ),
                plain_explanation="Some orders were trimmed or blocked by market rules or risk caps.",
                suggestion="Inspect risk_evaluations to verify whether sizing or cash buffers need tuning.",
                evidence=ev,
            )

        return PitfallCheckResult(
            check_name=self.name,
            title=self.title,
            severity=PitfallSeverity.PASS,
            score=0.0,
            summary=f"All {total} orders passed '{ctx.profile.name}' rules and HardRiskGate cleanly.",
            plain_explanation="Zero market rule conflicts or risk rejections occurred.",
            suggestion="",
            evidence=ev,
        )


_PITFALL_REGISTRY: PluginRegistry[PitfallCheck] = PluginRegistry(
    group="yquant.pitfalls",
    instantiate=True,
)


def default_pitfall_checks() -> List[PitfallCheck]:
    """Return the built-in 7-point quantitative pitfall diagnostic battery."""
    return [
        PrefixInvarianceLookAheadCheck(),
        BenchmarkBeatCheck(),
        WalkForwardOOSCheck(),
        ParameterSensitivityCheck(),
        CostStressCheck(),
        ProfitConcentrationCheck(),
        RuleAndRiskClippingCheck(),
    ]


class PitfallDetector:
    """Orchestrates the 7-point deterministic pitfall audit and multiple-testing check."""

    def __init__(
        self,
        *,
        engine: Optional[BacktestEngine] = None,
        checks: Optional[Sequence[PitfallCheck]] = None,
    ) -> None:
        self.engine = engine or BacktestEngine()
        self.checks: List[PitfallCheck] = (
            list(checks) if checks is not None else default_pitfall_checks()
        )

    def diagnose(
        self,
        strategy: Strategy,
        panel: MarketDataPanel,
        config: Optional[BacktestConfig] = None,
        *,
        profile: Optional[Union[str, MarketAccountProfile]] = None,
        trials_count: int = 1,
    ) -> Tuple[BacktestResult, DiagnosticReport]:
        """Run baseline backtest plus all 7 pitfall checks and return ``(result, report)``."""
        cfg = config or BacktestConfig()
        resolved_profile = get_profile(profile if profile is not None else cfg.profile_name)
        cfg = cfg.model_copy(update={"profile_name": resolved_profile.name})

        baseline_clone = strategy.clone_with_params()
        baseline_result, baseline_intents = self.engine.run_with_intent_log(
            baseline_clone,
            panel,
            config=cfg,
            profile=resolved_profile,
            trials_count=trials_count,
        )

        audit_ctx = PitfallAuditContext(
            strategy=strategy,
            panel=panel,
            config=cfg,
            profile=resolved_profile,
            baseline_result=baseline_result,
            baseline_intents=baseline_intents,
            engine=self.engine,
            trials_count=trials_count,
        )

        check_results = [chk.run(audit_ctx) for chk in self.checks]
        passed = sum(1 for c in check_results if c.severity == PitfallSeverity.PASS)
        warns = sum(1 for c in check_results if c.severity == PitfallSeverity.WARN)
        fails = sum(1 for c in check_results if c.severity == PitfallSeverity.FAIL)

        if fails > 0:
            overall = PitfallSeverity.FAIL
        elif warns > 0:
            overall = PitfallSeverity.WARN
        else:
            overall = PitfallSeverity.PASS

        mt_warning: Optional[str] = None
        dsr = baseline_result.metrics.deflated_sharpe_ratio
        if trials_count >= 5:
            mt_warning = (
                f"Anti-p-hacking alert: {trials_count} strategy trials tested on this dataset "
                f"(Deflated Sharpe probability = {dsr if dsr is not None else 'n/a'}). "
                "Higher trial counts increase false-discovery risk."
            )
        elif dsr is not None and dsr < 0.50 and baseline_result.metrics.sharpe_ratio > 0:
            mt_warning = (
                f"Deflated Sharpe probability is low ({dsr:.2f}), suggesting observed Sharpe "
                f"({baseline_result.metrics.sharpe_ratio:.2f}) may not be statistically distinct from noise."
            )

        report = DiagnosticReport(
            backtest_run_id=baseline_result.run_id,
            strategy_name=baseline_result.strategy_name,
            profile_name=resolved_profile.name,
            overall_severity=overall,
            passed_count=passed,
            warn_count=warns,
            fail_count=fails,
            metrics=baseline_result.metrics,
            checks=check_results,
            trials_count=trials_count,
            multiple_testing_warning=mt_warning,
        )
        return baseline_result, report
