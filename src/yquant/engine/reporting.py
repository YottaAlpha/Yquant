# yquant/engine/reporting.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Zero-dependency SVG equity/drawdown chart renderer and Markdown/HTML reports."""

from __future__ import annotations

import base64
import html
from typing import Optional

from yquant.core.models import BacktestResult, DiagnosticReport, PitfallSeverity


def render_equity_svg(
    result: BacktestResult,
    *,
    width: int = 760,
    height: int = 340,
) -> str:
    """Render a self-contained SVG showing Strategy vs Buy & Hold equity and drawdown."""
    eq = result.equity_curve
    if len(eq) < 2:
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="80">'
            '<text x="16" y="42" font-family="sans-serif" font-size="14" fill="#64748b">'
            "Insufficient data points to render equity curve.</text></svg>"
        )

    pad_l, pad_r, pad_t = 64, 24, 34
    eq_h = 180
    gap = 26
    dd_t = pad_t + eq_h + gap
    dd_h = 72
    plot_w = width - pad_l - pad_r

    strat_vals = [p.equity for p in eq]
    bench_vals = [float(b["equity"]) for b in result.benchmark_curve] if result.benchmark_curve else []
    combined = strat_vals + bench_vals
    y_min = min(combined) * 0.98
    y_max = max(combined) * 1.02
    if y_max <= y_min:
        y_max = y_min + 1.0

    n = len(eq)

    def _x(i: int) -> float:
        return pad_l + (i / max(1, n - 1)) * plot_w

    def _y_eq(v: float) -> float:
        return pad_t + eq_h - ((v - y_min) / (y_max - y_min)) * eq_h

    strat_pts = " ".join(f"{_x(i):.1f},{_y_eq(v):.1f}" for i, v in enumerate(strat_vals))
    bench_svg = ""
    if len(bench_vals) == n:
        bench_pts = " ".join(f"{_x(i):.1f},{_y_eq(v):.1f}" for i, v in enumerate(bench_vals))
        bench_svg = (
            f'<polyline fill="none" stroke="#94a3b8" stroke-width="1.8" '
            f'stroke-dasharray="5,4" points="{bench_pts}" />'
        )

    # Drawdown subplot.
    dds = [p.drawdown_pct for p in eq]
    max_dd = max(max(dds), 1.0)

    def _y_dd(v: float) -> float:
        return dd_t + (v / max_dd) * dd_h

    dd_poly_pts = (
        f"{_x(0):.1f},{dd_t:.1f} "
        + " ".join(f"{_x(i):.1f},{_y_dd(v):.1f}" for i, v in enumerate(dds))
        + f" {_x(n - 1):.1f},{dd_t:.1f}"
    )

    title = html.escape(f"{result.strategy_name} ({result.profile_name}) — Equity & Drawdown")
    start_lbl = eq[0].trade_date.isoformat()
    end_lbl = eq[-1].trade_date.isoformat()

    return "\n".join(
        [
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
            f'viewBox="0 0 {width} {height}" style="background:#0f172a;border-radius:8px;">',
            f'  <text x="{pad_l}" y="22" font-family="sans-serif" font-size="13" '
            f'font-weight="600" fill="#f8fafc">{title}</text>',
            f'  <rect x="{pad_l}" y="{pad_t}" width="{plot_w}" height="{eq_h}" '
            'fill="#1e293b" stroke="#334155" stroke-width="1" />',
            f'  <text x="{pad_l - 8}" y="{pad_t + 12}" text-anchor="end" font-family="monospace" '
            f'font-size="10" fill="#94a3b8">{y_max:,.0f}</text>',
            f'  <text x="{pad_l - 8}" y="{pad_t + eq_h}" text-anchor="end" font-family="monospace" '
            f'font-size="10" fill="#94a3b8">{y_min:,.0f}</text>',
            f"  {bench_svg}",
            f'  <polyline fill="none" stroke="#38bdf8" stroke-width="2.2" points="{strat_pts}" />',
            f'  <text x="{width - pad_r - 190}" y="22" font-family="sans-serif" font-size="11" '
            'fill="#38bdf8">&#9644; Strategy</text>',
            f'  <text x="{width - pad_r - 110}" y="22" font-family="sans-serif" font-size="11" '
            'fill="#94a3b8">-- Buy &amp; Hold</text>',
            f'  <rect x="{pad_l}" y="{dd_t}" width="{plot_w}" height="{dd_h}" '
            'fill="#1e293b" stroke="#334155" stroke-width="1" />',
            f'  <polygon fill="rgba(248,113,113,0.35)" stroke="#f87171" stroke-width="1.2" '
            f'points="{dd_poly_pts}" />',
            f'  <text x="{pad_l - 8}" y="{dd_t + 10}" text-anchor="end" font-family="monospace" '
            'font-size="10" fill="#94a3b8">0%</text>',
            f'  <text x="{pad_l - 8}" y="{dd_t + dd_h}" text-anchor="end" font-family="monospace" '
            f'font-size="10" fill="#f87171">-{max_dd:.1f}%</text>',
            f'  <text x="{pad_l}" y="{height - 10}" font-family="monospace" font-size="10" '
            f'fill="#94a3b8">{start_lbl}</text>',
            f'  <text x="{width - pad_r}" y="{height - 10}" text-anchor="end" '
            f'font-family="monospace" font-size="10" fill="#94a3b8">{end_lbl}</text>',
            "</svg>",
        ]
    )


def render_markdown_report(
    result: BacktestResult,
    diagnostic: Optional[DiagnosticReport] = None,
) -> str:
    """Render a self-contained Markdown report with embedded SVG chart and pitfall scorecard."""
    m = result.metrics
    svg = render_equity_svg(result)
    b64 = base64.b64encode(svg.encode("utf-8")).decode("ascii")

    lines = [
        f"# Yquant Strategy Report: `{result.strategy_name}`",
        "",
        f"- **Profile:** `{result.profile_name}` | **Fill Policy:** `{result.fill_policy.value}` "
        f"| **Price Basis:** `{result.price_basis.value}`",
        f"- **Assets:** `{', '.join(result.assets)}` | **Period:** `{result.start_date}` to `{result.end_date}`",
        f"- **Data Sources:** `{result.data_sources}`",
        "",
        f"![Equity and Drawdown Curve](data:image/svg+xml;base64,{b64})",
        "",
        "## Performance Summary",
        "",
        "| Metric | Value |",
        "|:---|---:|",
        f"| Total Return | {m.total_return_pct:+.2f}% |",
        f"| Buy & Hold Benchmark | {m.benchmark_return_pct:+.2f}% |",
        f"| Excess Return | {m.excess_return_pct:+.2f}% |",
        f"| CAGR | {m.cagr_pct:+.2f}% |",
        f"| Sharpe Ratio | {m.sharpe_ratio:.2f} |",
        f"| Sortino Ratio | {m.sortino_ratio:.2f} |",
        f"| Max Drawdown | -{m.max_drawdown_pct:.2f}% ({m.max_drawdown_duration_days} bars) |",
        f"| Trades (Closed) | {m.total_trades} ({m.closed_trades}) |",
        f"| Win Rate | {m.win_rate_pct:.1f}% |",
        f"| Fees + Slippage Drag | {m.fee_drag_pct:.2f}% |",
    ]
    if m.deflated_sharpe_ratio is not None:
        lines.append(f"| Deflated Sharpe Prob (N={m.trials_count}) | {m.deflated_sharpe_ratio:.2f} |")

    if diagnostic is not None:
        badge = {
            PitfallSeverity.PASS: "PASS",
            PitfallSeverity.WARN: "WARN",
            PitfallSeverity.FAIL: "FAIL",
        }
        lines.extend(
            [
                "",
                f"## 7-Point Pitfall Diagnostic ({badge[diagnostic.overall_severity]})",
                "",
                "| Check | Status | Summary | Tip |",
                "|:---|:---:|:---|:---|",
            ]
        )
        for c in diagnostic.checks:
            lines.append(
                f"| {c.title} | **{badge[c.severity]}** | {c.summary} | {c.suggestion or '-'} |"
            )
        if diagnostic.multiple_testing_warning:
            lines.extend(["", f"> **Multiple-Testing Warning:** {diagnostic.multiple_testing_warning}"])

    return "\n".join(lines) + "\n"


def render_html_report(
    result: BacktestResult,
    diagnostic: Optional[DiagnosticReport] = None,
) -> str:
    """Render a standalone HTML report with inline SVG equity curve and pitfall cards."""
    m = result.metrics
    svg = render_equity_svg(result)
    color_map = {
        PitfallSeverity.PASS: "#22c55e",
        PitfallSeverity.WARN: "#eab308",
        PitfallSeverity.FAIL: "#ef4444",
    }

    checks_html = ""
    if diagnostic is not None:
        rows = []
        for c in diagnostic.checks:
            color = color_map[c.severity]
            rows.append(
                f"<tr><td>{html.escape(c.title)}</td>"
                f"<td style='color:{color};font-weight:700'>{c.severity.value.upper()}</td>"
                f"<td>{html.escape(c.summary)}</td>"
                f"<td>{html.escape(c.suggestion or '-')}</td></tr>"
            )
        checks_html = (
            "<h2>7-Point Pitfall Diagnostic</h2>"
            "<table><thead><tr><th>Check</th><th>Status</th><th>Summary</th><th>Tip</th></tr></thead>"
            f"<tbody>{''.join(rows)}</tbody></table>"
        )

    assets_escaped = html.escape(", ".join(result.assets))
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<title>Yquant Report — {html.escape(result.strategy_name)}</title>
<style>
  body {{
    font-family: system-ui, sans-serif;
    background: #020617;
    color: #e2e8f0;
    max-width: 900px;
    margin: 24px auto;
    padding: 0 16px;
  }}
  h1, h2 {{ color: #f8fafc; }}
  .meta {{ color: #94a3b8; font-size: 14px; margin-bottom: 16px; }}
  table {{ width: 100%; border-collapse: collapse; margin: 16px 0; background: #0f172a; }}
  th, td {{ border: 1px solid #1e293b; padding: 8px 10px; text-align: left; font-size: 13px; }}
  th {{ background: #1e293b; }}
</style>
</head>
<body>
  <h1>Yquant Strategy Report: {html.escape(result.strategy_name)}</h1>
  <div class="meta">
    Profile: <code>{html.escape(result.profile_name)}</code> |
    Assets: <code>{assets_escaped}</code> |
    Period: {result.start_date} to {result.end_date}
  </div>
  {svg}
  <h2>Performance Metrics</h2>
  <table>
    <tr>
      <th>Total Return</th><td>{m.total_return_pct:+.2f}%</td>
      <th>Buy &amp; Hold</th><td>{m.benchmark_return_pct:+.2f}%</td>
    </tr>
    <tr>
      <th>Excess Return</th><td>{m.excess_return_pct:+.2f}%</td>
      <th>Sharpe Ratio</th><td>{m.sharpe_ratio:.2f}</td>
    </tr>
    <tr>
      <th>Max Drawdown</th><td>-{m.max_drawdown_pct:.2f}%</td>
      <th>Trades (Closed)</th><td>{m.total_trades} ({m.closed_trades})</td>
    </tr>
    <tr>
      <th>Win Rate</th><td>{m.win_rate_pct:.1f}%</td>
      <th>Friction Drag</th><td>{m.fee_drag_pct:.2f}%</td>
    </tr>
  </table>
  {checks_html}
</body>
</html>
"""
