# yquant/data/snapshots.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Immutable SHA-256 verified dataset snapshot store for 100% reproducible backtests."""

from __future__ import annotations

from datetime import date, datetime
import hashlib
from importlib import metadata as importlib_metadata
import io
import json
from pathlib import Path
import re
from typing import Dict, List, Literal, Optional

import pandas as pd

from yquant.core.config import get_snapshot_dir
from yquant.core.exceptions import DataError
from yquant.core.models import (
    AssetId,
    Bar,
    CompanyProfile,
    CorporateAction,
    FilingEvent,
    FinancialRecord,
    PriceBasis,
    SnapshotManifest,
    Timeframe,
    new_id,
)
from yquant.data.panel import MarketDataPanel


def _sanitize_id(raw: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", raw.strip())
    if not cleaned:
        raise DataError("Snapshot ID cannot be empty.")
    return cleaned


def _compute_sha256(*paths: Path) -> str:
    hasher = hashlib.sha256()
    for path in paths:
        hasher.update(path.read_bytes())
    return hasher.hexdigest()


def _compute_bytes_sha256(*blobs: bytes) -> str:
    hasher = hashlib.sha256()
    for blob in blobs:
        hasher.update(blob)
    return hasher.hexdigest()


def _detect_library_versions() -> Dict[str, str]:
    versions: Dict[str, str] = {}
    for pkg in ("yquant", "yquoter"):
        try:
            versions[pkg] = importlib_metadata.version(pkg)
        except Exception:
            versions[pkg] = "unknown"
    return versions


class SnapshotStore:
    """Persists and reloads immutable :class:`MarketDataPanel` bundles under ``~/.yquant/snapshots``."""

    def __init__(self, root_dir: Optional[Path] = None) -> None:
        self.root_dir = (
            Path(root_dir).expanduser().resolve() if root_dir is not None else get_snapshot_dir()
        )

    def save(
        self,
        panel: MarketDataPanel,
        *,
        snapshot_id: Optional[str] = None,
        on_conflict: Literal["raise", "version"] = "raise",
    ) -> SnapshotManifest:
        """Freeze *panel* immutably on disk and return its SHA-256 :class:`SnapshotManifest`.

        Snapshots are content-verified and immutable:
        - Re-saving identical content under the same ``snapshot_id`` is an
          idempotent no-op returning the existing manifest.
        - Attempting to overwrite an existing ``snapshot_id`` with different
          content raises :class:`DataError` by default (``on_conflict="raise"``),
          or creates a new content-addressed ID ``<snapshot_id>_<sha256[:8]>``
          when ``on_conflict="version"``.
        """
        if on_conflict not in ("raise", "version"):
            raise DataError(f"Unsupported on_conflict policy: '{on_conflict}'.")

        bar_rows: List[Dict[str, object]] = []
        filing_rows: List[Dict[str, object]] = []
        profile_rows: List[Dict[str, object]] = []
        financial_rows: List[Dict[str, object]] = []
        ca_rows: List[Dict[str, object]] = []

        for asset in panel.assets:
            for b in panel.bars_for(asset):
                bar_rows.append(
                    {
                        "asset": b.asset.canonical,
                        "ts": b.ts.isoformat(),
                        "trade_date": b.trade_date.isoformat(),
                        "timeframe": b.timeframe.value,
                        "open": b.open,
                        "high": b.high,
                        "low": b.low,
                        "close": b.close,
                        "volume": b.volume,
                        "amount": b.amount,
                        "prev_close": "" if b.prev_close is None else b.prev_close,
                        "is_tradable": b.is_tradable,
                        "price_basis": b.price_basis.value,
                        "data_source": b.data_source,
                    }
                )
            for f in panel.filings_for(asset):
                filing_rows.append(f.model_dump(mode="json"))
            prof = panel.profile_for(asset)
            if prof is not None:
                profile_rows.append(prof.model_dump(mode="json"))
            for fin in panel.financials_for(asset):
                financial_rows.append(fin.model_dump(mode="json"))
            for ca in panel.corporate_actions_for(asset):
                ca_rows.append(ca.model_dump(mode="json"))

        csv_buf = io.StringIO()
        pd.DataFrame(bar_rows).to_csv(csv_buf, index=False, lineterminator="\n")
        bars_bytes = csv_buf.getvalue().encode("utf-8")
        filings_bytes = json.dumps(filing_rows, indent=2, sort_keys=True, ensure_ascii=False).encode("utf-8")
        profiles_bytes = json.dumps(profile_rows, indent=2, sort_keys=True, ensure_ascii=False).encode("utf-8")
        financials_bytes = json.dumps(financial_rows, indent=2, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ca_bytes = json.dumps(ca_rows, indent=2, sort_keys=True, ensure_ascii=False).encode("utf-8")

        digest = _compute_bytes_sha256(
            bars_bytes, filings_bytes, profiles_bytes, financials_bytes, ca_bytes
        )

        snap_id = _sanitize_id(snapshot_id or panel.snapshot_id or new_id("snap"))
        snap_dir = self.root_dir / snap_id
        manifest_path = snap_dir / "manifest.json"

        if manifest_path.is_file():
            existing = SnapshotManifest.model_validate_json(manifest_path.read_text(encoding="utf-8"))
            if existing.sha256 == digest:
                panel.snapshot_id = existing.snapshot_id
                return existing
            if on_conflict == "raise":
                raise DataError(
                    f"Snapshot '{snap_id}' already exists with different content "
                    f"(existing={existing.sha256[:12]}, new={digest[:12]}). "
                    "Snapshots are immutable; choose a new snapshot_id or pass on_conflict='version'."
                )
            snap_id = _sanitize_id(f"{snap_id}_{digest[:8]}")
            snap_dir = self.root_dir / snap_id
            manifest_path = snap_dir / "manifest.json"
            if manifest_path.is_file():
                versioned_existing = SnapshotManifest.model_validate_json(
                    manifest_path.read_text(encoding="utf-8")
                )
                if versioned_existing.sha256 == digest:
                    panel.snapshot_id = versioned_existing.snapshot_id
                    return versioned_existing

        snap_dir.mkdir(parents=True, exist_ok=True)
        (snap_dir / "bars.csv").write_bytes(bars_bytes)
        (snap_dir / "filings.json").write_bytes(filings_bytes)
        (snap_dir / "profiles.json").write_bytes(profiles_bytes)
        (snap_dir / "financials.json").write_bytes(financials_bytes)
        (snap_dir / "corporate_actions.json").write_bytes(ca_bytes)

        manifest = SnapshotManifest(
            snapshot_id=snap_id,
            assets=[a.canonical for a in panel.assets],
            start_date=panel.start_date.isoformat(),
            end_date=panel.end_date.isoformat(),
            timeframe=panel.timeframe,
            price_basis=panel.price_basis,
            signal_price_basis=panel.price_basis,
            execution_price_basis=panel.price_basis,
            benchmark_price_basis=panel.price_basis,
            bar_count=len(bar_rows),
            filing_count=len(filing_rows),
            corporate_action_count=len(ca_rows),
            sources=dict(panel.data_sources),
            currencies=dict(panel.currencies),
            trading_calendar=panel.trading_calendar,
            coverage_gaps=panel.coverage_gaps(),
            library_versions=_detect_library_versions(),
            sha256=digest,
        )
        manifest_path.write_text(manifest.model_dump_json(indent=2), encoding="utf-8")
        panel.snapshot_id = snap_id
        return manifest

    def load(self, snapshot_id: str, *, verify_checksum: bool = True) -> MarketDataPanel:
        """Reload a frozen :class:`MarketDataPanel` and verify its SHA-256 checksum."""
        snap_id = _sanitize_id(snapshot_id)
        snap_dir = self.root_dir / snap_id
        manifest_path = snap_dir / "manifest.json"
        bars_path = snap_dir / "bars.csv"
        filings_path = snap_dir / "filings.json"
        profiles_path = snap_dir / "profiles.json"
        financials_path = snap_dir / "financials.json"
        ca_path = snap_dir / "corporate_actions.json"

        if not manifest_path.is_file() or not bars_path.is_file():
            raise DataError(f"Snapshot '{snap_id}' not found under {self.root_dir}.")

        manifest = SnapshotManifest.model_validate_json(manifest_path.read_text(encoding="utf-8"))
        if verify_checksum and manifest.sha256:
            hash_paths = [bars_path, filings_path]
            if profiles_path.is_file() and financials_path.is_file():
                hash_paths.extend([profiles_path, financials_path])
            if ca_path.is_file():
                hash_paths.append(ca_path)
            actual = _compute_sha256(*hash_paths)
            if actual != manifest.sha256:
                raise DataError(
                    f"Checksum mismatch for snapshot '{snap_id}': expected {manifest.sha256}, got {actual}."
                )

        df = pd.read_csv(bars_path, dtype={"asset": str, "trade_date": str, "data_source": str})
        bars_by_asset: Dict[AssetId, List[Bar]] = {}
        for _, row in df.iterrows():
            asset = AssetId.parse(str(row["asset"]))
            raw_prev = row.get("prev_close")
            prev_c = None if pd.isna(raw_prev) or str(raw_prev).strip() == "" else float(raw_prev)
            bar = Bar(
                asset=asset,
                ts=datetime.fromisoformat(str(row["ts"])),
                trade_date=date.fromisoformat(str(row["trade_date"])),
                timeframe=Timeframe(str(row["timeframe"])),
                open=float(row["open"]),
                high=float(row["high"]),
                low=float(row["low"]),
                close=float(row["close"]),
                volume=float(row["volume"]),
                amount=float(row["amount"]),
                prev_close=prev_c,
                is_tradable=bool(row["is_tradable"]),
                price_basis=PriceBasis(str(row["price_basis"])),
                data_source=str(row["data_source"]),
            )
            bars_by_asset.setdefault(asset, []).append(bar)

        filings_by_asset: Dict[AssetId, List[FilingEvent]] = {}
        if filings_path.is_file():
            raw_filings = json.loads(filings_path.read_text(encoding="utf-8"))
            for item in raw_filings:
                event = FilingEvent.model_validate(item)
                filings_by_asset.setdefault(event.asset, []).append(event)

        profiles_by_asset: Dict[AssetId, CompanyProfile] = {}
        if profiles_path.is_file():
            for item in json.loads(profiles_path.read_text(encoding="utf-8")):
                prof = CompanyProfile.model_validate(item)
                profiles_by_asset[prof.asset] = prof

        financials_by_asset: Dict[AssetId, List[FinancialRecord]] = {}
        if financials_path.is_file():
            for item in json.loads(financials_path.read_text(encoding="utf-8")):
                rec = FinancialRecord.model_validate(item)
                financials_by_asset.setdefault(rec.asset, []).append(rec)

        ca_by_asset: Dict[AssetId, List[CorporateAction]] = {}
        if ca_path.is_file():
            for item in json.loads(ca_path.read_text(encoding="utf-8")):
                ca = CorporateAction.model_validate(item)
                ca_by_asset.setdefault(ca.asset, []).append(ca)

        return MarketDataPanel(
            bars_by_asset,
            filings_by_asset=filings_by_asset,
            profiles_by_asset=profiles_by_asset,
            financials_by_asset=financials_by_asset,
            corporate_actions_by_asset=ca_by_asset,
            timeframe=manifest.timeframe,
            price_basis=manifest.price_basis,
            data_sources=manifest.sources,
            currencies=manifest.currencies or None,
            trading_calendar=manifest.trading_calendar,
            snapshot_id=manifest.snapshot_id,
        )

    def list_snapshots(self) -> List[SnapshotManifest]:
        """Return manifests for all saved snapshots ordered newest-first."""
        if not self.root_dir.is_dir():
            return []
        manifests: List[SnapshotManifest] = []
        for child in self.root_dir.iterdir():
            mpath = child / "manifest.json"
            if mpath.is_file():
                try:
                    manifests.append(
                        SnapshotManifest.model_validate_json(mpath.read_text(encoding="utf-8"))
                    )
                except Exception:
                    continue
        manifests.sort(key=lambda m: m.created_at, reverse=True)
        return manifests
