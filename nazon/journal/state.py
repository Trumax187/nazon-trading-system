"""
NAZON — Live state rebuilt from the journal
===========================================
Before this module, the auto-runner passed `open_positions=[]` and never
updated the kill switch's DayState. Result: NAZON believed it was always flat,
re-approved the same setup every 4 hours, and stacked up to 9 paper trades on
one move (40 of the first 49 demo trades overlapped another open trade).

This module answers two questions from the journal itself, every run:
  1. What is open right now?   -> approved signals not yet scored by the
                                  outcome resolver (paper positions).
  2. What has today done?      -> realized P&L and the loss streak from trades
                                  closed today.

It RECOMPUTES the state each time instead of incrementing counters, so a
restart, a crash, or running the script twice can never double-count.
"""

from __future__ import annotations

import sqlite3
from datetime import date

from nazon.core.correlation import OpenPosition
from nazon.core.kill_switch import DayState


def open_paper_trades(conn: sqlite3.Connection, symbol: str | None = None) -> list[sqlite3.Row]:
    """Approved signals that have no trades row yet = positions still open."""
    sql = """SELECT s.* FROM signals s
             LEFT JOIN trades t ON t.signal_id = s.id
             WHERE s.approved = 1 AND t.id IS NULL"""
    args: tuple = ()
    if symbol:
        sql += " AND s.symbol = ?"
        args = (symbol,)
    return conn.execute(sql + " ORDER BY s.ts", args).fetchall()


def open_positions(conn: sqlite3.Connection) -> list[OpenPosition]:
    """Open paper trades in the shape the correlation check expects."""
    return [OpenPosition(symbol=r["symbol"], direction=r["direction"])
            for r in open_paper_trades(conn)]


def trades_closed_on(conn: sqlite3.Connection, day: date) -> list[sqlite3.Row]:
    """Trades whose exit happened on `day`, oldest first."""
    return conn.execute(
        """SELECT * FROM trades
           WHERE closed_ts IS NOT NULL AND substr(closed_ts, 1, 10) = ?
           ORDER BY closed_ts, id""",
        (day.isoformat(),),
    ).fetchall()


def rebuild_day_state(conn: sqlite3.Connection, today: date,
                      balance: float, risk_pct: float) -> DayState:
    """
    Build today's DayState from the journal.

    starting_balance : the saved value for today if there is one, else `balance`.
    realized_pnl     : sum of today's closed trades. Paper trades have no cash
                       P&L, so use R x (starting_balance x risk_pct).
    consecutive_losses: losing streak among today's closed trades (a win resets
                       it, breakeven leaves it alone -- same as register_close).
    open_trades      : number of open paper trades across all symbols.
    halted_reason    : kept if today was already halted (halts are sticky).
    """
    saved = conn.execute("SELECT * FROM days WHERE trading_day = ?",
                         (today.isoformat(),)).fetchone()
    start = saved["starting_balance"] if saved else balance
    halted = (saved["halted_reason"] or "") if saved else ""

    risk_cash = start * risk_pct
    realized, streak = 0.0, 0
    for t in trades_closed_on(conn, today):
        if t["pnl"] is not None:
            pnl = t["pnl"]
        elif t["r_multiple"] is not None:
            pnl = t["r_multiple"] * risk_cash
        else:
            continue
        realized += pnl
        if pnl < 0:
            streak += 1
        elif pnl > 0:
            streak = 0

    return DayState(trading_day=today, starting_balance=start,
                    realized_pnl=realized, consecutive_losses=streak,
                    open_trades=len(open_paper_trades(conn)),
                    halted_reason=halted)
