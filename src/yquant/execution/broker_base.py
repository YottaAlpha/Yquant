# yquant/execution/broker_base.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Abstract Broker port interface and entry-point registry for Paper & Live adapters."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import List, Optional, Type

from yquant.core.models import Bar, Fill, Order, PortfolioState
from yquant.core.registry import PluginRegistry


class Broker(ABC):
    """Port interface implemented by ``PaperBroker`` and future live brokers (e.g., Alpaca)."""

    name: str
    is_live: bool = False

    @abstractmethod
    def get_state(self) -> PortfolioState:
        """Return the current :class:`PortfolioState` for this broker account."""

    @abstractmethod
    def reconcile(self) -> PortfolioState:
        """Synchronize local ledger state with authoritative broker state prior to trading."""

    @abstractmethod
    def submit_order(self, order: Order, *, reference_bar: Optional[Bar] = None) -> Fill:
        """Submit a risk-approved order and return the resulting :class:`Fill`."""

    @abstractmethod
    def list_orders(self, limit: int = 100) -> List[Order]:
        """List recent orders submitted through this broker."""

    @abstractmethod
    def list_fills(self, limit: int = 200) -> List[Fill]:
        """List recent fills executed through this broker."""


_BROKER_REGISTRY: PluginRegistry[Type[Broker]] = PluginRegistry(
    group="yquant.brokers",
    instantiate=False,
)


def register_broker(broker_cls: Type[Broker], *, name: Optional[str] = None) -> None:
    """Register a custom :class:`Broker` subclass."""
    _BROKER_REGISTRY.register(name or broker_cls.name, broker_cls, overwrite=True)


def list_brokers() -> List[str]:
    """Return canonical names of all registered brokers."""
    return _BROKER_REGISTRY.names()
