"""Tests for the stacking fix: journal-based state + one position per symbol.
Run:  python -m pytest tests -q      (no MetaTrader 5 needed)
"""
import sys
import types
from datetime import date, datetime

import pandas as pd
import pytest

from nazon.journal import trade_logger as J
from nazon.journal.state import open_paper_trades, rebuild_day_state
from nazon.core.signal_contract import new_signal, approve


def _signal(conn, symbol="XAUUSDm", approved=True, ts="2026-06-29T13:27:24"):
    return J.log_signal(conn, ts=ts, symbol=symbol, direction="sell",
                        confidence=70, regime="trending", strategies="trend_rider",
                        entry=4000.0, stop=4050.0, tp1=3925.0, tp2=3875.0, tp3=3750.0,
                        lots=0.01, rr=1.5, approved=approved)


def _close(conn, signal_id, r, closed_ts):
    conn.execute("""INSERT INTO trades (signal_id, symbol, direction, opened_ts,
                    entry, stop, lots, closed_ts, r_multiple, outcome)
                    VALUES (?, 'XAUUSDm', 'sell', '2026-06-29', 4000, 4050, 0.01, ?, ?, ?)""",
                 (signal_id, closed_ts, r, "win" if r > 0 else "loss"))
    conn.commit()


@pytest.fixture
def conn(tmp_path):
    c = J.connect(tmp_path / "j.db")
    yield c
    c.close()


def test_open_means_approved_and_not_yet_scored(conn):
    a = _signal(conn)
    _signal(conn, approved=False)
    b = _signal(conn)
    _close(conn, a, -1.0, "2026-06-30T12:00:00")
    assert [r["id"] for r in open_paper_trades(conn)] == [b]
    assert open_paper_trades(conn, "EURUSDm") == []


def test_day_state_from_todays_closed_trades(conn):
    today = date(2026, 6, 30)
    ids = [_signal(conn) for _ in range(4)]
    _close(conn, ids[0], -1.0, "2026-06-29T20:00:00")   # yesterday: ignored
    _close(conn, ids[1], 1.5, "2026-06-30T04:00:00")
    _close(conn, ids[2], -1.0, "2026-06-30T08:00:00")
    st = rebuild_day_state(conn, today, balance=1000, risk_pct=0.01)
    assert st.realized_pnl == pytest.approx(0.5 * 10)    # (+1.5 - 1) R x $10
    assert st.consecutive_losses == 1
    assert st.open_trades == 1                           # ids[3]


def test_three_losses_today_trip_the_kill_switch(conn):
    from nazon.core.kill_switch import can_open_new_trade
    today = date(2026, 6, 30)
    for h in (4, 8, 12):
        _close(conn, _signal(conn), -1.0, f"2026-06-30T{h:02d}:00:00")
    st = rebuild_day_state(conn, today, balance=1000, risk_pct=0.01)
    assert st.consecutive_losses == 3
    assert not can_open_new_trade(st).allowed


def test_halt_is_sticky_within_the_day(conn):
    today = date(2026, 6, 30)
    st = rebuild_day_state(conn, today, 1000, 0.01)
    st.halted_reason = "3 losses in a row"
    J.save_day(conn, st)
    again = rebuild_day_state(conn, today, 900, 0.01)
    assert again.halted_reason == "3 losses in a row"
    assert again.starting_balance == 1000                # keeps the day's start


# ---------- the runner itself, with a fake MT5 ----------

class FakeMT5:
    candle = pd.Timestamp("2026-06-29 12:00")

    def connect(self): return True
    def disconnect(self): pass
    def get_balance(self): return 1000.0
    def get_spread(self, s): return 240
    def get_daily_candles(self, s, count=60): return None

    def get_candles(self, s):
        t = pd.date_range(end=FakeMT5.candle, periods=300, freq="4h")
        return pd.DataFrame({"time": t, "open": 4000.0, "high": 4001.0,
                             "low": 3999.0, "close": 4000.0})


def _always_sell(symbol, df, **kw):
    sig = new_signal(symbol)
    sig.direction, sig.entry, sig.stop = "sell", 4000.0, 4050.0
    sig.tp1 = sig.tp2 = sig.tp3 = 3900.0
    sig.rr = 2.0
    return approve(sig)


@pytest.fixture
def runner(tmp_path, monkeypatch):
    fake = types.ModuleType("nazon.core.mt5_connector")
    fake.MT5Connector = FakeMT5
    monkeypatch.setitem(sys.modules, "nazon.core.mt5_connector", fake)
    import nazon.core.signal_engine as se
    monkeypatch.setattr(se, "analyse", _always_sell)
    from nazon import config
    monkeypatch.setattr(config, "JOURNAL_DB", str(tmp_path / "j.db"))
    import nazon_auto
    monkeypatch.setattr(nazon_auto, "LOG_FILE", tmp_path / "auto.log")
    return nazon_auto, tmp_path / "j.db"


def test_runner_does_not_stack_trades(runner):
    nazon_auto, db = runner
    for k in range(6):                                   # six new H4 candles
        FakeMT5.candle = pd.Timestamp("2026-06-29 12:00") + pd.Timedelta(hours=4 * k)
        nazon_auto.run_scan()
    conn = J.connect(db)
    approved = conn.execute("SELECT COUNT(*) FROM signals WHERE approved=1").fetchone()[0]
    blocked = conn.execute("SELECT COUNT(*) FROM signals WHERE reject_reason LIKE "
                           "'position already open%'").fetchone()[0]
    assert approved == 1          # before the fix: 6 stacked sells
    assert blocked == 5


def test_runner_allows_a_new_trade_after_the_old_one_closes(runner):
    nazon_auto, db = runner
    FakeMT5.candle = pd.Timestamp("2026-06-29 12:00")
    nazon_auto.run_scan()
    conn = J.connect(db)
    first = open_paper_trades(conn)[0]["id"]
    _close(conn, first, 1.5, datetime.now().isoformat(timespec="seconds"))
    FakeMT5.candle = pd.Timestamp("2026-06-29 16:00")
    nazon_auto.run_scan()
    assert len(open_paper_trades(conn)) == 1
    assert open_paper_trades(conn)[0]["id"] != first
