"""Buy/sell execution: validates a trade against current cash/holdings
(reconstructed from the transaction log) and, if valid, records it."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Optional

from sqlmodel import Session, select

from .market_data import DEFAULT_QUOTE_TTL_SECONDS, MarketData, market_data as default_market_data
from .models import Portfolio, Transaction, TradeAction
from .valuation import PortfolioSnapshot, reconstruct_snapshot


class TradeError(Exception):
    """A trade could not be executed (bad ticker, insufficient funds/shares, etc)."""


@dataclass
class TradePreview:
    """What a trade would look like at the current quote, without recording it.
    `error` is set (instead of raising) when the trade would be rejected, so the
    UI can show the price and the reason together."""

    ticker: str
    action: TradeAction
    price: float
    as_of: datetime
    source: str  # "live" | "stale-cache"
    cash_before: float
    held_shares: float
    shares: Optional[float] = None  # None when no size was given (price-only check)
    estimated_total: Optional[float] = None  # cash spent (buy) or received (sell)
    cash_after: Optional[float] = None
    error: Optional[str] = None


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


def _validate_trade(
    snapshot: PortfolioSnapshot, ticker: str, action: TradeAction, shares: float, price: float
) -> None:
    """Raise TradeError if the trade can't be afforded / isn't covered by holdings."""
    if action == TradeAction.BUY:
        cost = shares * price
        if cost > snapshot.cash + 1e-9:
            raise TradeError(
                f"Insufficient cash: trying to spend ${cost:,.2f} but only ${snapshot.cash:,.2f} available"
            )
    else:
        held = snapshot.positions.get(ticker)
        held_shares = held.shares if held else 0.0
        if shares > held_shares + 1e-9:
            raise TradeError(f"Cannot sell {shares} shares of {ticker}: only {held_shares} held")


def _cash_after(cash: float, action: TradeAction, shares: float, price: float) -> float:
    return cash - shares * price if action == TradeAction.BUY else cash + shares * price


def preview_trade(
    session: Session,
    portfolio_id: int,
    ticker: str,
    action: TradeAction,
    shares: Optional[float] = None,
    dollar_amount: Optional[float] = None,
    trade_date: Optional[date] = None,
    market_data: MarketData = default_market_data,
    ttl_seconds: int = DEFAULT_QUOTE_TTL_SECONDS,
    force_refresh: bool = False,
) -> TradePreview:
    """Look up the current price and show what a trade would do, without
    recording anything. Give either `shares` or `dollar_amount` to size the
    trade, or neither for a price-only check. Raises MarketDataError if no
    quote is available; a trade that would be rejected is returned with
    `error` set instead of raising."""
    ticker = ticker.upper().strip()
    if shares is not None and shares <= 0:
        raise TradeError("Shares must be a positive number")
    if dollar_amount is not None and dollar_amount <= 0:
        raise TradeError("Dollar amount must be positive")

    trade_date = trade_date or date.today()
    portfolio = _get_portfolio(session, portfolio_id)
    quote = market_data.get_current_price(ticker, ttl_seconds=ttl_seconds, force_refresh=force_refresh)
    price = quote.price
    if price <= 0:
        raise TradeError(f"Invalid price for '{ticker}': {price}")

    if shares is None and dollar_amount is not None:
        shares = shares_from_dollar_amount(dollar_amount, price)

    snapshot = reconstruct_snapshot(
        portfolio.starting_cash, _get_transactions(session, portfolio_id), trade_date
    )
    held = snapshot.positions.get(ticker)
    preview = TradePreview(
        ticker=ticker,
        action=action,
        price=price,
        as_of=quote.as_of,
        source=quote.source,
        cash_before=snapshot.cash,
        held_shares=held.shares if held else 0.0,
    )
    if shares is None:
        return preview

    preview.shares = shares
    preview.estimated_total = shares * price
    preview.cash_after = _cash_after(snapshot.cash, action, shares, price)
    try:
        _validate_trade(snapshot, ticker, action, shares, price)
    except TradeError as e:
        preview.error = str(e)
    return preview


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

    _validate_trade(snapshot, ticker, action, shares, price)
    new_cash = _cash_after(snapshot.cash, action, shares, price)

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
