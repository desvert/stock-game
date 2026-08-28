from datetime import date

import pytest
from sqlmodel import Session, SQLModel, create_engine

from engine.market_data import MarketData, Quote


@pytest.fixture()
def engine():
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(eng)
    return eng


@pytest.fixture()
def session(engine):
    with Session(engine) as s:
        yield s


class FakeMarketData(MarketData):
    """A MarketData stand-in with fixed prices, no network access."""

    def __init__(self, prices: dict[str, float], history: dict[str, dict[date, float]] | None = None):
        # deliberately skip MarketData.__init__ (no sqlite cache file needed)
        self.prices = dict(prices)
        self.history = history or {}

    def get_current_price(self, ticker: str, ttl_seconds: int = 60, force_refresh: bool = False) -> Quote:
        ticker = ticker.upper().strip()
        if ticker not in self.prices:
            from engine.market_data import UnknownTickerError

            raise UnknownTickerError(f"No price for '{ticker}'")
        from datetime import datetime

        return Quote(ticker, self.prices[ticker], datetime.utcnow(), "live")

    def price_as_of(self, ticker: str, on_date: date):
        ticker = ticker.upper().strip()
        day_prices = self.history.get(ticker)
        if not day_prices:
            return self.prices.get(ticker)
        eligible = {d: p for d, p in day_prices.items() if d <= on_date}
        if not eligible:
            return None
        return eligible[max(eligible)]

    def get_close_series(self, ticker: str, start: date, end: date):
        import pandas as pd

        ticker = ticker.upper().strip()
        day_prices = self.history.get(ticker, {})
        items = sorted((d, p) for d, p in day_prices.items() if start <= d <= end)
        if not items:
            return pd.Series(dtype=float)
        idx = [d for d, _ in items]
        return pd.Series([p for _, p in items], index=pd.DatetimeIndex(idx))


@pytest.fixture()
def fake_market_data():
    return FakeMarketData(prices={"AAPL": 150.0, "MSFT": 300.0, "SPY": 500.0})
