# yquant/core/models.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Canonical Pydantic v2 domain models shared across all Yquant layers.

These models serve as the single source of truth for both the deterministic
Python quant kernel and the JSON Schemas exported to ``contracts/schemas/``
for the TypeScript Agent Harness and external MCP clients.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Literal, Optional, Union
import uuid

from pydantic import BaseModel, ConfigDict, Field, field_validator


def utc_now() -> datetime:
    """Return a timezone-aware UTC timestamp."""
    return datetime.now(timezone.utc)


def new_id(prefix: str = "") -> str:
    """Generate a compact, sortable-friendly unique identifier."""
    token = uuid.uuid4().hex[:12]
    return f"{prefix}_{token}" if prefix else token


# ----------------------------------------------------------------------
# Enumerations (Python 3.10 compatible str + Enum)
# ----------------------------------------------------------------------


class Timeframe(str, Enum):
    """Supported market bar granularities (V0.1 ships D1; extensible without schema breaks)."""

    M1 = "1m"
    M5 = "5m"
    M15 = "15m"
    H1 = "1h"
    D1 = "1d"
    W1 = "1w"


class PriceBasis(str, Enum):
    """Explicit historical price adjustment basis."""

    FORWARD_ADJUSTED = "forward_adjusted"
    SPLIT_ADJUSTED = "split_adjusted"
    RAW = "raw"


class Side(str, Enum):
    """Order execution direction."""

    BUY = "buy"
    SELL = "sell"


class OrderType(str, Enum):
    """Order execution type."""

    MARKET = "market"
    LIMIT = "limit"


class OrderStatus(str, Enum):
    """Lifecycle status of an order."""

    PENDING = "pending"
    PENDING_APPROVAL = "pending_approval"
    APPROVED = "approved"
    SUBMITTED = "submitted"
    FILLED = "filled"
    PARTIALLY_FILLED = "partially_filled"
    REJECTED = "rejected"
    CANCELLED = "cancelled"


class FillPolicy(str, Enum):
    """Order fill timing relative to signal generation (shared by backtest and paper)."""

    NEXT_OPEN = "next_open"
    SAME_CLOSE = "same_close"


class RiskAction(str, Enum):
    """Outcome of a deterministic HardRiskGate rule evaluation."""

    APPROVE = "approve"
    ADJUST = "adjust"
    REJECT = "reject"
    REQUIRE_APPROVAL = "require_approval"


class PitfallSeverity(str, Enum):
    """Traffic-light severity rating for beginner-friendly pitfall checks."""

    PASS = "pass"
    WARN = "warn"
    FAIL = "fail"


class ApprovalStatus(str, Enum):
    """Human-in-the-loop (HITL) approval ticket state."""

    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXPIRED = "expired"


class CorporateActionType(str, Enum):
    """Supported offline corporate action event types."""

    SPLIT = "split"
    CASH_DIVIDEND = "cash_dividend"


# ----------------------------------------------------------------------
# Market & Bitemporal PIT Data Models
# ----------------------------------------------------------------------


class AssetId(BaseModel):
    """Normalized cross-market asset identifier (e.g., ``us:AAPL``, ``cn:600519``)."""

    model_config = ConfigDict(frozen=True)

    market: str = Field(..., description="Lowercase market code: us, cn, hk, etc.")
    code: str = Field(..., description="Canonical ticker symbol within the market.")

    @field_validator("market")
    @classmethod
    def _normalize_market(cls, value: str) -> str:
        cleaned = value.strip().lower()
        if not cleaned:
            raise ValueError("Market code cannot be empty.")
        return cleaned

    @field_validator("code")
    @classmethod
    def _normalize_code(cls, value: str) -> str:
        cleaned = value.strip().upper()
        if not cleaned:
            raise ValueError("Asset symbol code cannot be empty.")
        return cleaned

    @property
    def canonical(self) -> str:
        """Canonical ``market:CODE`` string representation."""
        return f"{self.market}:{self.code}"

    def __str__(self) -> str:
        return self.canonical

    @classmethod
    def parse(
        cls,
        raw: Union[str, "AssetId"],
        *,
        default_market: str = "us",
    ) -> "AssetId":
        """Parse ``'us:AAPL'`` or bare ``'AAPL'`` into a normalized :class:`AssetId`.

        For bare numeric codes (6 digits -> ``cn``, 5 digits -> ``hk``), market
        is inferred automatically when no explicit prefix is present.
        """
        if isinstance(raw, cls):
            return raw
        text = str(raw).strip()
        if not text:
            raise ValueError("Asset identifier cannot be blank.")
        if ":" in text:
            market_part, code_part = text.split(":", 1)
            return cls(market=market_part, code=code_part)
        # Auto-infer CN (6-digit) / HK (5-digit) numeric codes for beginner convenience.
        if text.isdigit():
            if len(text) == 6:
                return cls(market="cn", code=text)
            if len(text) == 5:
                return cls(market="hk", code=text)
        return cls(market=default_market, code=text)


class Bar(BaseModel):
    """Single OHLCV market bar with timezone-aware UTC timestamp and provenance."""

    asset: AssetId
    ts: datetime = Field(..., description="Timezone-aware UTC bar close timestamp.")
    trade_date: date = Field(..., description="Exchange-local trading date.")
    timeframe: Timeframe = Timeframe.D1
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0
    amount: float = 0.0
    prev_close: Optional[float] = None
    is_tradable: bool = Field(
        default=True,
        description="False when suspended or missing on an active market session.",
    )
    price_basis: PriceBasis = PriceBasis.FORWARD_ADJUSTED
    data_source: str = "unknown"

    @field_validator("ts")
    @classmethod
    def _ensure_tz_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


class FilingEvent(BaseModel):
    """Bitemporal regulatory filing event (PIT gated strictly by ``available_at``)."""

    asset: AssetId
    form_type: str = Field(..., description="Filing form (e.g., 10-K, 10-Q, 8-K).")
    report_date: Optional[date] = Field(
        default=None,
        description="Fiscal period end date (NEVER used for PIT visibility gating).",
    )
    available_at: datetime = Field(
        ...,
        description="Point-in-time UTC disclosure timestamp (derived from filing_date).",
    )
    accession_number: str = ""
    title: str = ""
    url: str = ""
    data_source: str = "sec_edgar"

    @field_validator("available_at")
    @classmethod
    def _ensure_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


class CompanyProfile(BaseModel):
    """Company metadata sourced from Yquoter (powers industry concentration risk & context)."""

    asset: AssetId
    name: str = ""
    industry: str = "Unknown"
    sector: str = ""
    exchange: str = ""
    listing_date: Optional[str] = None
    main_business: str = ""
    cik: str = ""
    data_source: str = "yquoter"


class FinancialRecord(BaseModel):
    """Bitemporal financial statement record strictly PIT-gated by ``available_at``."""

    asset: AssetId
    report_type: str = Field(default="LRB", description="Statement type (LRB, ZCFZB, XJLLB, CWBB).")
    report_date: Optional[date] = Field(
        default=None,
        description="Fiscal period end date (informational only; never gates visibility).",
    )
    available_at: datetime = Field(
        ...,
        description="Point-in-time UTC disclosure timestamp when numbers became public.",
    )
    disclosure_is_estimated: bool = Field(
        default=False,
        description="True when conservative reporting lag was applied because filing_date was absent.",
    )
    revenue: Optional[float] = None
    net_income: Optional[float] = None
    eps: Optional[float] = None
    operating_cash_flow: Optional[float] = None
    total_assets: Optional[float] = None
    total_liabilities: Optional[float] = None
    metrics: Dict[str, Any] = Field(default_factory=dict)
    data_source: str = "sec_edgar"

    @field_validator("available_at")
    @classmethod
    def _ensure_fin_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


class CorporateAction(BaseModel):
    """Point-in-time ex-date split or cash dividend event applied once on ex_date open."""

    action_id: str = Field(default_factory=lambda: new_id("ca"))
    asset: AssetId
    action_type: CorporateActionType
    ex_date: date
    split_ratio: Optional[float] = Field(
        default=None,
        gt=0.0,
        description="Share multiplier on ex_date (e.g., 2.0 for a 2-for-1 split).",
    )
    cash_amount: Optional[float] = Field(
        default=None,
        ge=0.0,
        description="Gross cash dividend paid per share held entering ex_date.",
    )
    currency: str = "USD"
    data_source: str = "manual"


class SnapshotManifest(BaseModel):
    """Immutable provenance & integrity manifest for a pinned dataset snapshot."""

    snapshot_id: str
    created_at: datetime = Field(default_factory=utc_now)
    assets: List[str]
    start_date: str
    end_date: str
    timeframe: Timeframe = Timeframe.D1
    price_basis: PriceBasis = PriceBasis.FORWARD_ADJUSTED
    signal_price_basis: PriceBasis = PriceBasis.FORWARD_ADJUSTED
    execution_price_basis: PriceBasis = PriceBasis.FORWARD_ADJUSTED
    benchmark_price_basis: PriceBasis = PriceBasis.FORWARD_ADJUSTED
    bar_count: int = 0
    filing_count: int = 0
    corporate_action_count: int = 0
    sources: Dict[str, str] = Field(default_factory=dict)
    currencies: Dict[str, str] = Field(default_factory=dict)
    units: Dict[str, str] = Field(
        default_factory=lambda: {
            "price": "quote_currency_per_share",
            "volume": "shares",
            "amount": "quote_currency",
        }
    )
    trading_calendar: str = "observed_union"
    coverage_gaps: Dict[str, int] = Field(default_factory=dict)
    library_versions: Dict[str, str] = Field(default_factory=dict)
    sha256: str = ""


# ----------------------------------------------------------------------
# Trading, Cost, Portfolio & Risk Models
# ----------------------------------------------------------------------


class CostBreakdown(BaseModel):
    """Explicit transaction cost decomposition produced by a MarketAccountProfile."""

    commission: float = 0.0
    tax: float = 0.0
    regulatory_fee: float = 0.0
    slippage_cost: float = 0.0

    @property
    def total_fees(self) -> float:
        """Total direct cash fees (commission + tax + regulatory fees)."""
        return round(self.commission + self.tax + self.regulatory_fee, 6)

    @property
    def total_friction(self) -> float:
        """Combined direct fees plus modeled execution slippage cost."""
        return round(self.total_fees + self.slippage_cost, 6)


class OrderIntent(BaseModel):
    """Declarative strategy intent prior to portfolio sizing and HardRiskGate checks."""

    asset: AssetId
    kind: Literal["target_weight", "target_notional", "buy", "sell", "sell_all"]
    value: float = Field(
        default=0.0,
        description="Target weight [0..1], notional currency, or share quantity depending on kind.",
    )
    order_type: OrderType = OrderType.MARKET
    limit_price: Optional[float] = None
    reason: str = ""
    tags: Dict[str, Any] = Field(default_factory=dict)

    @classmethod
    def target_weight(
        cls,
        asset: Union[str, AssetId],
        weight: float,
        *,
        reason: str = "",
        default_market: str = "us",
    ) -> "OrderIntent":
        """Create an intent to rebalance *asset* to *weight* of total portfolio equity."""
        return cls(
            asset=AssetId.parse(asset, default_market=default_market),
            kind="target_weight",
            value=float(weight),
            reason=reason,
        )

    @classmethod
    def target_notional(
        cls,
        asset: Union[str, AssetId],
        notional: float,
        *,
        reason: str = "",
        default_market: str = "us",
    ) -> "OrderIntent":
        """Create an intent to hold *notional* currency exposure in *asset*."""
        return cls(
            asset=AssetId.parse(asset, default_market=default_market),
            kind="target_notional",
            value=float(notional),
            reason=reason,
        )

    @classmethod
    def buy(
        cls,
        asset: Union[str, AssetId],
        qty: float,
        *,
        reason: str = "",
        default_market: str = "us",
    ) -> "OrderIntent":
        """Create an explicit buy quantity intent."""
        return cls(
            asset=AssetId.parse(asset, default_market=default_market),
            kind="buy",
            value=float(qty),
            reason=reason,
        )

    @classmethod
    def sell(
        cls,
        asset: Union[str, AssetId],
        qty: float,
        *,
        reason: str = "",
        default_market: str = "us",
    ) -> "OrderIntent":
        """Create an explicit sell quantity intent."""
        return cls(
            asset=AssetId.parse(asset, default_market=default_market),
            kind="sell",
            value=float(qty),
            reason=reason,
        )

    @classmethod
    def sell_all(
        cls,
        asset: Union[str, AssetId],
        *,
        reason: str = "",
        default_market: str = "us",
    ) -> "OrderIntent":
        """Create an intent to liquidate the entire current position in *asset*."""
        return cls(
            asset=AssetId.parse(asset, default_market=default_market),
            kind="sell_all",
            value=0.0,
            reason=reason,
        )


class Order(BaseModel):
    """Concrete, risk-checked broker order."""

    order_id: str = Field(default_factory=lambda: new_id("ord"))
    client_order_id: str = Field(default_factory=lambda: new_id("cli"))
    account_id: str = "default"
    asset: AssetId
    side: Side
    qty: float = Field(..., gt=0.0)
    order_type: OrderType = OrderType.MARKET
    limit_price: Optional[float] = None
    reference_price: float = Field(default=0.0, ge=0.0)
    status: OrderStatus = OrderStatus.PENDING
    created_at: datetime = Field(default_factory=utc_now)
    trade_date: Optional[date] = None
    intent_reason: str = ""
    tags: Dict[str, Any] = Field(default_factory=dict)


class Fill(BaseModel):
    """Executed fill resulting from a concrete order."""

    fill_id: str = Field(default_factory=lambda: new_id("fill"))
    order_id: str
    account_id: str = "default"
    asset: AssetId
    side: Side
    qty: float = Field(..., gt=0.0)
    price: float = Field(..., gt=0.0)
    gross_amount: float
    commission: float = 0.0
    tax: float = 0.0
    regulatory_fee: float = 0.0
    slippage_cost: float = 0.0
    net_cash_delta: float = Field(
        ...,
        description="Signed cash flow into account (negative for buys, positive for sells).",
    )
    realized_pnl: float = 0.0
    filled_at: datetime = Field(default_factory=utc_now)
    trade_date: date
    settle_date: date
    reason: str = ""


class Position(BaseModel):
    """Open portfolio position with explicit T+1 sellable tracking."""

    asset: AssetId
    qty: float = 0.0
    avg_cost: float = 0.0
    last_price: float = 0.0
    locked_qty: float = Field(
        default=0.0,
        description="Shares temporarily non-sellable due to T+1 share lock.",
    )

    @property
    def sellable_qty(self) -> float:
        """Quantity currently eligible to sell under market settlement rules."""
        return max(0.0, self.qty - self.locked_qty)

    @property
    def market_value(self) -> float:
        """Current mark-to-market value of this position."""
        return self.qty * self.last_price

    @property
    def unrealized_pnl(self) -> float:
        """Mark-to-market unrealized profit or loss."""
        return (self.last_price - self.avg_cost) * self.qty


class SettlementLot(BaseModel):
    """Unsettled cash proceeds awaiting T+N settlement (e.g., US cash GFV protection)."""

    lot_id: str = Field(default_factory=lambda: new_id("cashlot"))
    amount: float = Field(..., gt=0.0)
    trade_date: date
    settle_date: date
    source_fill_id: str = ""


class ShareLockLot(BaseModel):
    """Shares locked from same-day sale until ``unlock_date`` (CN A-share T+1)."""

    lot_id: str = Field(default_factory=lambda: new_id("shlot"))
    asset: AssetId
    qty: float = Field(..., gt=0.0)
    trade_date: date
    unlock_date: date
    source_fill_id: str = ""


class DayTradeRecord(BaseModel):
    """Recorded same-day open-and-close event used for US margin PDT rolling 5-day checks."""

    record_id: str = Field(default_factory=lambda: new_id("dt"))
    asset: AssetId
    trade_date: date
    qty: float = Field(..., gt=0.0)


class PortfolioState(BaseModel):
    """Complete deterministic snapshot of an account's cash, positions, and settlement state."""

    account_id: str = "default"
    profile_name: str = "us_small_cash"
    base_currency: str = "USD"
    initial_cash: float = 10000.0
    settled_cash: float = 10000.0
    unsettled_lots: List[SettlementLot] = Field(default_factory=list)
    positions: Dict[str, Position] = Field(
        default_factory=dict,
        description="Mapping from canonical AssetId string to Position.",
    )
    share_locks: List[ShareLockLot] = Field(default_factory=list)
    day_trades: List[DayTradeRecord] = Field(default_factory=list)
    realized_pnl: float = 0.0
    total_fees_paid: float = 0.0
    peak_equity: float = 10000.0
    day_start_equity: float = 10000.0
    current_date: Optional[date] = None
    fx_rates: Dict[str, float] = Field(default_factory=dict)
    applied_corporate_actions: List[str] = Field(default_factory=list)

    @property
    def unsettled_cash(self) -> float:
        """Sum of unsettled sale proceeds pending T+N settlement."""
        return sum(lot.amount for lot in self.unsettled_lots)

    @property
    def total_cash(self) -> float:
        """Combined settled and unsettled cash."""
        return self.settled_cash + self.unsettled_cash

    @property
    def market_value(self) -> float:
        """Total mark-to-market value across all open positions."""
        return sum(pos.market_value for pos in self.positions.values())

    @property
    def equity(self) -> float:
        """Total account net asset value (cash + positions)."""
        return self.total_cash + self.market_value

    @property
    def drawdown_pct(self) -> float:
        """Current peak-to-trough drawdown as a non-negative fraction (0.10 = 10%)."""
        if self.peak_equity <= 0:
            return 0.0
        return max(0.0, (self.peak_equity - self.equity) / self.peak_equity)

    @property
    def daily_loss_pct(self) -> float:
        """Current intraday/session loss relative to ``day_start_equity`` (non-negative)."""
        if self.day_start_equity <= 0:
            return 0.0
        return max(0.0, (self.day_start_equity - self.equity) / self.day_start_equity)


class RiskDecision(BaseModel):
    """Single rule evaluation emitted by :class:`HardRiskGate` with beginner explanations."""

    allowed: bool
    action: RiskAction
    rule_name: str
    reason_code: str
    message: str
    plain_explanation: str = ""
    suggestion: str = ""
    original_qty: float = 0.0
    approved_qty: float = 0.0
    metadata: Dict[str, Any] = Field(default_factory=dict)


class RiskEvaluation(BaseModel):
    """Aggregated outcome of evaluating an order across the full HardRiskGate chain."""

    order_id: str
    asset: AssetId
    side: Side
    final_action: RiskAction
    allowed: bool
    original_qty: float
    approved_qty: float
    decisions: List[RiskDecision] = Field(default_factory=list)
    evaluated_at: datetime = Field(default_factory=utc_now)


class ApprovalRequest(BaseModel):
    """Human-in-the-loop (HITL) approval ticket stored in SQLite."""

    approval_id: str = Field(default_factory=lambda: new_id("apr"))
    account_id: str
    order: Order
    risk_evaluation: RiskEvaluation
    status: ApprovalStatus = ApprovalStatus.PENDING
    created_at: datetime = Field(default_factory=utc_now)
    expires_at: Optional[datetime] = None
    expected_qty: Optional[float] = None
    expected_reference_price: Optional[float] = None
    decided_at: Optional[datetime] = None
    decided_by: Optional[str] = None
    operator_channel: Optional[str] = None
    decision_note: str = ""


class NAVSnapshot(BaseModel):
    """Daily mark-to-market portfolio valuation record."""

    account_id: str
    trade_date: date
    equity: float
    cash: float
    settled_cash: float
    market_value: float
    drawdown_pct: float = 0.0
    daily_return_pct: float = 0.0


class PaperExecutionState(BaseModel):
    """Persisted replay cursor and queued next-open intents for crash-safe paper execution."""

    account_id: str
    fill_policy: FillPolicy = FillPolicy.NEXT_OPEN
    last_processed_date: Optional[date] = None
    pending_intents: List[OrderIntent] = Field(default_factory=list)
    pending_intents_signal_date: Optional[date] = None
    updated_at: datetime = Field(default_factory=utc_now)


# ----------------------------------------------------------------------
# Backtest, Diagnostics & Experiment Ledger Models
# ----------------------------------------------------------------------


class SignalJournalEntry(BaseModel):
    """Custom indicator/debug values logged by a beginner via ``ctx.record()``."""

    trade_date: date
    values: Dict[str, Any] = Field(default_factory=dict)


class PerformanceMetrics(BaseModel):
    """Standardized quantitative performance and risk summary."""

    total_return_pct: float = 0.0
    cagr_pct: float = 0.0
    annualized_volatility_pct: float = 0.0
    sharpe_ratio: float = 0.0
    sortino_ratio: float = 0.0
    calmar_ratio: float = 0.0
    max_drawdown_pct: float = 0.0
    max_drawdown_duration_days: int = 0
    win_rate_pct: float = 0.0
    profit_factor: float = 0.0
    total_trades: int = 0
    closed_trades: int = 0
    turnover_ratio: float = 0.0
    total_fees: float = 0.0
    total_slippage: float = 0.0
    fee_drag_pct: float = 0.0
    benchmark_return_pct: float = 0.0
    excess_return_pct: float = 0.0
    deflated_sharpe_ratio: Optional[float] = None
    trials_count: int = 1


class BacktestConfig(BaseModel):
    """Immutable configuration controlling a deterministic backtest run."""

    profile_name: str = "us_small_cash"
    initial_cash: float = Field(default=10000.0, gt=0.0)
    fill_policy: FillPolicy = FillPolicy.NEXT_OPEN
    fee_multiplier: float = Field(default=1.0, ge=0.0)
    slippage_multiplier: float = Field(default=1.0, ge=0.0)
    max_position_weight: float = Field(default=1.0, gt=0.0, le=1.0)
    max_industry_weight: Optional[float] = Field(default=None, gt=0.0, le=1.0)
    max_gross_exposure: float = Field(default=1.0, gt=0.0, le=2.0)
    min_cash_buffer_pct: float = Field(default=0.0, ge=0.0, lt=1.0)
    max_drawdown_kill_switch_pct: Optional[float] = Field(default=None, gt=0.0, lt=1.0)
    daily_loss_limit_pct: Optional[float] = Field(default=None, gt=0.0, lt=1.0)
    max_order_notional: Optional[float] = Field(default=None, gt=0.0)
    strict_pit: bool = Field(
        default=False,
        description="When True, treat undated or estimated historical fundamentals as unavailable.",
    )


class BacktestResult(BaseModel):
    """Complete deterministic output of a backtest run."""

    run_id: str = Field(default_factory=lambda: new_id("bt"))
    strategy_name: str
    strategy_params: Dict[str, Any] = Field(default_factory=dict)
    assets: List[str]
    start_date: str
    end_date: str
    profile_name: str
    price_basis: PriceBasis = PriceBasis.FORWARD_ADJUSTED
    fill_policy: FillPolicy = FillPolicy.NEXT_OPEN
    data_sources: Dict[str, str] = Field(default_factory=dict)
    snapshot_id: Optional[str] = None
    config: BacktestConfig
    metrics: PerformanceMetrics
    equity_curve: List[NAVSnapshot] = Field(default_factory=list)
    benchmark_curve: List[Dict[str, Any]] = Field(default_factory=list)
    fills: List[Fill] = Field(default_factory=list)
    risk_evaluations: List[RiskEvaluation] = Field(default_factory=list)
    signal_journal: List[SignalJournalEntry] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=utc_now)


class PitfallCheckResult(BaseModel):
    """Result of one automated quantitative pitfall check."""

    check_name: str
    title: str
    severity: PitfallSeverity
    score: Optional[float] = None
    summary: str
    plain_explanation: str
    suggestion: str
    evidence: Dict[str, Any] = Field(default_factory=dict)


class DiagnosticReport(BaseModel):
    """Full 7-point quantitative health check report for beginners and AI agents."""

    report_id: str = Field(default_factory=lambda: new_id("diag"))
    backtest_run_id: str
    strategy_name: str
    profile_name: str
    overall_severity: PitfallSeverity
    passed_count: int = 0
    warn_count: int = 0
    fail_count: int = 0
    metrics: PerformanceMetrics
    checks: List[PitfallCheckResult] = Field(default_factory=list)
    trials_count: int = 1
    multiple_testing_warning: Optional[str] = None
    created_at: datetime = Field(default_factory=utc_now)

    def summary(self) -> str:
        """Render a concise, beginner-friendly traffic-light text summary."""
        badge = {
            PitfallSeverity.PASS: "[GREEN / PASS]",
            PitfallSeverity.WARN: "[YELLOW / WARN]",
            PitfallSeverity.FAIL: "[RED / FAIL]",
        }
        lines = [
            f"=== Yquant Diagnostic Report: {self.strategy_name} ({self.profile_name}) ===",
            f"Overall Health: {badge[self.overall_severity]} "
            f"(Pass: {self.passed_count} | Warn: {self.warn_count} | Fail: {self.fail_count})",
            f"Return: {self.metrics.total_return_pct:+.2f}% | "
            f"Buy & Hold: {self.metrics.benchmark_return_pct:+.2f}% | "
            f"Excess: {self.metrics.excess_return_pct:+.2f}%",
            f"Sharpe: {self.metrics.sharpe_ratio:.2f} | "
            f"MaxDD: {self.metrics.max_drawdown_pct:.2f}% | "
            f"Trades: {self.metrics.total_trades} | "
            f"Fee+Slippage Drag: {self.metrics.fee_drag_pct:.2f}%",
        ]
        if self.multiple_testing_warning:
            lines.append(f"Multiple-Testing Note: {self.multiple_testing_warning}")
        lines.append("")
        for chk in self.checks:
            lines.append(f"  {badge[chk.severity]} {chk.title}: {chk.summary}")
            if chk.severity != PitfallSeverity.PASS and chk.suggestion:
                lines.append(f"      -> Tip: {chk.suggestion}")
        return "\n".join(lines)


class ExperimentTrial(BaseModel):
    """Cross-session trial record used to track multiple testing (anti-p-hacking)."""

    trial_id: str = Field(default_factory=lambda: new_id("trial"))
    experiment_key: str = Field(
        ...,
        description="Grouping key for multiple-testing count (e.g., snapshot_id + profile).",
    )
    strategy_name: str
    params: Dict[str, Any] = Field(default_factory=dict)
    sharpe_ratio: float = 0.0
    total_return_pct: float = 0.0
    max_drawdown_pct: float = 0.0
    verdict: str = "unreviewed"
    notes: str = ""
    created_at: datetime = Field(default_factory=utc_now)


class ProfileDescriptor(BaseModel):
    """Machine-readable description of a registered MarketAccountProfile."""

    name: str
    market: str
    currency: str
    description: str
    allow_fractional: bool
    buy_lot_size: int
    sell_lot_size: int
    allow_short: bool
    t_plus_share_lock: int
    t_plus_cash_settlement: int
    pdt_equity_threshold: Optional[float] = None
    pdt_max_day_trades_5d: Optional[int] = None
    slippage_bps: float = 0.0
