"""Buy/sell execution: validates a trade against current cash/holdings
(reconstructed from the transaction log) and, if valid, records it."""
from __future__ import annotations

from datetime import date
from typing import Optional

from sqlmodel import Session, select

from .market_data import MarketData, market_data as default_market_data
from .models import Portfolio, Transaction, TradeAction
from .valuation import reconstruct_snapshot


class TradeError(Exception):
    """A trade could not be executed (bad ticker, insufficient funds/shares, etc)."""


def _get_portfolio(session: Session, portfolio_id: int) -> Portfolio:
    portfolio = session.get(Portfolio, portfolio_id)
    if portfolio is None:
        raise TradeError(f"No such portfolio (id={portfolio_id})")
    return portfolio


def _get_transactions(session: Session, portfolio_id: int) -> list[Transaction]:
    return list(
        session.exec(
            select(Transaction).where(Transaction.portfolio_id == portfolio_id)
        ).all()
    )


def shares_from_dollar_amount(dollar_amount: float, price: float) -> float:
    if price <= 0:
        raise TradeError("Price must be positive to convert a dollar amount to shares")
    return dollar_amount / price


def execute_trade(
    session: Session,
    portfolio_id: int,
    ticker: str,
    action: TradeAction,
    shares: float,
    trade_date: Optional[date] = None,
    price: Optional[float] = None,
    market_data: MarketData = default_market_data,
) -> Transaction:
    """Execute a buy or sell at `price` (fetched as the current market price
    if not given) for `shares` shares. Raises TradeError if the trade is
    invalid (unknown ticker, non-positive shares, insufficient cash, or
    selling more shares than are held)."""
    ticker = ticker.upper().strip()
    if shares <= 0:
        raise TradeError("Shares must be a positive number")

    trade_date = trade_date or date.today()
    portfolio = _get_portfolio(session, portfolio_id)

    if price is None:
        quote = market_data.get_current_price(ticker)
        price = quote.price
    if price <= 0:
        raise TradeError(f"Invalid price for '{ticker}': {price}")

    transactions = _get_transactions(session, portfolio_id)
    snapshot = reconstruct_snapshot(portfolio.starting_cash, transactions, trade_date)

    if action == TradeAction.BUY:
        cost = shares * price
        if cost > snapshot.cash + 1e-9:
            raise TradeError(
                f"Insufficient cash: trying to spend ${cost:,.2f} but only ${snapshot.cash:,.2f} available"
            )
        new_cash = snapshot.cash - cost
    else:
        held = snapshot.positions.get(ticker)
        held_shares = held.shares if held else 0.0
        if shares > held_shares + 1e-9:
            raise TradeError(
                f"Cannot sell {shares} shares of {ticker}: only {held_shares} held"
            )
        new_cash = snapshot.cash + shares * price

    txn = Transaction(
        portfolio_id=portfolio_id,
        trade_date=trade_date,
        action=action,
        ticker=ticker,
        shares=shares,
        price=price,
        cash_after=new_cash,
    )
    session.add(txn)
    portfolio.cash = new_cash
    session.add(portfolio)
    session.commit()
    session.refresh(txn)
    return txn


def buy(
    session: Session,
    portfolio_id: int,
    ticker: str,
    shares: float,
    trade_date: Optional[date] = None,
    price: Optional[float] = None,
    market_data: MarketData = default_market_data,
) -> Transaction:
    return execute_trade(session, portfolio_id, ticker, TradeAction.BUY, shares, trade_date, price, market_data)


def sell(
    session: Session,
    portfolio_id: int,
    ticker: str,
    shares: float,
    trade_date: Optional[date] = None,
    price: Optional[float] = None,
    market_data: MarketData = default_market_data,
) -> Transaction:
    return execute_trade(session, portfolio_id, ticker, TradeAction.SELL, shares, trade_date, price, market_data)
