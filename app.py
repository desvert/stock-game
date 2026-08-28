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
from engine.trading import TradeError, execute_trade, shares_from_dollar_amount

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
    trade_submitted = st.form_submit_button("Place trade")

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
