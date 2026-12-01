"""
Backtest the Trend Baseline (System C) — same step() code the live runner uses.

  python backtest_trend_baseline.py --csv gold_d1.csv            # any CSV with time,open,high,low,close
  python backtest_trend_baseline.py --mt5 XAUUSDm EURUSDm        # pulls Daily history from your MT5 terminal

Results are in R, net of a 0.01%-of-price round-trip cost, before swap.
"""
import argparse

import pandas as pd

from nazon.strategies import trend_baseline as tb

PERIODS = [("2004-2012", "2004", "2013"), ("2013-2019", "2013", "2020"),
           ("2020-now", "2020", "2100")]


def report(name: str, d1: pd.DataFrame):
    t = tb.backtest(d1, name)
    print(f"\n=== {name}: {d1['time'].iloc[0]:%Y-%m-%d} -> {d1['time'].iloc[-1]:%Y-%m-%d} "
          f"({len(d1)} daily bars) ===")
    for k, v in tb.summary(t).items():
        print(f"  {k:16} {v}")
    if not t.empty:
        et = pd.to_datetime(t["entry_time"])
        for label, a, b in PERIODS:
            s = t[(et >= a) & (et < b)]
            if len(s):
                print(f"  {label:16} {len(s):3d} trades  {s['r_net'].sum():+6.1f}R")
        by_dir = t.groupby("direction")["r_net"].agg(["count", "sum"]).round(1)
        print("  by direction:", by_dir.to_dict("index"))
    return t


def from_mt5(symbols, bars=6000):
    import MetaTrader5 as mt5
    from nazon.core.mt5_connector import MT5Connector
    c = MT5Connector()
    if not c.connect():
        raise SystemExit("Could not connect to MT5.")
    out = {}
    for s in symbols:
        mt5.symbol_select(s, True)
        rates = mt5.copy_rates_from_pos(s, mt5.TIMEFRAME_D1, 1, bars)  # 1 = skip forming bar
        if rates is None or len(rates) == 0:
            print(f"{s}: no data ({mt5.last_error()})")
            continue
        df = pd.DataFrame(rates)
        df["time"] = pd.to_datetime(df["time"], unit="s")
        out[s] = df[["time", "open", "high", "low", "close"]]
    c.disconnect()
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", nargs="*", default=[])
    ap.add_argument("--mt5", nargs="*", default=[])
    ap.add_argument("--save", help="write all trades to this CSV")
    a = ap.parse_args()
    data = {p: pd.read_csv(p, parse_dates=["time"]) for p in a.csv}
    if a.mt5:
        data.update(from_mt5(a.mt5))
    if not data:
        ap.error("give --csv FILE(S) and/or --mt5 SYMBOL(S)")
    all_t = [report(k, v) for k, v in data.items()]
    if a.save:
        pd.concat(all_t).to_csv(a.save, index=False)
        print(f"\nsaved {a.save}")
