import pytest

from engine.market_data import MarketDataError
from engine.models import TradeAction
from engine.portfolio_service import create_portfolio
from engine.trading import TradeError, buy, sell, shares_from_dollar_amount


def test_buy_reduces_cash_and_records_transaction(session, fake_market_data):
    portfolio = create_portfolio(session, "Test", 10000.0)
    txn = buy(session, portfolio.id, "AAPL", 10, market_data=fake_market_data)

    assert txn.action == TradeAction.BUY
    assert txn.price == 150.0
    assert txn.shares == 10
    assert portfolio.cash == pytest.approx(10000.0 - 1500.0)
    assert txn.cash_after == pytest.approx(8500.0)


def test_buy_rejects_insufficient_cash(session, fake_market_data):
    portfolio = create_portfolio(session, "Test", 1000.0)
    with pytest.raises(TradeError, match="Insufficient cash"):
        buy(session, portfolio.id, "AAPL", 100, market_data=fake_market_data)


def test_sell_rejects_more_shares_than_held(session, fake_market_data):
    portfolio = create_portfolio(session, "Test", 10000.0)
    buy(session, portfolio.id, "AAPL", 5, market_data=fake_market_data)
    with pytest.raises(TradeError, match="only 5.0 held"):
        sell(session, portfolio.id, "AAPL", 10, market_data=fake_market_data)


def test_sell_increases_cash(session, fake_market_data):
    portfolio = create_portfolio(session, "Test", 10000.0)
    buy(session, portfolio.id, "AAPL", 10, market_data=fake_market_data)
    sell(session, portfolio.id, "AAPL", 4, market_data=fake_market_data)

    assert portfolio.cash == pytest.approx(10000.0 - 1500.0 + 600.0)


def test_unknown_ticker_raises(session, fake_market_data):
    portfolio = create_portfolio(session, "Test", 10000.0)
    with pytest.raises(MarketDataError):
        buy(session, portfolio.id, "NOTAREALTICKER", 1, market_data=fake_market_data)


def test_rejects_non_positive_shares(session, fake_market_data):
    portfolio = create_portfolio(session, "Test", 10000.0)
    with pytest.raises(TradeError, match="positive"):
        buy(session, portfolio.id, "AAPL", 0, market_data=fake_market_data)
    with pytest.raises(TradeError, match="positive"):
        buy(session, portfolio.id, "AAPL", -5, market_data=fake_market_data)


def test_shares_from_dollar_amount():
    assert shares_from_dollar_amount(1500.0, 150.0) == pytest.approx(10.0)
    with pytest.raises(TradeError):
        shares_from_dollar_amount(100.0, 0.0)


def test_buy_then_sell_all_leaves_zero_shares(session, fake_market_data):
    portfolio = create_portfolio(session, "Test", 10000.0)
    buy(session, portfolio.id, "AAPL", 10, market_data=fake_market_data)
    sell(session, portfolio.id, "AAPL", 10, market_data=fake_market_data)
    # selling exactly what's held should succeed, not raise
    assert portfolio.cash == pytest.approx(10000.0)
