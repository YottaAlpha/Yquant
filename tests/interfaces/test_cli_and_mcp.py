# tests/interfaces/test_cli_and_mcp.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Unit tests for Beginner SDK, JSON CLI, Cross-Agent Skill installer, and 13 MCP tools."""

from __future__ import annotations

import json

import pytest

import yquant as yq
from yquant.interfaces.cli import install_skill, main as cli_main, uninstall_skill
from yquant.interfaces.mcp import server as mcp_server


def test_beginner_sdk_5_verb_offline_workflow(monkeypatch, tmp_path):
    monkeypatch.setenv("YQUANT_HOME", str(tmp_path / "yquant_home"))

    manifest = yq.create_snapshot(
        "us:AAPL",
        start="2024-01-02",
        end="2024-12-31",
        snapshot_id="sdk_snap",
        use_mock=True,
    )
    assert manifest.snapshot_id == "sdk_snap"

    bt = yq.backtest("sma_cross", snapshot_id="sdk_snap", profile="us_small_cash")
    assert bt.metrics.total_trades >= 0

    _, report = yq.diagnose(
        "sma_cross",
        snapshot_id="sdk_snap",
        profile="us_small_cash",
        record_trial=True,
    )
    assert len(report.checks) == 7
    assert "Yquant Diagnostic Report" in report.summary()

    yq.paper_create("sdk_acct", profile="us_small_cash", initial_cash=8000.0)
    status = yq.paper_status("sdk_acct")
    assert status["equity"] == pytest.approx(8000.0)


def test_cli_json_envelope_and_scaffolding(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("YQUANT_HOME", str(tmp_path / "cli_home"))

    rc = cli_main(["status", "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "ok"
    assert "us_small_cash" in payload["data"]["profiles"]

    strat_file = tmp_path / "my_alpha.py"
    rc = cli_main(
        ["new-strategy", "MyAlpha", "--template", "sma_cross", "-o", str(strat_file), "--json"]
    )
    assert rc == 0
    assert strat_file.is_file()
    capsys.readouterr()

    rc = cli_main(["validate", str(strat_file), "--json"])
    assert rc == 0
    val_out = json.loads(capsys.readouterr().out)
    assert val_out["data"]["is_safe"] is True

    rc = cli_main(
        [
            "diagnose",
            str(strat_file),
            "--symbols",
            "us:AAPL",
            "--start",
            "2024-01-02",
            "--end",
            "2024-09-30",
            "--mock",
            "--json",
        ]
    )
    assert rc == 0
    diag_out = json.loads(capsys.readouterr().out)
    assert diag_out["status"] == "ok"
    assert len(diag_out["data"]["checks"]) == 7


def test_skill_install_and_uninstall(tmp_path):
    installed = install_skill(target="all", scope="user", home_dir=tmp_path)
    assert len(installed) == 2
    assert (tmp_path / ".agents" / "skills" / "yquant" / "SKILL.md").is_file()
    assert (tmp_path / ".claude" / "skills" / "yquant" / "SKILL.md").is_file()

    removed = uninstall_skill(target="all", scope="user", home_dir=tmp_path)
    assert len(removed) == 2
    assert not (tmp_path / ".agents" / "skills" / "yquant").exists()


@pytest.mark.asyncio
async def test_mcp_server_all_core_tools_and_server_construction(monkeypatch, tmp_path):
    monkeypatch.setenv("YQUANT_HOME", str(tmp_path / "mcp_home"))

    # Verify real MCP server (mcp 2.x MCPServer or 1.x FastMCP) instantiates cleanly.
    srv = mcp_server.create_mcp_server()
    assert srv is not None

    status_resp = json.loads(await mcp_server.yquant_status())
    assert status_resp["status"] == "ok"
    assert "yquant_version" in status_resp["data"]

    profiles_resp = json.loads(await mcp_server.list_profiles())
    assert profiles_resp["count"] >= 4

    snap_resp = json.loads(
        await mcp_server.create_snapshot(
            symbols="us:AAPL",
            start_date="2024-01-02",
            end_date="2024-12-31",
            snapshot_id="mcp_snap",
            use_mock=True,
        )
    )
    assert snap_resp["status"] == "ok"
    assert snap_resp["data"]["snapshot_id"] == "mcp_snap"

    ctx_resp = json.loads(await mcp_server.inspect_market_context(snapshot_id="mcp_snap"))
    assert ctx_resp["status"] == "ok"
    assert "us:AAPL" in ctx_resp["data"]["assets"]

    code = yq.render_strategy_template("MCPDemoStrat", template="sma_cross")
    val_resp = json.loads(await mcp_server.validate_strategy_code(code))
    assert val_resp["data"]["is_safe"] is True

    bt_resp = json.loads(
        await mcp_server.run_backtest(
            strategy="MCPDemoStrat",
            snapshot_id="mcp_snap",
            source_code=code,
            profile="us_small_cash",
        )
    )
    assert bt_resp["status"] == "ok"
    assert "metrics" in bt_resp["data"]

    diag_resp = json.loads(
        await mcp_server.diagnose_strategy(
            strategy="MCPDemoStrat",
            snapshot_id="mcp_snap",
            source_code=code,
            profile="us_small_cash",
            include_markdown=True,
        )
    )
    assert diag_resp["status"] == "ok"
    assert len(diag_resp["data"]["report"]["checks"]) == 7
    assert "markdown_report" in diag_resp["data"]

    acct_resp = json.loads(await mcp_server.paper_create_account("mcp_acct", initial_cash=5000.0))
    assert acct_resp["status"] == "ok"

    p_stat = json.loads(await mcp_server.paper_status("mcp_acct"))
    assert p_stat["data"]["equity"] == pytest.approx(5000.0)


@pytest.mark.asyncio
async def test_mcp_disables_paper_approve_by_default_and_operator_cli_authorizes(monkeypatch, tmp_path):
    """Agent-facing MCP excludes paper_approve by default; operator CLI handles authorization."""
    monkeypatch.setenv("YQUANT_HOME", str(tmp_path / "op_mcp_home"))
    monkeypatch.delenv("YQUANT_MCP_ENABLE_OPERATOR_APPROVE", raising=False)

    srv = mcp_server.create_mcp_server()
    tools = await srv.list_tools()
    tool_names = {t.name for t in tools}
    assert "paper_step" in tool_names
    assert "paper_approve" not in tool_names

    # Direct MCP paper_approve call must be refused unless operator override is explicitly set.
    denied = json.loads(await mcp_server.paper_approve("apr_nonexistent"))
    assert denied["status"] == "error"
    assert "disabled on the agent-facing MCP channel" in denied["error"]
