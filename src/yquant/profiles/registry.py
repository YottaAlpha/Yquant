# yquant/profiles/registry.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Registry and lookup helpers for built-in and plugin MarketAccountProfiles."""

from __future__ import annotations

from typing import List, Union

from yquant.core.exceptions import ProfileError
from yquant.core.models import ProfileDescriptor
from yquant.core.registry import PluginRegistry
from yquant.profiles.base import MarketAccountProfile
from yquant.profiles.cn import CNAShareT1Profile
from yquant.profiles.hk import HKLotProfile
from yquant.profiles.us import USMarginPDTProfile, USSmallCashProfile

_PROFILE_REGISTRY: PluginRegistry[MarketAccountProfile] = PluginRegistry(
    group="yquant.profiles",
    instantiate=True,
)


def _register_builtins() -> None:
    for profile in (
        USSmallCashProfile(),
        USMarginPDTProfile(),
        CNAShareT1Profile(),
        HKLotProfile(),
    ):
        _PROFILE_REGISTRY.register(profile.name, profile, overwrite=True)


_register_builtins()


def register_profile(profile: MarketAccountProfile, *, overwrite: bool = True) -> None:
    """Register a custom :class:`MarketAccountProfile` instance."""
    _PROFILE_REGISTRY.register(profile.name, profile, overwrite=overwrite)


def get_profile(profile: Union[str, MarketAccountProfile]) -> MarketAccountProfile:
    """Resolve a profile name or pass through an existing profile instance.

    Raises:
        ProfileError: If *profile* is an unknown profile name.
    """
    if isinstance(profile, MarketAccountProfile):
        return profile
    try:
        return _PROFILE_REGISTRY.get(profile)
    except KeyError as exc:
        raise ProfileError(str(exc)) from exc


def list_profiles() -> List[ProfileDescriptor]:
    """Return descriptors for all registered built-in and third-party profiles."""
    return [prof.to_descriptor() for _, prof in sorted(_PROFILE_REGISTRY.items().items())]
