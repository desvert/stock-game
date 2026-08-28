from datetime import date

import pytest

from engine.models import TradeAction, Transaction
from engine.valuation import (
    build_value_history,
    make_historical_price_source,
    make_live_price_source,
    reconstruct_snapshot,
)


def txn(id, ticker, action, shares, price, trade_date):
    return Transaction(
        id=id,
        portfolio_id=1,
        trade_date=trade_date,
        action=action,
        ticker=ticker,
        shares=shares,
        price=price,
        cash_after=0.0,
    )


def test_reconstruct_snapshot_single_buy():
    txns = [txn(1, "AAPL", TradeAction.BUY, 10, 100.0, date(2024, 1, 2))]
    snap = reconstruct_snapshot(10000.0, txns, date(2024, 1, 2))

    assert snap.cash == pytest.approx(9000.0)
    assert snap.positions["AAPL"].shares == pytest.approx(10)
    assert snap.positions["AAPL"].avg_cost == pytest.approx(100.0)
    assert snap.realized_gain == pytest.approx(0.0)


def test_reconstruct_snapshot_ignores_future_transactions():
    txns = [
        txn(1, "AAPL", TradeAction.BUY, 10, 100.0, date(2024, 1, 2)),
        txn(2, "AAPL", TradeAction.BUY, 5, 110.0, date(2024, 2, 1)),
    ]
    snap = reconstruct_snapshot(10000.0, txns, date(2024, 1, 15))

    assert snap.positions["AAPL"].shares == pytest.approx(10)
    assert snap.cash == pytest.approx(9000.0)


def test_reconstruct_snapshot_weighted_average_cost_and_realized_gain():
    txns = [
        txn(1, "AAPL", TradeAction.BUY, 10, 100.0, date(2024, 1, 2)),
        txn(2, "AAPL", TradeAction.BUY, 10, 200.0, date(2024, 1, 3)),
        # avg cost is now 150; selling 5 at 180 realizes (180-150)*5 = 150
        txn(3, "AAPL", TradeAction.SELL, 5, 180.0, date(2024, 1, 4)),
    ]
    snap = reconstruct_snapshot(10000.0, txns, date(2024, 1, 4))

    assert snap.positions["AAPL"].shares == pytest.approx(15)
    assert snap.positions["AAPL"].avg_cost == pytest.approx(150.0)
    assert snap.realized_gain == pytest.approx(150.0)
    # cash: 10000 - 1000 - 2000 + 900 = 7900
    assert snap.cash == pytest.approx(7900.0)


def test_holdings_value_and_total_value(fake_market_data):
    txns = [txn(1, "AAPL", TradeAction.BUY, 10, 100.0, date(2024, 1, 2))]
    snap = reconstruct_snapshot(10000.0, txns, date(2024, 1, 2))
    price_source = make_historical_price_source(fake_market_data)

    assert snap.holdings_value(price_source) == pytest.approx(10 * 150.0)
    assert snap.total_value(price_source) == pytest.approx(9000.0 + 1500.0)
    assert snap.unrealized_gain(price_source) == pytest.approx(1500.0 - 1000.0)


def test_live_price_source_uses_current_quote_for_today(fake_market_data):
    source = make_live_price_source(fake_market_data, today=date(2024, 6, 1))
    assert source("AAPL", date(2024, 6, 1)) == pytest.approx(150.0)


def test_build_value_history_same_code_path_for_past_and_present(fake_market_data):
    fake_market_data.history["AAPL"] = {
        date(2024, 1, 2): 100.0,
        date(2024, 1, 3): 110.0,
        date(2024, 1, 4): 120.0,
    }
    txns = [txn(1, "AAPL", TradeAction.BUY, 10, 100.0, date(2024, 1, 2))]

    history = build_value_history(
        10000.0, txns, date(2024, 1, 2), date(2024, 1, 4), fake_market_data, include_live_today=False
    )

    assert list(history["total_value"].round(2)) == [9000.0 + 1000.0, 9000.0 + 1100.0, 9000.0 + 1200.0]
