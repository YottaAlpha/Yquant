# yquant/data/base.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Abstract DataFeed interface decoupling market data acquisition from simulation."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Dict, Optional, Sequence, Union

from yquant.core.models import AssetId, Bar, Timeframe
from yquant.data.panel import MarketDataPanel


class DataFeed(ABC):
    """Port interface for loading historical aligned panels and latest quotes."""

    @abstractmethod
    def load_panel(
        self,
        assets: Sequence[Union[str, AssetId]],
        start_date: str,
        end_date: Optional[str] = None,
        *,
        timeframe: Timeframe = Timeframe.D1,
        fqt: int = 1,
        include_filings: bool = False,
        include_profile: bool = False,
        include_financials: bool = False,
        default_market: str = "us",
    ) -> MarketDataPanel:
        """Load a multi-asset aligned :class:`MarketDataPanel`."""

    @abstractmethod
    def get_latest_bars(
        self,
        assets: Sequence[Union[str, AssetId]],
        *,
        default_market: str = "us",
    ) -> Dict[AssetId, Bar]:
        """Fetch the latest tradable bar/quote snapshot for each requested asset."""
