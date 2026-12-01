# ============================================================
# nazon_trend_auto.py — paper-trading runner for the Trend Baseline (System C)
#
# Run once a day, after the daily candle closes (Windows Task Scheduler,
# e.g. 01:30 Lusaka time). Missed a day? The next run catches up on every
# closed bar it hasn't seen, so nothing is skipped.
#
# PAPER ONLY: it places NO orders. It records what System C would do, with the
# lot size it would use, in two tables inside nazon_journal.db:
#   trend_state  — one row per symbol: flat / pending / open, stop, etc.
#   trend_trades — every closed paper trade with its R-multiple
#
# First run per symbol: replays recent history silently to get in sync.
# If that leaves a position open, it is marked inherited (forward=0) so
# analysis can exclude it — only trades that START after today count.
# ============================================================
import sqlite3
import traceback
from datetime import datetime
from pathlib import Path

import pandas as pd

from nazon import config
from nazon.strategies import trend_baseline as tb

LOG_FILE = Path(__file__).parent / "nazon_trend_auto.log"
HISTORY_BARS = tb.ENTRY_N + tb.ATR_N + 60


def log(msg: str):
    line = f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}  {msg}"
    print(line)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def init_tables(conn: sqlite3.Connection):
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS trend_state (
            symbol TEXT PRIMARY KEY, status TEXT, direction TEXT,
            signal_time TEXT, risk REAL, entry_time TEXT, entry REAL,
            stop REAL, last_bar_time TEXT, lots REAL, forward INTEGER DEFAULT 1,
            updated_ts TEXT
        );
        CREATE TABLE IF NOT EXISTS trend_trades (
            id INTEGER PRIMARY KEY AUTOINCREMENT, strategy TEXT, symbol TEXT,
            direction TEXT, signal_time TEXT, entry_time TEXT, entry REAL,
            initial_stop REAL, risk REAL, exit_time TEXT, exit_price REAL,
            r_gross REAL, r_net REAL, lots REAL, forward INTEGER, logged_ts TEXT
        );
    """)
    conn.commit()


def load_state(conn, symbol):
    row = conn.execute("SELECT * FROM trend_state WHERE symbol=?", (symbol,)).fetchone()
    if not row:
        return None, None, 1
    st = tb.TrendState(symbol=symbol, status=row["status"], direction=row["direction"],
                       signal_time=row["signal_time"], risk=row["risk"],
                       entry_time=row["entry_time"], entry=row["entry"],
                       stop=row["stop"], last_bar_time=row["last_bar_time"])
    return st, row["lots"], row["forward"]


def save_state(conn, st: tb.TrendState, lots, forward):
    conn.execute("""INSERT INTO trend_state (symbol, status, direction, signal_time,
                       risk, entry_time, entry, stop, last_bar_time, lots, forward, updated_ts)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(symbol) DO UPDATE SET status=excluded.status,
                       direction=excluded.direction, signal_time=excluded.signal_time,
                       risk=excluded.risk, entry_time=excluded.entry_time,
                       entry=excluded.entry, stop=excluded.stop,
                       last_bar_time=excluded.last_bar_time, lots=excluded.lots,
                       forward=excluded.forward, updated_ts=excluded.updated_ts""",
                 (st.symbol, st.status, st.direction, st.signal_time, st.risk,
                  st.entry_time, st.entry, st.stop, st.last_bar_time, lots, forward,
                  datetime.now().isoformat(timespec="seconds")))
    conn.commit()


def record_trade(conn, tr: dict, lots, forward):
    conn.execute("""INSERT INTO trend_trades (strategy, symbol, direction, signal_time,
                       entry_time, entry, initial_stop, risk, exit_time, exit_price,
                       r_gross, r_net, lots, forward, logged_ts)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                 (tr["strategy"], tr["symbol"], tr["direction"], tr["signal_time"],
                  tr["entry_time"], tr["entry"], tr["initial_stop"], tr["risk"],
                  tr["exit_time"], tr["exit_price"], tr["r_gross"], tr["r_net"],
                  lots, forward, datetime.now().isoformat(timespec="seconds")))
    conn.commit()


def process_symbol(conn, symbol: str, d1: pd.DataFrame, balance: float,
                   money_per_price_unit: float | None, volume_step=0.01, volume_min=0.01):
    """Feed every closed bar not yet seen into tb.step(). Pure apart from the
    DB, so it is unit-tested without MT5."""
    bars = tb.add_indicators(d1)
    st, lots, forward = load_state(conn, symbol)
    first_run = st is None
    if first_run:
        st, lots, forward = tb.TrendState(symbol=symbol), None, 1

    new = bars if first_run else bars[bars["time"].astype(str) > (st.last_bar_time or "")]
    if new.empty:
        log(f"TREND {symbol}: no new closed bar (last {st.last_bar_time}).")
        return st

    for _, bar in new.iterrows():
        was = st.status
        tr = tb.step(st, bar)
        if tr:
            if not first_run:
                record_trade(conn, tr, lots, forward)
                log(f"TREND {symbol}: CLOSED {tr['direction']} {tr['entry']:.3f} -> "
                    f"{tr['exit_price']:.3f} = {tr['r_net']:+.2f}R"
                    + ("" if forward else " (inherited, excluded)"))
            lots, forward = None, 1
        if was == "flat" and st.status == "pending":
            lots = (tb.lots_for(balance, config.RISK_PCT, st.risk, money_per_price_unit,
                                volume_step, volume_min)
                    if (balance and money_per_price_unit) else None)
            forward = 0 if first_run else 1
            if not first_run:
                log(f"TREND {symbol}: SIGNAL {st.direction.upper()} on {st.signal_time} "
                    f"— enters next open, stop {tb.ATR_MULT}xATR = {st.risk:.3f}, "
                    f"paper lots {lots}")
                if lots == 0 and balance and money_per_price_unit:
                    min_risk = volume_min * st.risk * money_per_price_unit
                    log(f"TREND {symbol}: WARNING — even {volume_min} lot risks "
                        f"{min_risk:.2f} ({100 * min_risk / balance:.1f}% of balance), "
                        f"above the {config.RISK_PCT:.0%} limit. Tracked on paper only.")

    if first_run:
        if st.status in ("open", "pending"):
            forward = 0
        log(f"TREND {symbol}: first run — synced on {len(bars)} bars; now {st.status}"
            + (f" {st.direction} (inherited, not counted)" if st.status != "flat" else ""))
    elif st.status == "open":
        log(f"TREND {symbol}: OPEN {st.direction} from {st.entry:.3f}, "
            f"stop now {st.stop:.3f}")
    save_state(conn, st, lots, forward)
    return st


def run():
    from nazon.core.mt5_connector import MT5Connector
    nazon = MT5Connector()
    if not nazon.connect():
        log("TREND skipped — could not connect to MT5 (terminal closed?).")
        return
    try:
        import MetaTrader5 as mt5
        balance = nazon.get_balance()
        conn = sqlite3.connect(config.JOURNAL_DB)
        conn.row_factory = sqlite3.Row
        init_tables(conn)
        for symbol in config.PAIRS:
            d1 = nazon.get_daily_candles(symbol, count=HISTORY_BARS)
            if d1 is None or len(d1) < tb.ENTRY_N + tb.ATR_N + 2:
                log(f"TREND {symbol}: not enough daily candles.")
                continue
            info = mt5.symbol_info(symbol)
            mppu = (info.trade_tick_value / info.trade_tick_size
                    if info and info.trade_tick_size else None)
            process_symbol(conn, symbol, d1, balance, mppu,
                           info.volume_step if info else 0.01,
                           info.volume_min if info else 0.01)
        conn.close()
    finally:
        nazon.disconnect()


if __name__ == "__main__":
    log("--- NAZON trend run start ---")
    try:
        run()
    except Exception:
        log("TREND ERROR:\n" + traceback.format_exc())
    log("--- NAZON trend run end ---\n")
