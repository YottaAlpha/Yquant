#!/usr/bin/env python
# scripts/export_schemas.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Export canonical Pydantic v2 JSON Schemas into ``contracts/schemas/``.

Serves as the single source of truth shared between the deterministic Python
quant kernel and the TypeScript Interactive Agent Harness.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, Type

from pydantic import BaseModel

from yquant.core.models import (
    ApprovalRequest,
    BacktestConfig,
    BacktestResult,
    CompanyProfile,
    CorporateAction,
    DiagnosticReport,
    ExperimentTrial,
    Fill,
    FinancialRecord,
    Order,
    OrderIntent,
    PaperExecutionState,
    PerformanceMetrics,
    PitfallCheckResult,
    PortfolioState,
    ProfileDescriptor,
    RiskDecision,
    RiskEvaluation,
    SnapshotManifest,
)
from yquant.execution.runner import PaperStepSummary
from yquant.strategy.safety import SafetyReport

MODELS: Dict[str, Type[BaseModel]] = {
    "ApprovalRequest": ApprovalRequest,
    "BacktestConfig": BacktestConfig,
    "BacktestResult": BacktestResult,
    "CompanyProfile": CompanyProfile,
    "CorporateAction": CorporateAction,
    "DiagnosticReport": DiagnosticReport,
    "ExperimentTrial": ExperimentTrial,
    "Fill": Fill,
    "FinancialRecord": FinancialRecord,
    "Order": Order,
    "OrderIntent": OrderIntent,
    "PaperExecutionState": PaperExecutionState,
    "PaperStepSummary": PaperStepSummary,
    "PerformanceMetrics": PerformanceMetrics,
    "PitfallCheckResult": PitfallCheckResult,
    "PortfolioState": PortfolioState,
    "ProfileDescriptor": ProfileDescriptor,
    "RiskDecision": RiskDecision,
    "RiskEvaluation": RiskEvaluation,
    "SafetyReport": SafetyReport,
    "SnapshotManifest": SnapshotManifest,
}


def export_all(output_dir: Path) -> None:
    """Write deterministic JSON Schema files for every canonical model."""
    output_dir.mkdir(parents=True, exist_ok=True)
    index: Dict[str, str] = {}
    for name, model_cls in sorted(MODELS.items()):
        schema = model_cls.model_json_schema()
        filename = f"{name}.schema.json"
        (output_dir / filename).write_text(
            json.dumps(schema, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        index[name] = filename

    (output_dir / "index.json").write_text(
        json.dumps(
            {
                "schema_version": "0.1.0",
                "generator": "scripts/export_schemas.py",
                "models": index,
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    repo_root = Path(__file__).resolve().parents[1]
    out = repo_root / "contracts" / "schemas"
    export_all(out)
    print(f"Exported {len(MODELS)} canonical JSON Schemas to {out}")
