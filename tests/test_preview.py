from datetime import date

import pytest

from engine.market_data import MarketDataError
from engine.models import TradeAction
from engine.portfolio_service import create_portfolio
from engine.trading import buy, preview_trade


def test_price_only_check_returns_quote_and_no_estimate(session, fake_market_data):
    portfolio = create_portfolio(session, "Test", 10000.0)
    p = preview_trade(session, portfolio.id, "aapl", TradeAction.BUY, market_data=fake_market_data)

    assert p.ticker == "AAPL"
    assert p.price == 150.0
    assert p.shares is None and p.estimated_total is None and p.cash_after is None
    assert p.error is None
    assert p.cash_before == pytest.approx(10000.0)


def test_share_preview_estimates_buy_without_recording(session, fake_market_data):
    portfolio = create_portfolio(session, "Test", 10000.0)
    p = preview_trade(session, portfolio.id, "AAPL", TradeAction.BUY, shares=10, market_data=fake_market_data)

    assert p.estimated_total == pytest.approx(1500.0)
    assert p.cash_after == pytest.approx(8500.0)
    assert p.error is None
    assert portfolio.cash == pytest.approx(10000.0)  # nothing recorded
    assert p.held_shares == 0.0


def test_dollar_preview_converts_to_shares(session, fake_market_data):
    portfolio = create_portfolio(session, "Test", 10000.0)
    p = preview_trade(session, portfolio.id, "AAPL", TradeAction.BUY, dollar_amount=1500.0, market_data=fake_market_data)

    assert p.shares == pytest.approx(10.0)
    assert p.estimated_total == pytest.approx(1500.0)


def test_preview_flags_unaffordable_buy_without_raising(session, fake_market_data):
    portfolio = create_portfolio(session, "Test", 1000.0)
    p = preview_trade(session, portfolio.id, "AAPL", TradeAction.BUY, shares=100, market_data=fake_market_data)

    assert p.error is not None and "Insufficient cash" in p.error


def test_preview_sell_uses_held_shares(session, fake_market_data):
    portfolio = create_portfolio(session, "Test", 10000.0)
    buy(session, portfolio.id, "AAPL", 5, market_data=fake_market_data)

    ok = preview_trade(session, portfolio.id, "AAPL", TradeAction.SELL, shares=4, market_data=fake_market_data)
    assert ok.held_shares == pytest.approx(5.0)
    assert ok.error is None
    assert ok.cash_after == pytest.approx(10000.0 - 750.0 + 600.0)

    bad = preview_trade(session, portfolio.id, "AAPL", TradeAction.SELL, shares=10, market_data=fake_market_data)
    assert bad.error is not None and "only 5.0 held" in bad.error


def test_preview_unknown_ticker_raises(session, fake_market_data):
    portfolio = create_portfolio(session, "Test", 10000.0)
    with pytest.raises(MarketDataError):
        preview_trade(session, portfolio.id, "NOPE", TradeAction.BUY, shares=1, market_data=fake_market_data)


def test_preview_rejects_non_positive_size(session, fake_market_data):
    from engine.trading import TradeError

    portfolio = create_portfolio(session, "Test", 10000.0)
    with pytest.raises(TradeError):
        preview_trade(session, portfolio.id, "AAPL", TradeAction.BUY, shares=0, market_data=fake_market_data)
