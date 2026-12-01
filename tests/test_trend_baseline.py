"""Tests for the Trend Baseline (System C) and its paper runner.
Run:  python -m pytest tests -q
"""
import sqlite3

import numpy as np
import pandas as pd
import pytest

from nazon.strategies import trend_baseline as tb


def make_bars(n=900, seed=7):
    """Random walk with slow regime-switching drift: real trends both ways."""
    rng = np.random.default_rng(seed)
    drift = np.repeat(rng.choice([-0.4, 0.0, 0.4], size=n // 60 + 1), 60)[:n]
    close = 1000 + np.cumsum(drift + rng.normal(0, 4, n))
    open_ = np.r_[close[0], close[:-1]] + rng.normal(0, 1, n)
    high = np.maximum(open_, close) + rng.uniform(0, 4, n)
    low = np.minimum(open_, close) - rng.uniform(0, 4, n)
    t = pd.bdate_range("2020-01-01", periods=n)
    return pd.DataFrame({"time": t, "open": open_, "high": high, "low": low, "close": close})


def bar(**kw):
    base = dict(time="2026-01-02", open=100.0, high=101.0, low=99.0, close=100.0,
                atr=1.0, brk_high=105.0, brk_low=95.0, trail_low=98.0, trail_high=102.0)
    base.update(kw)
    return pd.Series(base)


# ---------- rules ----------

def test_breakout_makes_pending_then_fills_next_open():
    st = tb.TrendState("X")
    assert tb.step(st, bar(close=106.0)) is None
    assert (st.status, st.direction, st.risk) == ("pending", "buy", 2.0)
    tb.step(st, bar(time="2026-01-03", open=107.0, low=106.5, high=108.0, trail_low=90))
    assert st.status == "open" and st.entry == 107.0 and st.stop == 105.0


def test_stop_never_loosens_and_gap_fills_at_open():
    st = tb.TrendState("X", status="open", direction="buy", risk=2.0, entry=100.0,
                       stop=98.0, entry_time="t", signal_time="t")
    tb.step(st, bar(low=99.5, trail_low=99.0))
    assert st.stop == 99.0                                   # tightened
    tb.step(st, bar(low=99.5, trail_low=97.0))
    assert st.stop == 99.0                                   # did not loosen
    tr = tb.step(st, bar(open=96.0, low=95.0, high=96.5))    # gapped below stop
    assert tr["exit_price"] == 96.0 and tr["r_gross"] == pytest.approx(-2.0)
    assert st.status == "flat"


def test_exit_bar_is_not_reused_for_a_new_signal():
    st = tb.TrendState("X", status="open", direction="buy", risk=2.0, entry=100.0,
                       stop=98.0, entry_time="t", signal_time="t")
    tr = tb.step(st, bar(low=97.0, close=94.0))              # exits AND closes < brk_low
    assert tr is not None and st.status == "flat"


def test_short_side_mirrors_long():
    st = tb.TrendState("X")
    tb.step(st, bar(close=94.0))
    tb.step(st, bar(open=93.0, high=93.5, low=92.0, trail_high=200))
    assert st.direction == "sell" and st.stop == 95.0
    tr = tb.step(st, bar(open=94.0, high=95.5, low=93.0))
    assert tr["r_gross"] == pytest.approx(-1.0)


def test_lots_rounding_and_minimum():
    # $10,000, 1%, stop $164 away, gold 100 oz/lot -> 0.006 lots -> below 0.01 min
    assert tb.lots_for(10_000, 0.01, 164.0, 100.0) == 0.0
    assert tb.lots_for(20_000, 0.01, 164.0, 100.0) == 0.01
    assert tb.lots_for(100_000, 0.01, 164.0, 100.0) == 0.06
    assert tb.lots_for(1000, 0.01, 0.0, 100.0) == 0.0


# ---------- the live runner must equal the backtest ----------

@pytest.fixture
def runner(tmp_path, monkeypatch):
    import nazon_trend_auto as R
    monkeypatch.setattr(R, "LOG_FILE", tmp_path / "trend.log")
    conn = sqlite3.connect(tmp_path / "j.db")
    conn.row_factory = sqlite3.Row
    R.init_tables(conn)
    return R, conn


def test_runner_bar_by_bar_matches_backtest(runner):
    R, conn = runner
    bars = make_bars()
    full = tb.backtest(bars, "X")
    full = full[~full.get("still_open", pd.Series(False, index=full.index)).fillna(False).astype(bool)]
    assert len(full) >= 8, "synthetic data should produce trades"

    start = 150
    R.process_symbol(conn, "X", bars.iloc[:start], 100_000, 100.0)          # warm-up
    for k in range(start + 1, len(bars) + 1):                               # one day at a time
        R.process_symbol(conn, "X", bars.iloc[max(0, k - R.HISTORY_BARS):k], 100_000, 100.0)

    live = pd.read_sql("SELECT * FROM trend_trades ORDER BY id", conn)
    warm_end = str(bars["time"].iloc[start - 1])
    expected = full[full["exit_time"] > warm_end].reset_index(drop=True)
    assert len(live) == len(expected)
    assert np.allclose(live["r_net"], expected["r_net"])
    assert list(live["entry_time"]) == list(expected["entry_time"])
    inherited = expected["entry_time"] <= warm_end
    assert list(live["forward"]) == [0 if x else 1 for x in inherited]


def test_runner_catches_up_after_missed_days(runner):
    R, conn = runner
    bars = make_bars(seed=3)
    R.process_symbol(conn, "X", bars.iloc[:150], 100_000, 100.0)
    for k in range(151, len(bars) + 1, 7):                                   # runs weekly
        R.process_symbol(conn, "X", bars.iloc[max(0, k - R.HISTORY_BARS):k], 100_000, 100.0)
    R.process_symbol(conn, "X", bars.iloc[-R.HISTORY_BARS:], 100_000, 100.0)
    weekly = pd.read_sql("SELECT r_net FROM trend_trades ORDER BY id", conn)["r_net"]
    full = tb.backtest(bars, "X")
    full = full[full["exit_time"] > str(bars["time"].iloc[149])]
    full = full[~full.get("still_open", pd.Series(False, index=full.index)).fillna(False).astype(bool)]
    assert np.allclose(weekly.values, full["r_net"].values)


def test_rerunning_same_day_changes_nothing(runner):
    R, conn = runner
    bars = make_bars()
    R.process_symbol(conn, "X", bars.iloc[:400], 100_000, 100.0)
    before = conn.execute("SELECT * FROM trend_state").fetchone()["last_bar_time"]
    R.process_symbol(conn, "X", bars.iloc[:400], 100_000, 100.0)
    assert conn.execute("SELECT * FROM trend_state").fetchone()["last_bar_time"] == before
    assert conn.execute("SELECT COUNT(*) FROM trend_trades").fetchone()[0] == 0
