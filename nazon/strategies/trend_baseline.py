"""
NAZON — Trend Baseline (System C)
=================================
A deliberately simple Daily trend-following system. It exists to answer one
question: does a plain, textbook trend rule beat the complex H4 engine?
On gold June 2004 to October 2026 (after costs, before swap) it made +57R over
93 trades, profit factor 2.11, worst drawdown -9.4R.
The H4 engine made +12R over 807 trades with a -38R drawdown.

RULES (fixed in advance -- do NOT tune them to recent results):
  Entry : a Daily bar CLOSES above the highest high of the previous 55 bars
          -> buy at the next bar's open. Closes below the lowest low -> sell.
  Stop  : 2 x ATR(20), measured on the signal bar.
  Exit  : the stop trails to the lowest low (buys) / highest high (sells)
          of the last 20 bars. It only ever tightens. No profit targets --
          winners run until the trend turns.
  One position per symbol. Stops fill at the stop, or at the open on a gap.

WHY ONE `step()` FUNCTION:
  The live runner and the backtest both feed closed bars, one at a time, into
  step(). There is no second copy of the rules to drift out of sync. (That
  drift is how the H4 engine's live gates ended up different from its
  backtester.)
"""

from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Literal, Optional

import numpy as np
import pandas as pd

ENTRY_N = 55          # breakout lookback (bars)
EXIT_N = 20           # trailing-stop lookback (bars)
ATR_N = 20
ATR_MULT = 2.0
COST_PCT = 0.0001     # round-trip cost as a fraction of price (spread + slippage)

STRATEGY_NAME = "trend_baseline_55_20"


@dataclass
class TrendState:
    """Everything needed to resume a symbol after a restart."""
    symbol: str
    status: Literal["flat", "pending", "open"] = "flat"
    direction: Optional[str] = None
    signal_time: Optional[str] = None     # bar that triggered the entry
    risk: Optional[float] = None          # price distance of the initial stop
    entry_time: Optional[str] = None
    entry: Optional[float] = None
    stop: Optional[float] = None
    last_bar_time: Optional[str] = None   # last closed bar processed

    def to_dict(self) -> dict:
        return asdict(self)


def add_indicators(d1: pd.DataFrame) -> pd.DataFrame:
    """Columns step() needs. Uses only the current and earlier bars."""
    df = d1.copy()
    prev_close = df["close"].shift()
    tr = pd.concat([df["high"] - df["low"],
                    (df["high"] - prev_close).abs(),
                    (df["low"] - prev_close).abs()], axis=1).max(axis=1)
    df["atr"] = tr.rolling(ATR_N).mean()
    df["brk_high"] = df["high"].rolling(ENTRY_N).max().shift()   # previous N bars
    df["brk_low"] = df["low"].rolling(ENTRY_N).min().shift()
    df["trail_low"] = df["low"].rolling(EXIT_N).min()            # incl. this bar
    df["trail_high"] = df["high"].rolling(EXIT_N).max()
    return df


def entry_signal(bar: pd.Series) -> Optional[str]:
    """'buy', 'sell' or None for one closed bar (with indicators)."""
    if pd.isna(bar["atr"]) or pd.isna(bar["brk_high"]):
        return None
    if bar["close"] > bar["brk_high"]:
        return "buy"
    if bar["close"] < bar["brk_low"]:
        return "sell"
    return None


def _r(direction: str, entry: float, exit_px: float, risk: float) -> float:
    return ((exit_px - entry) if direction == "buy" else (entry - exit_px)) / risk


def step(state: TrendState, bar: pd.Series) -> Optional[dict]:
    """
    Advance `state` by ONE newly closed bar. Returns a closed-trade dict if
    the position exited on this bar, else None. Order inside a bar:
      pending -> fill at this bar's open
      open    -> stop hit? exit.  Otherwise trail the stop with this bar.
      flat    -> check this bar for a new signal (fills next bar).
    A bar that closes a trade is not also used for a new signal.
    """
    t = str(bar["time"])
    state.last_bar_time = t

    if state.status == "pending":
        state.status = "open"
        state.entry_time = t
        state.entry = float(bar["open"])
        state.stop = (state.entry - state.risk if state.direction == "buy"
                      else state.entry + state.risk)

    if state.status == "open":
        d = state.direction
        hit = (bar["low"] <= state.stop) if d == "buy" else (bar["high"] >= state.stop)
        if hit:
            exit_px = (min(state.stop, float(bar["open"])) if d == "buy"
                       else max(state.stop, float(bar["open"])))
            r_gross = _r(d, state.entry, exit_px, state.risk)
            trade = {
                "strategy": STRATEGY_NAME, "symbol": state.symbol, "direction": d,
                "signal_time": state.signal_time, "entry_time": state.entry_time,
                "entry": state.entry, "initial_stop": (state.entry - state.risk if d == "buy"
                                                       else state.entry + state.risk),
                "risk": state.risk, "exit_time": t, "exit_price": exit_px,
                "r_gross": r_gross,
                "r_net": r_gross - COST_PCT * state.entry / state.risk,
            }
            _reset(state)
            return trade
        if d == "buy" and not pd.isna(bar["trail_low"]):
            state.stop = max(state.stop, float(bar["trail_low"]))
        elif d == "sell" and not pd.isna(bar["trail_high"]):
            state.stop = min(state.stop, float(bar["trail_high"]))
        return None

    if state.status == "flat":
        sig = entry_signal(bar)
        if sig:
            state.status = "pending"
            state.direction = sig
            state.signal_time = t
            state.risk = ATR_MULT * float(bar["atr"])
    return None


def _reset(state: TrendState) -> None:
    for k in ("direction", "signal_time", "risk", "entry_time", "entry", "stop"):
        setattr(state, k, None)
    state.status = "flat"


def backtest(d1: pd.DataFrame, symbol: str = "XAUUSD") -> pd.DataFrame:
    """Run step() over all history. A trade still open at the end is marked
    to the last close (flagged). Returns one row per trade."""
    df = add_indicators(d1)
    state, trades = TrendState(symbol=symbol), []
    for _, bar in df.iterrows():
        tr = step(state, bar)
        if tr:
            trades.append(tr)
    if state.status == "open":
        last = df.iloc[-1]
        r = _r(state.direction, state.entry, float(last["close"]), state.risk)
        trades.append({"strategy": STRATEGY_NAME, "symbol": symbol,
                       "direction": state.direction, "signal_time": state.signal_time,
                       "entry_time": state.entry_time, "entry": state.entry,
                       "initial_stop": None, "risk": state.risk,
                       "exit_time": str(last["time"]), "exit_price": float(last["close"]),
                       "r_gross": r, "r_net": r - COST_PCT * state.entry / state.risk,
                       "still_open": True})
    return pd.DataFrame(trades)


def summary(trades: pd.DataFrame) -> dict:
    if trades.empty:
        return {"trades": 0}
    r = trades["r_net"]
    wins, losses = r[r > 0.05], r[r < -0.05]
    eq = r.cumsum()
    return {
        "trades": int(len(r)),
        "win_rate_%": round(100 * len(wins) / len(r), 1),
        "avg_win_R": round(float(wins.mean()), 2) if len(wins) else 0.0,
        "avg_loss_R": round(float(losses.mean()), 2) if len(losses) else 0.0,
        "expectancy_R": round(float(r.mean()), 3),
        "total_R": round(float(r.sum()), 1),
        "profit_factor": round(float(wins.sum() / -losses.sum()), 2) if len(losses) else None,
        "max_drawdown_R": round(float((eq - eq.cummax()).min()), 1),
    }


def lots_for(balance: float, risk_pct: float, risk_price: float,
             money_per_price_unit: float, volume_step: float = 0.01,
             volume_min: float = 0.01) -> float:
    """Position size so hitting the initial stop loses about risk_pct of
    balance. money_per_price_unit = account money gained/lost per 1.0 move in
    price for 1 lot (MT5: trade_tick_value / trade_tick_size), which handles
    gold and every FX pair (incl. JPY quotes) in account currency.
    Rounded DOWN to the volume step; 0 if even the minimum lot is too big."""
    if risk_price <= 0 or money_per_price_unit <= 0:
        return 0.0
    raw = (balance * risk_pct) / (risk_price * money_per_price_unit)
    steps = np.floor(raw / volume_step + 1e-9)
    lots = round(float(steps * volume_step), 8)
    return lots if lots >= volume_min - 1e-12 else 0.0
