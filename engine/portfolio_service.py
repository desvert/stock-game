"""High-level API the Streamlit UI talks to: create/list portfolios, place
trades, and pull together valuation + performance data for display. This is
the seam between the engine and the UI — the UI should not need to import
anything from valuation.py/trading.py/market_data.py directly."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Optional

import pandas as pd
from sqlmodel import Session, select

from .market_data import MarketData, market_data as default_market_data
from .models import Portfolio, Transaction, TradeAction
from .valuation import (
    PortfolioSnapshot,
    build_value_history,
    make_live_price_source,
    reconstruct_snapshot,
)

DEFAULT_BENCHMARK = "SPY"


def create_portfolio(session: Session, name: str, starting_cash: float) -> Portfolio:
    name = name.strip()
    if not name:
        raise ValueError("Portfolio name cannot be empty")
    if starting_cash <= 0:
        raise ValueError("Starting cash must be positive")
    existing = session.exec(select(Portfolio).where(Portfolio.name == name)).first()
    if existing is not None:
        raise ValueError(f"A portfolio named '{name}' already exists")
    portfolio = Portfolio(name=name, starting_cash=starting_cash, cash=starting_cash)
    session.add(portfolio)
    session.commit()
    session.refresh(portfolio)
    return portfolio


def list_portfolios(session: Session) -> list[Portfolio]:
    return list(session.exec(select(Portfolio).order_by(Portfolio.created_at)).all())


def get_transactions(session: Session, portfolio_id: int) -> list[Transaction]:
    return list(
        session.exec(
            select(Transaction)
            .where(Transaction.portfolio_id == portfolio_id)
            .order_by(Transaction.trade_date, Transaction.id)
        ).all()
    )


def get_snapshot(session: Session, portfolio: Portfolio, as_of: Optional[date] = None) -> PortfolioSnapshot:
    as_of = as_of or date.today()
    transactions = get_transactions(session, portfolio.id)
    return reconstruct_snapshot(portfolio.starting_cash, transactions, as_of)


@dataclass
class HoldingView:
    ticker: str
    shares: float
    avg_cost: float
    cost_basis: float
    current_price: float
    market_value: float
    unrealized_gain: float
    unrealized_gain_pct: float
    allocation_pct: float


@dataclass
class PerformanceSummary:
    as_of: date
    cash: float
    holdings_value: float
    total_value: float
    starting_cash: float
    total_return: float
    total_return_pct: float
    realized_gain: float
    unrealized_gain: float
    holdings: list[HoldingView]


def get_performance_summary(
    session: Session, portfolio: Portfolio, market_data: MarketData = default_market_data
) -> PerformanceSummary:
    snapshot = get_snapshot(session, portfolio)
    price_source = make_live_price_source(market_data)

    holdings: list[HoldingView] = []
    holdings_value = 0.0
    unrealized_gain = 0.0
    for ticker, pos in sorted(snapshot.positions.items()):
        if pos.shares <= 1e-9:
            continue
        price = price_source(ticker, snapshot.as_of) or 0.0
        market_value = pos.shares * price
        gain = market_value - pos.total_cost
        holdings_value += market_value
        unrealized_gain += gain
        holdings.append(
            HoldingView(
                ticker=ticker,
                shares=pos.shares,
                avg_cost=pos.avg_cost,
                cost_basis=pos.total_cost,
                current_price=price,
                market_value=market_value,
                unrealized_gain=gain,
                unrealized_gain_pct=(gain / pos.total_cost * 100) if pos.total_cost else 0.0,
                allocation_pct=0.0,  # filled in below once total_value is known
            )
        )

    total_value = snapshot.cash + holdings_value
    for h in holdings:
        h.allocation_pct = (h.market_value / total_value * 100) if total_value else 0.0

    total_return = total_value - portfolio.starting_cash
    return PerformanceSummary(
        as_of=snapshot.as_of,
        cash=snapshot.cash,
        holdings_value=holdings_value,
        total_value=total_value,
        starting_cash=portfolio.starting_cash,
        total_return=total_return,
        total_return_pct=(total_return / portfolio.starting_cash * 100) if portfolio.starting_cash else 0.0,
        realized_gain=snapshot.realized_gain,
        unrealized_gain=unrealized_gain,
        holdings=holdings,
    )


def get_value_history(
    session: Session,
    portfolio: Portfolio,
    market_data: MarketData = default_market_data,
    end: Optional[date] = None,
) -> pd.DataFrame:
    """Day-by-day total value since the portfolio's first trade. Empty
    DataFrame if no trades have been made yet."""
    transactions = get_transactions(session, portfolio.id)
    if not transactions:
        return pd.DataFrame(columns=["cash", "holdings_value", "total_value"])
    start = min(t.trade_date for t in transactions)
    end = end or date.today()
    return build_value_history(portfolio.starting_cash, transactions, start, end, market_data)


def get_benchmark_comparison(
    session: Session,
    portfolio: Portfolio,
    benchmark_ticker: str = DEFAULT_BENCHMARK,
    market_data: MarketData = default_market_data,
    end: Optional[date] = None,
) -> pd.DataFrame:
    """Portfolio value vs. a benchmark ticker, both normalized to the same
    starting value (portfolio's starting cash) so the two lines are visually
    comparable regardless of absolute price levels."""
    history = get_value_history(session, portfolio, market_data, end)
    if history.empty:
        return pd.DataFrame(columns=["portfolio", "benchmark"])

    start = history.index[0]
    end = history.index[-1]
    try:
        bench_series = market_data.get_close_series(benchmark_ticker, start, end)
    except Exception:
        bench_series = pd.Series(dtype=float)

    bench_by_day = bench_series.reindex(pd.date_range(start, end, freq="D")).ffill()
    bench_by_day.index = bench_by_day.index.date

    starting_value = portfolio.starting_cash
    bench_start_price = bench_by_day.iloc[0] if not bench_by_day.empty and pd.notna(bench_by_day.iloc[0]) else None

    result = pd.DataFrame(index=history.index)
    result["portfolio"] = history["total_value"]
    if bench_start_price:
        result["benchmark"] = bench_by_day / bench_start_price * starting_value
    else:
        result["benchmark"] = None
    return result
