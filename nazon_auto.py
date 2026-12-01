# ============================================================
# nazon_auto.py — NAZON automatic runner (for Windows Task Scheduler)
# Runs the demo scan AND resolves any closed trades, every time it
# fires. Wrapped in error handling so a hiccup (MT5 not open, no
# internet) just logs the problem instead of crashing — the next
# scheduled run will simply try again.
#
# Writes a small log to nazon_auto.log so you can see, anytime, that
# it has been running while you were away.
# ============================================================
import sys
import traceback
from datetime import datetime
from pathlib import Path

LOG_FILE = Path(__file__).parent / "nazon_auto.log"


def log(msg: str):
    """Append a timestamped line to the auto-log AND print it."""
    line = f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}  {msg}"
    print(line)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass  # never let logging itself crash the run


def run_scan():
    """Run the demo scan (logs new signals).

    One position per symbol: if a paper trade is still open on a symbol, no
    new entry is considered for it (same rule the backtester uses). The kill
    switch gets REAL state rebuilt from the journal, not an empty default.
    """
    from nazon.core.mt5_connector import MT5Connector
    from nazon.core.signal_engine import analyse
    from nazon.journal import trade_logger as J
    from nazon.journal.state import open_paper_trades, open_positions, rebuild_day_state
    from nazon import config
    from datetime import date

    nazon = MT5Connector()
    if not nazon.connect():
        log("SCAN skipped — could not connect to MT5 (terminal closed?).")
        return

    balance = nazon.get_balance()
    conn = J.connect(config.JOURNAL_DB)
    day = rebuild_day_state(conn, date.today(), balance, config.RISK_PCT)
    log(f"STATE: open={day.open_trades} realized={day.realized_pnl:.2f} "
        f"loss_streak={day.consecutive_losses} halted='{day.halted_reason}'")

    for symbol in ["XAUUSDm"]:
        df = nazon.get_candles(symbol)
        if df is None or len(df) < 200:
            log(f"SCAN {symbol}: not enough candles.")
            continue
        candle_time = df.iloc[-1]["time"]
        if J.already_logged_candle(conn, symbol, candle_time):
            log(f"SCAN {symbol}: candle {candle_time} already logged — skipped.")
            continue

        still_open = open_paper_trades(conn, symbol)
        if still_open:
            sid = J.log_signal(
                conn, ts=datetime.now().isoformat(timespec="seconds"), symbol=symbol,
                direction="none", confidence=None, regime=None, strategies="",
                entry=None, stop=None, tp1=None, tp2=None, tp3=None, lots=None,
                rr=None, approved=False,
                reject_reason=f"position already open on {symbol} "
                              f"(signal #{still_open[0]['id']}) — one at a time")
            J.set_candle_time(conn, sid, candle_time)
            log(f"SCAN {symbol}: position still open (signal #{still_open[0]['id']}) "
                f"— no new entry.")
            continue

        spread = nazon.get_spread(symbol)
        point = config.SYMBOLS[symbol]["point"]
        d1 = nazon.get_daily_candles(symbol, count=60)   # HTF Daily trend filter
        sig = analyse(symbol, df, spread_points=spread, point=point,
                      balance=balance, open_positions=open_positions(conn),
                      day_state=day, d1=d1)
        sid = J.log_signal_obj(conn, sig)
        J.set_candle_time(conn, sid, candle_time)
        if sig.approved:
            day.open_trades += 1          # counts toward the max-open breaker
        log(f"SCAN {symbol}: logged {sig.status} {sig.direction} "
            f"(candle {candle_time}, spread {spread}).")

    J.save_day(conn, day)                 # also persists any halt the gate set
    conn.close()
    nazon.disconnect()


def run_resolve():
    """Score any approved signals that have now closed."""
    from nazon.core.mt5_connector import MT5Connector
    from nazon.journal import trade_logger as J
    from nazon.journal.outcome_resolver import resolve_open_signals
    from nazon import config

    nazon = MT5Connector()
    if not nazon.connect():
        log("RESOLVE skipped — could not connect to MT5.")
        return
    conn = J.connect(config.JOURNAL_DB)
    scored = resolve_open_signals(conn)
    log(f"RESOLVE: scored {scored} newly-closed signal(s).")
    conn.close()
    nazon.disconnect()


if __name__ == "__main__":
    log("--- NAZON auto run start ---")
    # Resolve first: a trade that closed since the last run must free its
    # slot and count toward today's P&L BEFORE the scan decides anything.
    try:
        run_resolve()
    except Exception:
        log("RESOLVE ERROR:\n" + traceback.format_exc())
    try:
        run_scan()
    except Exception:
        log("SCAN ERROR:\n" + traceback.format_exc())
    log("--- NAZON auto run end ---\n")
