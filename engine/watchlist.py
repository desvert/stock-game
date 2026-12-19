"""Watchlist: tickers the user is tracking without owning them. Global to the
app (not tied to a portfolio). Quotes come from the same cached market data
the trading code uses."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from sqlmodel import Session, select

from .market_data import MarketData, MarketDataError, market_data as default_market_data
from .models import WatchlistItem


@dataclass
class WatchlistRow:
    ticker: str
    added_at: datetime
    price: Optional[float]  # None if no quote could be fetched
    as_of: Optional[datetime]
    source: Optional[str]  # "live" | "stale-cache" | None
    error: Optional[str] = None


def normalize_ticker(ticker: str) -> str:
    return ticker.upper().strip()


def add_to_watchlist(session: Session, ticker: str) -> WatchlistItem:
    """Add a ticker. Raises ValueError if it's empty or already watched.
    Doesn't check that the ticker exists; the quote column shows that."""
    ticker = normalize_ticker(ticker)
    if not ticker:
        raise ValueError("Enter a ticker to watch")
    existing = session.exec(select(WatchlistItem).where(WatchlistItem.ticker == ticker)).first()
    if existing is not None:
        raise ValueError(f"{ticker} is already on your watchlist")
    item = WatchlistItem(ticker=ticker)
    session.add(item)
    session.commit()
    session.refresh(item)
    return item


def remove_from_watchlist(session: Session, ticker: str) -> bool:
    """Remove a ticker. Returns False if it wasn't on the list."""
    ticker = normalize_ticker(ticker)
    item = session.exec(select(WatchlistItem).where(WatchlistItem.ticker == ticker)).first()
    if item is None:
        return False
    session.delete(item)
    session.commit()
    return True


def list_watchlist(session: Session) -> list[WatchlistItem]:
    return list(session.exec(select(WatchlistItem).order_by(WatchlistItem.ticker)).all())


def get_watchlist_rows(
    session: Session,
    market_data: MarketData = default_market_data,
    ttl_seconds: int = 60,
    force_refresh: bool = False,
) -> list[WatchlistRow]:
    """Each watched ticker with its current quote. A failed quote doesn't stop
    the others; it's reported on that row instead."""
    rows: list[WatchlistRow] = []
    for item in list_watchlist(session):
        try:
            quote = market_data.get_current_price(item.ticker, ttl_seconds=ttl_seconds, force_refresh=force_refresh)
            rows.append(
                WatchlistRow(item.ticker, item.added_at, quote.price, quote.as_of, quote.source)
            )
        except MarketDataError as e:
            rows.append(WatchlistRow(item.ticker, item.added_at, None, None, None, error=str(e)))
    return rows
