"""Streamlit UI for the paper-trading game (Phase 1: live/forward mode)."""
from __future__ import annotations

from datetime import date

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from sqlmodel import Session, select

from engine.db import default_engine, init_db
from engine.market_data import MarketDataError, market_data
from engine.models import Portfolio, TradeAction
from engine.portfolio_service import (
    DEFAULT_BENCHMARK,
    create_portfolio,
    get_benchmark_comparison,
    get_performance_summary,
    get_transactions,
    get_value_history,
    list_portfolios,
)
from engine.trading import TradeError, execute_trade, preview_trade, shares_from_dollar_amount
from engine.watchlist import add_to_watchlist, get_watchlist_rows, remove_from_watchlist

st.set_page_config(page_title="Paper Trading Game", layout="wide")

init_db(default_engine())


def get_session() -> Session:
    return Session(default_engine())


# ---- sidebar: portfolio picker / creator -----------------------------------

st.sidebar.title("📈 Paper Trading Game")

with get_session() as session:
    portfolios = list_portfolios(session)

portfolio_names = [p.name for p in portfolios]
choice = st.sidebar.selectbox(
    "Portfolio", options=["-- New portfolio --"] + portfolio_names, index=1 if portfolio_names else 0
)

if choice == "-- New portfolio --":
    with st.sidebar.form("new_portfolio"):
        st.write("Start a new portfolio")
        new_name = st.text_input("Name", placeholder="e.g. All Tech")
        new_cash = st.number_input("Starting cash ($)", min_value=1.0, value=10000.0, step=500.0)
        submitted = st.form_submit_button("Create")
        if submitted:
            try:
                with get_session() as session:
                    create_portfolio(session, new_name, new_cash)
                st.sidebar.success(f"Created '{new_name}'. Select it above.")
                st.rerun()
            except ValueError as e:
                st.sidebar.error(str(e))
    st.info("Create a portfolio in the sidebar to get started.")
    st.stop()

# fetch the selected portfolio fresh each render
with get_session() as session:
    portfolio = session.exec(select(Portfolio).where(Portfolio.name == choice)).first()

if portfolio is None:
    st.error("Portfolio not found.")
    st.stop()

st.sidebar.caption(f"Started {portfolio.created_at.date()} with ${portfolio.starting_cash:,.2f}")

quote_ttl = st.sidebar.slider("Quote cache (seconds)", min_value=10, max_value=300, value=60, step=10)
force_refresh = st.sidebar.button("🔄 Refresh prices now")

benchmark_ticker = st.sidebar.text_input("Benchmark ticker", value=DEFAULT_BENCHMARK)

st.title(portfolio.name)

# ---- summary metrics --------------------------------------------------------

with get_session() as session:
    summary = get_performance_summary(session, portfolio, market_data)

col1, col2, col3, col4 = st.columns(4)
col1.metric("Total value", f"${summary.total_value:,.2f}", f"{summary.total_return_pct:+.2f}%")
col2.metric("Cash", f"${summary.cash:,.2f}")
col3.metric("Holdings value", f"${summary.holdings_value:,.2f}")
col4.metric(
    "Total return",
    f"${summary.total_return:+,.2f}",
    help="Total value minus starting cash",
)

col5, col6 = st.columns(2)
col5.metric("Realized gain/loss", f"${summary.realized_gain:+,.2f}")
col6.metric("Unrealized gain/loss", f"${summary.unrealized_gain:+,.2f}")

# ---- trade panel -------------------------------------------------------------

st.subheader("Trade")
with st.form("trade_form"):
    tcol1, tcol2, tcol3, tcol4 = st.columns([2, 1, 2, 1])
    ticker = tcol1.text_input("Ticker", placeholder="AAPL").upper().strip()
    action = tcol2.selectbox("Action", options=[TradeAction.BUY.value, TradeAction.SELL.value])
    amount_mode = tcol3.radio("Size by", options=["Shares", "Dollar amount"], horizontal=True)
    amount = tcol4.number_input("Amount", min_value=0.0, value=0.0, step=1.0)
    bcol1, bcol2 = st.columns(2)
    check_submitted = bcol1.form_submit_button("Check price")
    trade_submitted = bcol2.form_submit_button("Place trade", type="primary")

    if check_submitted:
        if not ticker:
            st.error("Enter a ticker to check.")
        else:
            try:
                # Amount 0 means "price only"; otherwise preview the sized trade.
                sized = amount > 0
                with get_session() as session:
                    preview = preview_trade(
                        session,
                        portfolio.id,
                        ticker,
                        TradeAction(action),
                        shares=amount if sized and amount_mode == "Shares" else None,
                        dollar_amount=amount if sized and amount_mode == "Dollar amount" else None,
                        market_data=market_data,
                        ttl_seconds=quote_ttl,
                        force_refresh=force_refresh,
                    )
            except (TradeError, MarketDataError) as e:
                st.error(str(e))
            else:
                st.markdown(f"**{preview.ticker}** last price: **${preview.price:,.2f}**")
                st.caption(
                    f"Quoted {preview.as_of:%Y-%m-%d %H:%M} UTC · "
                    f"{'cached (offline or fetch failed)' if preview.source == 'stale-cache' else 'live'}"
                )
                if preview.shares is not None:
                    mcol1, mcol2, mcol3 = st.columns(3)
                    mcol1.metric("Shares", f"{preview.shares:,.4f}")
                    mcol2.metric(
                        "Estimated total", f"${preview.estimated_total:,.2f}"
                    )
                    mcol3.metric("Cash after", f"${preview.cash_after:,.2f}")
                    if preview.action == TradeAction.SELL:
                        st.caption(f"You hold {preview.held_shares:,.4f} shares of {preview.ticker}.")
                    if preview.error:
                        st.error(f"This trade would be rejected: {preview.error}")
                    else:
                        st.info("This trade would go through at the price above.")
                else:
                    st.caption("Enter a size to see the estimated total and cash after.")

    if trade_submitted:
        if not ticker:
            st.error("Enter a ticker.")
        elif amount <= 0:
            st.error("Enter a positive amount.")
        else:
            try:
                quote = market_data.get_current_price(ticker, ttl_seconds=quote_ttl, force_refresh=force_refresh)
                if quote.source == "stale-cache":
                    st.warning(f"Using last known price for {ticker} (offline or fetch failed).")
                shares = amount if amount_mode == "Shares" else shares_from_dollar_amount(amount, quote.price)
                with get_session() as session:
                    txn = execute_trade(
                        session,
                        portfolio.id,
                        ticker,
                        TradeAction(action),
                        shares,
                        market_data=market_data,
                    )
                st.success(
                    f"{txn.action.value} {txn.shares:.4f} {txn.ticker} @ ${txn.price:,.2f} "
                    f"(cash now ${txn.cash_after:,.2f})"
                )
                st.rerun()
            except (TradeError, MarketDataError) as e:
                st.error(str(e))

# ---- watchlist ---------------------------------------------------------------

st.subheader("Watchlist")
with st.form("add_watch", clear_on_submit=True):
    wcol1, wcol2 = st.columns([3, 1])
    watch_input = wcol1.text_input("Add a ticker", placeholder="e.g. NVDA", label_visibility="collapsed")
    if wcol2.form_submit_button("Add to watchlist", use_container_width=True):
        try:
            with get_session() as session:
                add_to_watchlist(session, watch_input)
            st.rerun()
        except ValueError as e:
            st.error(str(e))

with get_session() as session:
    watch_rows = get_watchlist_rows(session, market_data, ttl_seconds=quote_ttl, force_refresh=force_refresh)

if watch_rows:
    st.dataframe(
        pd.DataFrame(
            [
                {
                    "Ticker": r.ticker,
                    "Price": r.price,
                    "Quoted (UTC)": r.as_of.strftime("%Y-%m-%d %H:%M") if r.as_of else None,
                    "Status": (
                        "cached" if r.source == "stale-cache" else "live" if r.price is not None else f"no quote: {r.error}"
                    ),
                }
                for r in watch_rows
            ]
        ).style.format({"Price": lambda v: f"${v:,.2f}" if pd.notna(v) else "—"}),
        use_container_width=True,
        hide_index=True,
    )
    rcol1, rcol2 = st.columns([3, 1])
    to_remove = rcol1.selectbox(
        "Remove from watchlist", options=[r.ticker for r in watch_rows], label_visibility="collapsed"
    )
    if rcol2.button("Remove", use_container_width=True):
        with get_session() as session:
            remove_from_watchlist(session, to_remove)
        st.rerun()
else:
    st.caption("Nothing on your watchlist yet. Add tickers you're considering.")

# ---- holdings table ----------------------------------------------------------

st.subheader("Holdings")
if summary.holdings:
    df = pd.DataFrame(
        [
            {
                "Ticker": h.ticker,
                "Shares": round(h.shares, 4),
                "Avg cost": h.avg_cost,
                "Current price": h.current_price,
                "Market value": h.market_value,
                "Gain/loss $": h.unrealized_gain,
                "Gain/loss %": h.unrealized_gain_pct,
                "Allocation %": h.allocation_pct,
            }
            for h in summary.holdings
        ]
    )
    st.dataframe(
        df.style.format(
            {
                "Avg cost": "${:,.2f}",
                "Current price": "${:,.2f}",
                "Market value": "${:,.2f}",
                "Gain/loss $": "${:+,.2f}",
                "Gain/loss %": "{:+.2f}%",
                "Allocation %": "{:.1f}%",
            }
        ),
        use_container_width=True,
        hide_index=True,
    )

    fig_alloc = go.Figure(data=[go.Pie(labels=df["Ticker"], values=df["Market value"], hole=0.4)])
    fig_alloc.update_layout(title="Allocation", height=350)
    st.plotly_chart(fig_alloc, use_container_width=True)
else:
    st.caption("No open positions yet.")

# ---- performance chart --------------------------------------------------------

st.subheader("Performance over time")
with get_session() as session:
    comparison = get_benchmark_comparison(session, portfolio, benchmark_ticker, market_data)

if not comparison.empty:
    fig = go.Figure()
    fig.add_trace(go.Scatter(x=comparison.index, y=comparison["portfolio"], name=portfolio.name, mode="lines"))
    if comparison["benchmark"].notna().any():
        fig.add_trace(
            go.Scatter(x=comparison.index, y=comparison["benchmark"], name=benchmark_ticker, mode="lines")
        )
    fig.update_layout(
        height=450,
        yaxis_title="Value ($)",
        xaxis_title="Date",
        legend=dict(orientation="h", yanchor="bottom", y=1.02),
    )
    st.plotly_chart(fig, use_container_width=True)
else:
    st.caption("Make your first trade to start tracking performance.")

# ---- transaction log ----------------------------------------------------------

st.subheader("Transaction log")
with get_session() as session:
    transactions = get_transactions(session, portfolio.id)

if transactions:
    log_df = pd.DataFrame(
        [
            {
                "Date": t.trade_date,
                "Action": t.action.value,
                "Ticker": t.ticker,
                "Shares": t.shares,
                "Price": t.price,
                "Cash after": t.cash_after,
            }
            for t in reversed(transactions)
        ]
    )
    st.dataframe(
        log_df.style.format({"Price": "${:,.2f}", "Cash after": "${:,.2f}", "Shares": "{:.4f}"}),
        use_container_width=True,
        hide_index=True,
    )
else:
    st.caption("No trades yet.")
