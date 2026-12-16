# tests/profiles/test_profiles.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Unit tests for US, CN, and HK MarketAccountProfiles and registry."""

from __future__ import annotations

from datetime import date, datetime, timezone

import pytest

from yquant.core.exceptions import ProfileError
from yquant.core.models import AssetId, Bar, Side
from yquant.profiles import (
    CNAShareT1Profile,
    HKLotProfile,
    USMarginPDTProfile,
    USSmallCashProfile,
    get_profile,
    list_profiles,
)


def test_profile_registry_lists_all_four_builtins():
    names = {p.name for p in list_profiles()}
    assert {"us_small_cash", "us_margin_pdt", "cn_ashare_t1", "hk_lot"}.issubset(names)
    with pytest.raises(ProfileError):
        get_profile("nonexistent_market_profile")


def test_us_small_cash_fractional_gfv_and_fees():
    prof = get_profile("us_small_cash")
    assert isinstance(prof, USSmallCashProfile)
    asset = AssetId.parse("us:AAPL")
    assert prof.t_plus_cash_settlement == 1
    assert prof.t_plus_share_lock == 0
    assert prof.normalize_qty(Side.BUY, 1.23456789, 0.0, asset) == pytest.approx(1.234567)

    # Buy has 0 regulatory fee; sell incurs SEC + FINRA fees.
    buy_cost = prof.estimate_costs(Side.BUY, 10.0, 200.0, asset)
    sell_cost = prof.estimate_costs(Side.SELL, 10.0, 200.0, asset)
    assert buy_cost.regulatory_fee == 0.0
    assert sell_cost.regulatory_fee > 0.0
    assert buy_cost.slippage_cost == pytest.approx(2000.0 * 5.0 / 10000.0)

    # Friday T+1 settlement advances to Monday (skipping weekend).
    assert prof.settlement_date(date(2026, 1, 9), 1) == date(2026, 1, 12)


def test_us_margin_pdt_metadata_and_whole_share_default():
    prof = get_profile("us_margin_pdt")
    assert isinstance(prof, USMarginPDTProfile)
    assert prof.pdt_equity_threshold == 25000.0
    assert prof.pdt_max_day_trades_5d == 3
    assert prof.t_plus_cash_settlement == 0
    assert prof.normalize_qty(Side.BUY, 3.9, 0.0, AssetId.parse("us:NVDA")) == 3.0


def test_cn_ashare_t1_lots_price_limits_and_stamp_duty():
    prof = get_profile("cn_ashare_t1")
    assert isinstance(prof, CNAShareT1Profile)
    maotai = AssetId.parse("cn:600519")
    catl = AssetId.parse("cn:300750")

    # Buy rounds down to 100-share lots; partial sell rounds to 100; full odd-lot exit allowed.
    assert prof.normalize_qty(Side.BUY, 275.0, 0.0, maotai) == 200.0
    assert prof.normalize_qty(Side.BUY, 99.0, 0.0, maotai) == 0.0
    assert prof.normalize_qty(Side.SELL, 150.0, 350.0, maotai) == 100.0
    assert prof.normalize_qty(Side.SELL, 150.0, 150.0, maotai) == 150.0

    # Price limit ratios: 10% main board vs 20% ChiNext.
    assert prof.price_limit_pct(maotai) == 0.10
    assert prof.price_limit_pct(catl) == 0.20

    limit_up_bar = Bar(
        asset=maotai,
        ts=datetime(2026, 1, 6, 7, 0, tzinfo=timezone.utc),
        trade_date=date(2026, 1, 6),
        open=110.0,
        high=110.0,
        low=110.0,
        close=110.0,
        prev_close=100.0,
    )
    ok_buy, code_buy, _ = prof.check_price_limit(Side.BUY, limit_up_bar, maotai)
    ok_sell, _, _ = prof.check_price_limit(Side.SELL, limit_up_bar, maotai)
    assert ok_buy is False and code_buy == "CN_LIMIT_UP"
    assert ok_sell is True

    # Minimum 5 CNY commission + 0.05% sell-only stamp duty.
    small_buy = prof.estimate_costs(Side.BUY, 100.0, 10.0, maotai)
    assert small_buy.commission == pytest.approx(5.0)
    assert small_buy.tax == 0.0

    big_sell = prof.estimate_costs(Side.SELL, 1000.0, 100.0, maotai)
    assert big_sell.commission == pytest.approx(25.0)
    assert big_sell.tax == pytest.approx(50.0)


def test_hk_lot_per_symbol_lots_and_bilateral_stamp_duty():
    prof = get_profile("hk_lot")
    assert isinstance(prof, HKLotProfile)
    xiaomi = AssetId.parse("hk:01810")   # 200-share board lot
    tencent = AssetId.parse("hk:00700")  # 100-share board lot
    assert prof.normalize_qty(Side.BUY, 350.0, 0.0, xiaomi) == 200.0
    assert prof.normalize_qty(Side.BUY, 350.0, 0.0, tencent) == 300.0

    # HK stamp duty applies to both buy and sell (rounded up to nearest HKD 1).
    buy_cost = prof.estimate_costs(Side.BUY, 100.0, 400.0, tencent)
    sell_cost = prof.estimate_costs(Side.SELL, 100.0, 400.0, tencent)
    assert buy_cost.tax == pytest.approx(40.0)
    assert sell_cost.tax == pytest.approx(40.0)
    assert prof.t_plus_cash_settlement == 2
