# yquant/core/registry.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Generic plugin registry with ``importlib.metadata`` entry-point discovery."""

from __future__ import annotations

from importlib import metadata
from typing import Callable, Dict, Generic, Iterable, List, Optional, TypeVar

from yquant.core.logger import get_logger

logger = get_logger(__name__)

T = TypeVar("T")


class PluginRegistry(Generic[T]):
    """Thread-safe string-keyed plugin registry supporting Python entry points.

    Supports registering concrete instances or factory classes/callables under
    lowercase canonical names and discovering third-party packages declared via
    ``pyproject.toml`` ``[project.entry-points."<group>"]``.
    """

    def __init__(self, group: str, *, instantiate: bool = False) -> None:
        """Initialize the registry.

        Args:
            group: Entry-point group name (e.g., ``"yquant.profiles"``).
            instantiate: If True, zero-argument classes discovered via entry
                points are instantiated automatically on load.
        """
        self.group = group
        self._instantiate = instantiate
        self._items: Dict[str, T] = {}
        self._discovered = False

    def register(self, name: str, item: T, *, overwrite: bool = True) -> None:
        """Register *item* under canonical lowercase *name*.

        Args:
            name: Unique registry key.
            item: Plugin instance or class to store.
            overwrite: Whether to replace an existing entry with the same key.

        Raises:
            ValueError: If *name* is blank or already registered when ``overwrite=False``.
        """
        key = name.strip().lower()
        if not key:
            raise ValueError("Plugin name must be a non-empty string.")
        if not overwrite and key in self._items:
            raise ValueError(f"Plugin '{key}' is already registered in '{self.group}'.")
        self._items[key] = item

    def unregister(self, name: str) -> Optional[T]:
        """Remove and return the plugin registered under *name*, if present."""
        return self._items.pop(name.strip().lower(), None)

    def get(self, name: str) -> T:
        """Retrieve a registered plugin by *name*, triggering entry-point discovery once.

        Raises:
            KeyError: If no plugin matches *name*.
        """
        self.discover_entry_points()
        key = name.strip().lower()
        if key not in self._items:
            available = ", ".join(sorted(self._items.keys())) or "(none)"
            raise KeyError(
                f"Unknown plugin '{name}' in group '{self.group}'. Available: {available}"
            )
        return self._items[key]

    def has(self, name: str) -> bool:
        """Return True if *name* exists in this registry."""
        self.discover_entry_points()
        return name.strip().lower() in self._items

    def names(self) -> List[str]:
        """Return sorted canonical names of all registered plugins."""
        self.discover_entry_points()
        return sorted(self._items.keys())

    def items(self) -> Dict[str, T]:
        """Return a shallow copy of all registered plugins."""
        self.discover_entry_points()
        return dict(self._items)

    def discover_entry_points(
        self,
        *,
        force: bool = False,
        loader_hook: Optional[Callable[[object], T]] = None,
    ) -> List[str]:
        """Load installed entry points belonging to ``self.group``.

        Entry points that fail to import are logged as warnings rather than
        crashing package import so a broken third-party plugin never bricks core
        Yquant functionality.

        Args:
            force: Re-scan installed metadata even if already discovered.
            loader_hook: Optional transform applied to each loaded entry-point object.

        Returns:
            List of newly registered entry-point names.
        """
        if self._discovered and not force:
            return []

        loaded_names: List[str] = []
        eps: Iterable[metadata.EntryPoint]
        try:
            all_eps = metadata.entry_points()
            if hasattr(all_eps, "select"):
                eps = all_eps.select(group=self.group)
            else:  # pragma: no cover - Python 3.9 fallback
                eps = all_eps.get(self.group, [])
        except Exception as exc:
            logger.warning("Failed to enumerate entry points for '%s': %s", self.group, exc)
            self._discovered = True
            return []

        for ep in eps:
            key = ep.name.strip().lower()
            if key in self._items and not force:
                continue
            try:
                obj = ep.load()
                if loader_hook is not None:
                    value = loader_hook(obj)
                elif self._instantiate and isinstance(obj, type):
                    value = obj()
                else:
                    value = obj
                self._items[key] = value
                loaded_names.append(key)
            except Exception as exc:
                logger.warning(
                    "Skipping broken entry point '%s' in group '%s': %s",
                    ep.name,
                    self.group,
                    exc,
                )

        self._discovered = True
        return loaded_names
