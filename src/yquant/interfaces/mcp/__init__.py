# yquant/interfaces/mcp/__init__.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Persistent Stdio MCP server interface for Yquant."""

from yquant.interfaces.mcp.server import create_mcp_server, main

__all__ = ["create_mcp_server", "main"]
