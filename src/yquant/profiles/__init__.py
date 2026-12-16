# yquant/profiles/__init__.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Layer 1 market & account profiles (US, CN, HK + plugin registry)."""

from yquant.profiles.base import MarketAccountProfile, add_business_days
from yquant.profiles.cn import CNAShareT1Profile
from yquant.profiles.hk import DEFAULT_HK_BOARD_LOTS, HKLotProfile
from yquant.profiles.registry import get_profile, list_profiles, register_profile
from yquant.profiles.us import USMarginPDTProfile, USSmallCashProfile

__all__ = [
    "MarketAccountProfile",
    "add_business_days",
    "USSmallCashProfile",
    "USMarginPDTProfile",
    "CNAShareT1Profile",
    "HKLotProfile",
    "DEFAULT_HK_BOARD_LOTS",
    "get_profile",
    "list_profiles",
    "register_profile",
]
