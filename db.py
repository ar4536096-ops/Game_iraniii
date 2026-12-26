"""SQLite wallet / stats storage for the casino bot."""
from __future__ import annotations

import sqlite3
import threading
from datetime import date

START_BALANCE = 1000
DAILY_BONUS = 500


class Database:
    def __init__(self, path: str = "casino.db"):
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock, self._conn:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS users (
                    user_id      INTEGER PRIMARY KEY,
                    username     TEXT DEFAULT '',
                    balance      INTEGER NOT NULL DEFAULT 1000,
                    games_played INTEGER NOT NULL DEFAULT 0,
                    wins         INTEGER NOT NULL DEFAULT 0,
                    losses       INTEGER NOT NULL DEFAULT 0,
                    biggest_win  INTEGER NOT NULL DEFAULT 0,
                    last_daily   TEXT DEFAULT ''
                )
                """
            )

    # ------------------------------------------------------------ users
    def get_or_create_user(self, user_id: int, username: str = "") -> dict:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR IGNORE INTO users (user_id, username, balance) VALUES (?, ?, ?)",
                (user_id, username or "", START_BALANCE),
            )
            if username:
                self._conn.execute(
                    "UPDATE users SET username = ? WHERE user_id = ?",
                    (username, user_id),
                )
            row = self._conn.execute(
                "SELECT * FROM users WHERE user_id = ?", (user_id,)
            ).fetchone()
        return dict(row)

    def get_balance(self, user_id: int, username: str = "") -> int:
        return self.get_or_create_user(user_id, username)["balance"]

    # ------------------------------------------------------------ money
    def debit(self, user_id: int, amount: int) -> bool:
        """Take `amount` stake. False (and no change) if balance too low."""
        if amount <= 0:
            return False
        with self._lock, self._conn:
            cur = self._conn.execute(
                "UPDATE users SET balance = balance - ? "
                "WHERE user_id = ? AND balance >= ?",
                (amount, user_id, amount),
            )
            return cur.rowcount == 1

    def credit(self, user_id: int, amount: int) -> int:
        if amount <= 0:
            return self.get_balance(user_id)
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE users SET balance = balance + ? WHERE user_id = ?",
                (amount, user_id),
            )
            row = self._conn.execute(
                "SELECT balance FROM users WHERE user_id = ?", (user_id,)
            ).fetchone()
        return row["balance"] if row else 0

    def record_result(self, user_id: int, bet: int, payout: int) -> None:
        """Call after a settled game (stake already debited, payout credited)."""
        profit = payout - bet
        with self._lock, self._conn:
            self._conn.execute(
                """
                UPDATE users SET
                    games_played = games_played + 1,
                    wins         = wins + ?,
                    losses       = losses + ?,
                    biggest_win  = MAX(biggest_win, ?)
                WHERE user_id = ?
                """,
                (1 if profit > 0 else 0, 1 if profit < 0 else 0,
                 max(profit, 0), user_id),
            )

    def claim_daily(self, user_id: int, username: str = "",
                    amount: int = DAILY_BONUS, today: str | None = None) -> bool:
        """Daily faucet. True if claimed now, False if already claimed today."""
        today = today or date.today().isoformat()
        self.get_or_create_user(user_id, username)
        with self._lock, self._conn:
            cur = self._conn.execute(
                "UPDATE users SET balance = balance + ?, last_daily = ? "
                "WHERE user_id = ? AND last_daily != ?",
                (amount, today, user_id, today),
            )
            return cur.rowcount == 1

    # ------------------------------------------------------------ misc
    def top_users(self, limit: int = 10) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT user_id, username, balance, biggest_win FROM users "
                "ORDER BY balance DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def close(self) -> None:
        with self._lock:
            self._conn.close()
