# yquant/core/logger.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Stderr-only logging utilities with zero import-time filesystem side effects.

Keeping all log output strictly on ``sys.stderr`` guarantees that ``stdout``
remains uncorrupted for JSON CLI envelopes (``--json``) and MCP stdio JSON-RPC
transport.
"""

from __future__ import annotations

import logging
from pathlib import Path
import sys
from typing import Optional

_ROOT_LOGGER_NAME = "yquant"
_DEFAULT_FORMAT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"


def setup_logging(level: int = logging.WARNING) -> logging.Logger:
    """Configure the package-level ``yquant`` logger on ``sys.stderr``.

    Args:
        level: Standard ``logging`` level threshold.

    Returns:
        Configured root ``yquant`` logger instance.
    """
    pkg_logger = logging.getLogger(_ROOT_LOGGER_NAME)
    pkg_logger.setLevel(level)
    pkg_logger.propagate = False

    has_stderr_handler = any(
        isinstance(h, logging.StreamHandler) and getattr(h, "stream", None) is sys.stderr
        for h in pkg_logger.handlers
    )
    if not has_stderr_handler:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter(_DEFAULT_FORMAT))
        pkg_logger.addHandler(handler)

    for handler in pkg_logger.handlers:
        handler.setLevel(level)

    return pkg_logger


def get_logger(name: str) -> logging.Logger:
    """Return a child logger scoped under ``yquant``."""
    if name.startswith(_ROOT_LOGGER_NAME):
        return logging.getLogger(name)
    return logging.getLogger(f"{_ROOT_LOGGER_NAME}.{name}")


def enable_file_logging(
    log_dir: Optional[Path] = None,
    filename: str = "yquant.log",
    level: int = logging.INFO,
) -> Path:
    """Opt in to appending structured diagnostic logs to a file under ``~/.yquant/logs``.

    Args:
        log_dir: Optional directory override. Defaults to configured log directory.
        filename: Target log filename inside *log_dir*.
        level: File handler logging level.

    Returns:
        Absolute path to the configured log file.
    """
    from yquant.core.config import get_log_dir

    target_dir = Path(log_dir) if log_dir is not None else get_log_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    log_path = (target_dir / filename).resolve()

    pkg_logger = setup_logging(level=min(level, logging.getLogger(_ROOT_LOGGER_NAME).level))
    for handler in pkg_logger.handlers:
        if isinstance(handler, logging.FileHandler) and Path(handler.baseFilename) == log_path:
            handler.setLevel(level)
            return log_path

    file_handler = logging.FileHandler(log_path, encoding="utf-8")
    file_handler.setLevel(level)
    file_handler.setFormatter(logging.Formatter(_DEFAULT_FORMAT))
    pkg_logger.addHandler(file_handler)
    return log_path
