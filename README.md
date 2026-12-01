# NAZON Trading System

Python trading research system for MetaTrader 5 (Exness). Paper/demo only.

## Two systems, both paper-traded

| | H4 engine (`nazon/core`) | Trend Baseline (`nazon/strategies/trend_baseline.py`) |
|---|---|---|
| Timeframe | 4-hour | Daily |
| Entry | Regime + strategies + filters | Close beyond the 55-day high/low |
| Exit | TP1/TP2/TP3, breakeven after TP1 | 2×ATR stop, trails the 20-day low/high, no targets |
| Gold 2004–2026 backtest | +12R / 807 trades, max drawdown −38R | +57R / 93 trades, max drawdown −9R |
| Runner | `nazon_auto.py` (every 4h) | `nazon_trend_auto.py` (once a day) |
| Journal tables | `signals`, `trades`, `days` | `trend_state`, `trend_trades` |

Backtests are net of a 0.01%-of-price cost per trade and exclude swap. They are
not a promise of future results. Most of the gains on gold came from buy trades,
during a market that rose from $384 to $4,195.

## Fixed in this version: trade stacking

`nazon_auto.py` used to pass `open_positions=[]` and never update the kill
switch, so it re-approved the same setup every 4 hours. Of the first 49 demo
trades, 40 opened while another trade was still open. Now:

- **One position per symbol.** A new entry is considered only after the
  previous paper trade has been scored.
- **The kill switch uses real state** (`nazon/journal/state.py`): open trades,
  today's realized P&L and today's loss streak are rebuilt from the journal on
  every run.
- **Resolve runs before scan**, so a trade that just closed frees its slot first.

## Run

```
python -m pytest tests -q                                   # no MT5 needed
python backtest_trend_baseline.py --mt5 XAUUSDm EURUSDm GBPUSDm USDJPYm
python nazon_trend_auto.py                                  # daily paper run
```

Schedule `nazon_trend_auto.py` once a day after the daily candle closes (for
example 01:30 Lusaka time), with the MT5 terminal open. If a day is missed, the
next run catches up on every closed bar.

**Position size warning:** at late-2026 gold volatility, the trend system's
stop is about $160 away, so 0.01 lot risks about $160. That needs about $16,000
for 1% risk. The runner logs a warning when the minimum lot is over the limit.
