"""yfinance access with a local SQLite cache.

Two kinds of data, cached differently:

* **Current quotes** — change constantly, so cached with a short TTL
  (default 60s). A manual refresh can bypass the cache. If yfinance is
  unreachable (offline) we fall back to the last cached quote, however
  stale, rather than crashing the app.
* **Historical daily closes** — a completed trading day's close never
  changes, so once fetched it is cached indefinitely and never re-fetched
  for the same ticker/date.

This module is the only place that talks to yfinance; the rest of the
engine only ever calls `get_current_price` / `price_as_of` /
`get_close_series`, which is what makes it easy to swap in a different data
source later.
"""
from __future__ import annotations

import os
import sqlite3
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Optional

import pandas as pd
import yfinance as yf

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
CACHE_DB_PATH = os.path.join(DATA_DIR, "price_cache.db")

DEFAULT_QUOTE_TTL_SECONDS = 60
# How far back to look for a prior trading day's close when the requested
# date has no data (weekend/holiday). 10 calendar days comfortably covers
# any holiday cluster.
MAX_BACKFILL_DAYS = 10


class MarketDataError(Exception):
    """Base class for market-data problems."""


class UnknownTickerError(MarketDataError):
    """Raised when a ticker returns no data at all (bad/delisted symbol)."""


@dataclass
class Quote:
    ticker: str
    price: float
    as_of: datetime
    source: str  # "live" | "stale-cache"


def _connect(db_path: str = CACHE_DB_PATH) -> sqlite3.Connection:
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.execute(
        """CREATE TABLE IF NOT EXISTS quote_cache (
            ticker TEXT PRIMARY KEY,
            price REAL NOT NULL,
            fetched_at TEXT NOT NULL
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS price_history (
            ticker TEXT NOT NULL,
            trade_date TEXT NOT NULL,
            close REAL NOT NULL,
            PRIMARY KEY (ticker, trade_date)
        )"""
    )
    return conn


class MarketData:
    """Wraps yfinance with a local cache. One instance per process is fine;
    a fresh instance (e.g. in tests) can point at its own cache file."""

    def __init__(self, db_path: str = CACHE_DB_PATH, ticker_factory=yf.Ticker):
        self.db_path = db_path
        self._ticker_factory = ticker_factory

    def _conn(self) -> sqlite3.Connection:
        return _connect(self.db_path)

    # ---- current quotes (short-TTL cache) --------------------------------

    def get_current_price(
        self, ticker: str, ttl_seconds: int = DEFAULT_QUOTE_TTL_SECONDS, force_refresh: bool = False
    ) -> Quote:
        ticker = ticker.upper().strip()
        conn = self._conn()
        try:
            row = conn.execute(
                "SELECT price, fetched_at FROM quote_cache WHERE ticker = ?", (ticker,)
            ).fetchone()

            if not force_refresh and row is not None:
                cached_price, fetched_at = row
                age = (datetime.utcnow() - datetime.fromisoformat(fetched_at)).total_seconds()
                if age <= ttl_seconds:
                    return Quote(ticker, cached_price, datetime.fromisoformat(fetched_at), "live")

            try:
                price = self._fetch_live_price(ticker)
            except MarketDataError:
                if row is not None:
                    cached_price, fetched_at = row
                    return Quote(ticker, cached_price, datetime.fromisoformat(fetched_at), "stale-cache")
                raise

            now = datetime.utcnow()
            conn.execute(
                "INSERT INTO quote_cache (ticker, price, fetched_at) VALUES (?, ?, ?) "
                "ON CONFLICT(ticker) DO UPDATE SET price = excluded.price, fetched_at = excluded.fetched_at",
                (ticker, price, now.isoformat()),
            )
            conn.commit()
            return Quote(ticker, price, now, "live")
        finally:
            conn.close()

    def _fetch_live_price(self, ticker: str) -> float:
        try:
            t = self._ticker_factory(ticker)
            fast_info = getattr(t, "fast_info", None)
            if fast_info is not None:
                price = fast_info.get("lastPrice") if hasattr(fast_info, "get") else getattr(fast_info, "last_price", None)
                if price:
                    return float(price)
            hist = t.history(period="5d")
            if hist is None or hist.empty:
                raise UnknownTickerError(f"No price data found for '{ticker}'")
            return float(hist["Close"].dropna().iloc[-1])
        except UnknownTickerError:
            raise
        except Exception as exc:  # network errors, yfinance internals, etc.
            raise MarketDataError(f"Failed to fetch a live price for '{ticker}': {exc}") from exc

    # ---- historical closes (permanent cache) ------------------------------

    def get_close_series(self, ticker: str, start: date, end: date) -> pd.Series:
        """Daily closes for `ticker` in [start, end], cached in SQLite.
        Returns a pandas Series indexed by date, sorted ascending."""
        ticker = ticker.upper().strip()
        conn = self._conn()
        try:
            self._ensure_history_cached(conn, ticker, start, end)
            rows = conn.execute(
                "SELECT trade_date, close FROM price_history "
                "WHERE ticker = ? AND trade_date BETWEEN ? AND ? ORDER BY trade_date",
                (ticker, start.isoformat(), end.isoformat()),
            ).fetchall()
        finally:
            conn.close()

        if not rows:
            raise UnknownTickerError(f"No historical data found for '{ticker}' between {start} and {end}")

        idx = [date.fromisoformat(r[0]) for r in rows]
        return pd.Series([r[1] for r in rows], index=pd.DatetimeIndex(idx))

    def _ensure_history_cached(self, conn: sqlite3.Connection, ticker: str, start: date, end: date) -> None:
        cached_dates = {
            r[0]
            for r in conn.execute(
                "SELECT trade_date FROM price_history WHERE ticker = ? AND trade_date BETWEEN ? AND ?",
                (ticker, start.isoformat(), end.isoformat()),
            ).fetchall()
        }
        # Business-day count is a cheap upper bound on how many rows we'd
        # expect; if we're short, go fetch the whole range from yfinance.
        expected = pd.bdate_range(start, end)
        if len(cached_dates) >= len(expected):
            return

        try:
            data = yf.download(
                ticker,
                start=start.isoformat(),
                end=(end + timedelta(days=1)).isoformat(),
                progress=False,
                auto_adjust=False,
                multi_level_index=False,
            )
        except Exception as exc:
            if cached_dates:
                return  # work with what we already have if offline
            raise MarketDataError(f"Failed to fetch historical data for '{ticker}': {exc}") from exc

        if data is None or data.empty:
            if cached_dates:
                return
            raise UnknownTickerError(f"No historical data found for '{ticker}'")

        rows = [
            (ticker, ts.date().isoformat(), float(close))
            for ts, close in data["Close"].dropna().items()
        ]
        conn.executemany(
            "INSERT OR REPLACE INTO price_history (ticker, trade_date, close) VALUES (?, ?, ?)",
            rows,
        )
        conn.commit()

    def price_as_of(self, ticker: str, on_date: date) -> Optional[float]:
        """The close on `on_date`, or the most recent prior trading day's
        close if `on_date` has no data (weekend/holiday). None if nothing
        is found within MAX_BACKFILL_DAYS."""
        window_start = on_date - timedelta(days=MAX_BACKFILL_DAYS)
        series = self.get_close_series(ticker, window_start, on_date)
        series = series[series.index <= pd.Timestamp(on_date)]
        if series.empty:
            return None
        return float(series.iloc[-1])

    def validate_ticker(self, ticker: str) -> bool:
        try:
            self.get_current_price(ticker)
            return True
        except MarketDataError:
            return False


market_data = MarketData()
