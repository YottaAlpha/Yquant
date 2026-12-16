# Market Profiles & HardRiskGate Reference

## Built-in Profiles

| Profile | Market | Currency | Key Microstructure Rules |
| :--- | :---: | :---: | :--- |
| `us_small_cash` | `us` | USD | Fractional shares allowed, $0 base commission, SEC/FINRA sell fees, 5 bps slippage, **T+1 settled-cash GFV guard** |
| `us_margin_pdt` | `us` | USD | Margin buying power, **FINRA PDT cap (< 4 day trades per 5 rolling business days when equity < $25,000)** |
| `cn_ashare_t1` | `cn` | CNY | **T+1 share lock**, 100-share buy lots (odd-lot allowed on full exit), **±10%/±20% daily price limits**, 0.05% sell stamp duty + 0.025% (min 5 CNY) commission |
| `hk_lot` | `hk` | HKD | Per-symbol HKEX board lots (e.g. `00700`: 100, `01810`: 200), T+0 trading with T+2 cash settlement, 0.1% bilateral stamp duty + levies |

## HardRiskGate Rules (Deterministic, Non-Bypassable)

1. `drawdown_kill_switch` — halts new risk-increasing buys once drawdown breaches limit; sells remain allowed.
2. `daily_loss_limit` — halts buys after single-session equity loss exceeds limit.
3. `max_order_notional` — fat-finger single-order ceiling.
4. `max_position_weight` — single-name concentration cap.
5. `max_gross_exposure` & `min_cash_buffer` — portfolio exposure ceiling and cash reserve.
6. `market_profile_compliance` — enforces suspension, CN price limits, CN T+1 lock, US GFV settled cash, and US PDT count.
7. `duplicate_order_guard` — prevents duplicate submissions inside cooldown.
8. `human_approval_gate` — queues matching orders into `PENDING_APPROVAL` for explicit human sign-off.
