# Yquant Beginner's Strategy Cookbook (5 Practical Lessons)

Welcome to Yquant! You do **not** need to understand Yquant's internal 8-layer architecture to build, audit, and paper-trade your own strategies. Start with just 5 top-level concepts: `Strategy`, `backtest`, `diagnose`, `paper_*`, and `profiles`.

---

## Lesson 1: Write Your First Strategy in 10 Lines

Scaffold a clean starter file from your terminal:

```bash
yquant new-strategy MyFirstTrend --template sma_cross
```

Open `myfirsttrend.py`. Notice how every parameter is a plain class attribute (`fast = 10`, `slow = 30`) and every indicator (`ctx.ma`, `ctx.rsi`, `ctx.boll`, `ctx.atr`) is point-in-time (PIT) safe by construction:

```python
import yquant as yq

class MyFirstTrend(yq.Strategy):
    fast = 10
    slow = 30

    def on_bar(self, ctx):
        ma_fast = ctx.ma(self.fast)
        ma_slow = ctx.ma(self.slow)
        ctx.record(ma_fast=ma_fast, ma_slow=ma_slow)

        if ctx.cross_above(ma_fast, ma_slow):
            ctx.target_weight(0.85, reason="Golden cross")
        elif ctx.cross_below(ma_fast, ma_slow) and ctx.has_position():
            ctx.sell_all(reason="Death cross")
```

Run an immediate backtest + 7-point pitfall audit (add `--mock` anytime to experiment offline):

```bash
yquant diagnose myfirsttrend.py --symbols us:AAPL --start 2024-01-01 --profile us_small_cash
```

---

## Lesson 2: Compare Markets & Account Profiles (`us_small_cash` vs `cn_ashare_t1` vs `hk_lot`)

The **exact same strategy code** behaves very differently across real market rules:

- **`us_small_cash`**: Allows fractional shares, but enforces **T+1 cash settlement** to block Good Faith Violations (GFVs). If you sell all shares today, proceeds settle tomorrow.
- **`us_margin_pdt`**: Enforces FINRA's **Pattern Day Trader** cap (< 4 day trades per 5 rolling business days when equity < $25,000).
- **`cn_ashare_t1`**: Enforces **T+1 share lock** (shares bought today cannot be sold until tomorrow), **100-share buy lots**, **±10%/±20% price limits**, 0.05% sell stamp duty, and minimum 5 CNY commission.
- **`hk_lot`**: Enforces per-symbol HKEX board lots (e.g., 100 for `00700`, 200 for `01810`), T+2 settlement, and 0.1% bilateral stamp duty.

Inspect all profiles anytime:

```bash
yquant profiles
```

---

## Lesson 3: Catch Look-Ahead Bias & Overfitting Before Risking Money

Run `examples/pitfall_trap_demo.py` to see Yquant's **Dynamic Prefix-Invariance Look-Ahead Detector** catch a subtle future-leaking strategy red-handed:

```bash
python examples/pitfall_trap_demo.py
```

Always check all 7 traffic-light items before moving a strategy to paper trading:
1. Dynamic Prefix-Invariance Look-Ahead (`FAIL` = never deploy!)
2. Buy & Hold Benchmark Beat
3. Walk-Forward Out-of-Sample (OOS) Decay
4. ±20% Parameter Sensitivity Cliff
5. 1x / 2x / 3x Fee & Slippage Stress Test
6. Profit Concentration (top trade / top month share)
7. Market Rule & HardRiskGate Clipping Audit + Deflated Sharpe Ratio

---

## Lesson 4: Co-Design & Critique Strategies with the Interactive Multi-Agent Harness

Launch the TypeScript Interactive Agent Harness (`harness/`):

```bash
cd harness && npm run dev -- --profile us_small_cash --symbols us:AAPL
```

Describe your idea in plain English or Chinese. Yquant's Multi-Agent graph (`ContextAnalyst → StrategyArchitect → ASTSafetyGate → DeterministicAudit → CriticCoach → CitationGrounder`) writes readable annotated Python code, verifies safety, runs all 7 deterministic checks over MCP, verifies every quoted metric against ground truth, and explains weaknesses plainly. Type `/save my_strategy.py` to keep the code locally!

---

## Lesson 5: Paper-First Progression with HardRiskGate & HITL Approval

Never jump directly from backtest to live money. Run your strategy daily on Yquant's crash-safe local SQLite `PaperBroker`:

```bash
yquant paper create us_swing_demo --profile us_small_cash --cash 10000
yquant paper step us_swing_demo --strategy myfirsttrend.py --symbols us:AAPL --require-approval
yquant paper status us_swing_demo
yquant paper approve <approval_id>
```

Every order passes through `HardRiskGate`, persists in `~/.yquant/yquant.db`, and waits for your explicit human approval before executing.
