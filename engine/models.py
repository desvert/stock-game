"""Persistent data model: portfolios and their transaction log.

Holdings and cost basis are *derived* from the transaction log (see
engine/valuation.py) rather than stored redundantly, so there is exactly one
source of truth and no risk of a position table drifting out of sync with
the trades that produced it.
"""
from __future__ import annotations

import enum
from datetime import date, datetime
from typing import Optional

from sqlmodel import Field, SQLModel


class TradeAction(str, enum.Enum):
    BUY = "BUY"
    SELL = "SELL"


class Portfolio(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    name: str = Field(index=True, unique=True)
    starting_cash: float
    cash: float
    created_at: datetime = Field(default_factory=datetime.utcnow)


class Transaction(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    portfolio_id: int = Field(foreign_key="portfolio.id", index=True)
    trade_date: date = Field(index=True)
    action: TradeAction
    ticker: str = Field(index=True)
    shares: float
    price: float
    cash_after: float
    created_at: datetime = Field(default_factory=datetime.utcnow)

    @property
    def amount(self) -> float:
        """Signed cash impact: negative for buys, positive for sells."""
        signed = self.shares if self.action == TradeAction.SELL else -self.shares
        return signed * self.price


class WatchlistItem(SQLModel, table=True):
    """A ticker the user is keeping an eye on. Global (not per-portfolio): a
    watchlist is about what you're considering, not what you own."""

    id: Optional[int] = Field(default=None, primary_key=True)
    ticker: str = Field(index=True, unique=True)
    added_at: datetime = Field(default_factory=datetime.utcnow)
