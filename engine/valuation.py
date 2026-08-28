"""The valuation engine: reconstructing what a portfolio held, and what it
was worth, as of any date.

Everything here works off a plain list of `Transaction` rows and a
`price_source` callable of the shape `(ticker, as_of_date) -> price | None`.
That's deliberate: "value this portfolio as of today" (Phase 1, live game)
and "value this portfolio as of an arbitrary simulated date" (Phase 2,
backtest replay) are the exact same reconstruction logic, differing only in
which price_source is plugged in — a live/cached quote for "today", a
historical close for any other date. Nothing below hardcodes "today".
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Callable, Dict, Iterable, Optional

import pandas as pd

from .market_data import MarketData
from .models import Transaction, TradeAction

PriceSource = Callable[[str, date], Optional[float]]

# How far before `start` to pull closes so the first row(s) of a history
# still resolve a price if `start` itself lands on a weekend/holiday.
HISTORY_LOOKBACK_DAYS = 10


@dataclass
class PositionSnapshot:
    ticker: str
    shares: float
    total_cost: float  # cost basis of currently-held shares

    @property
    def avg_cost(self) -> float:
        return self.total_cost / self.shares if self.shares else 0.0


@dataclass
class PortfolioSnapshot:
    as_of: date
    cash: float
    positions: Dict[str, PositionSnapshot] = field(default_factory=dict)
    realized_gain: float = 0.0

    def holdings_value(self, price_source: PriceSource) -> float:
        total = 0.0
        for ticker, pos in self.positions.items():
            if pos.shares <= 0:
                continue
            price = price_source(ticker, self.as_of)
            if price is not None:
                total += pos.shares * price
        return total

    def total_value(self, price_source: PriceSource) -> float:
        return self.cash + self.holdings_value(price_source)

    def unrealized_gain(self, price_source: PriceSource) -> float:
        total = 0.0
        for ticker, pos in self.positions.items():
            if pos.shares <= 0:
                continue
            price = price_source(ticker, self.as_of)
            if price is not None:
                total += pos.shares * price - pos.total_cost
        return total


def reconstruct_snapshot(
    starting_cash: float, transactions: Iterable[Transaction], as_of: date
) -> PortfolioSnapshot:
    """Replay the transaction log up to (and including) `as_of` and return
    the resulting cash balance, per-ticker positions (shares + average cost
    basis, via the weighted-average-cost method), and cumulative realized
    gain/loss."""
    cash = starting_cash
    positions: Dict[str, PositionSnapshot] = {}
    realized_gain = 0.0

    relevant = sorted(
        (t for t in transactions if t.trade_date <= as_of),
        key=lambda t: (t.trade_date, t.id or 0),
    )

    for t in relevant:
        pos = positions.setdefault(t.ticker, PositionSnapshot(t.ticker, 0.0, 0.0))
        if t.action == TradeAction.BUY:
            pos.shares += t.shares
            pos.total_cost += t.shares * t.price
            cash -= t.shares * t.price
        else:  # SELL
            avg_cost = pos.avg_cost
            realized_gain += t.shares * (t.price - avg_cost)
            pos.total_cost -= t.shares * avg_cost
            pos.shares -= t.shares
            cash += t.shares * t.price

    return PortfolioSnapshot(as_of=as_of, cash=cash, positions=positions, realized_gain=realized_gain)


def make_historical_price_source(market_data: MarketData) -> PriceSource:
    """A price_source backed purely by cached historical closes (with
    weekend/holiday backfill). Suitable for any past date, including
    Phase-2 backtest replay."""

    def _source(ticker: str, as_of: date) -> Optional[float]:
        return market_data.price_as_of(ticker, as_of)

    return _source


def make_live_price_source(market_data: MarketData, today: Optional[date] = None) -> PriceSource:
    """A price_source that uses the live/cached quote for today's date and
    falls back to historical closes for any earlier date. This is what
    Phase 1 (the live game) uses."""
    today = today or date.today()

    def _source(ticker: str, as_of: date) -> Optional[float]:
        if as_of >= today:
            try:
                return market_data.get_current_price(ticker).price
            except Exception:
                return market_data.price_as_of(ticker, today)
        return market_data.price_as_of(ticker, as_of)

    return _source


def build_value_history(
    starting_cash: float,
    transactions: list[Transaction],
    start: date,
    end: date,
    market_data: MarketData,
    include_live_today: bool = True,
) -> pd.DataFrame:
    """Day-by-day portfolio value from `start` to `end` (inclusive), one row
    per calendar day. Non-trading days carry forward the prior close, which
    is the standard/expected behavior for a "value over time" chart.

    Returns a DataFrame indexed by date with columns: cash, holdings_value,
    total_value.
    """
    if start > end:
        raise ValueError("start must be <= end")

    tickers = sorted({t.ticker for t in transactions if t.trade_date <= end})
    today = date.today()

    close_frames: Dict[str, pd.Series] = {}
    for ticker in tickers:
        try:
            series = market_data.get_close_series(ticker, start - timedelta(days=HISTORY_LOOKBACK_DAYS), end)
        except Exception:
            series = pd.Series(dtype=float)
        close_frames[ticker] = series

    all_days = pd.date_range(start, end, freq="D")

    rows = []
    for day_ts in all_days:
        day = day_ts.date()
        snapshot = reconstruct_snapshot(starting_cash, transactions, day)

        holdings_value = 0.0
        for ticker, pos in snapshot.positions.items():
            if pos.shares <= 0:
                continue
            price = None
            if include_live_today and day == today:
                try:
                    price = market_data.get_current_price(ticker).price
                except Exception:
                    price = None
            if price is None:
                series = close_frames.get(ticker, pd.Series(dtype=float))
                asof_series = series[series.index <= day_ts]
                if not asof_series.empty:
                    price = float(asof_series.iloc[-1])
            if price is not None:
                holdings_value += pos.shares * price

        rows.append(
            {
                "date": day,
                "cash": snapshot.cash,
                "holdings_value": holdings_value,
                "total_value": snapshot.cash + holdings_value,
            }
        )

    return pd.DataFrame(rows).set_index("date")
