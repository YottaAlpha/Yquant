# yquant/core/exceptions.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Custom exception hierarchy for Yquant."""

from __future__ import annotations


class YquantError(Exception):
    """Base exception for all Yquant errors."""


class ConfigError(YquantError):
    """Raised when configuration values or environment variables are invalid."""


class StorageError(YquantError):
    """Raised when SQLite ledger persistence or migration fails."""


class ProfileError(YquantError):
    """Raised when a market/account profile is unknown or misconfigured."""


class DataError(YquantError):
    """Raised when market data loading, alignment, or snapshot validation fails."""


class RiskError(YquantError):
    """Raised when deterministic accounting or risk gate evaluation fails."""


class StrategyError(YquantError):
    """Raised when a strategy cannot be loaded, initialized, or executed."""


class StrategySafetyError(StrategyError):
    """Raised when strategy source code fails AST safety or anti-lookahead checks."""


class BacktestError(YquantError):
    """Raised when backtest simulation or pitfall auditing encounters an error."""


class ExecutionError(YquantError):
    """Raised when paper or live broker execution fails."""


class ApprovalRequiredError(ExecutionError):
    """Raised when an order requires explicit human approval before execution."""
