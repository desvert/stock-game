# Paper Trading Game

A local, single-user paper-trading game: start with simulated cash, buy and
sell real stocks at their actual market price, and watch your portfolio's
performance unfold using real price data as time actually passes.

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

## Run

```bash
streamlit run app.py
```

This opens the app in your browser (default `http://localhost:8501`). All
state (portfolios, cash, transactions) is saved locally to
`data/portfolios.db`, and downloaded price data is cached to
`data/price_cache.db`, so both survive between runs and avoid re-hitting
Yahoo Finance for data you've already fetched. Requires internet access to
`finance.yahoo.com`.

## How it works

1. Create a portfolio in the sidebar with a name and starting cash balance.
2. Buy/sell any ticker by shares or dollar amount, at its current market
   price (fetched live from Yahoo Finance via `yfinance`). Before placing a
   trade, use **Check price** to see the current quote and the estimated
   total, cash after, and whether the trade would be rejected, without
   recording anything.
3. From your first trade onward, the app reconstructs your portfolio's value
   for every day since, using real historical closes for whatever you held
   on each day — this is what powers the performance chart and the
   benchmark (SPY, by default) comparison.
4. Run more than one portfolio side by side (e.g. "All Tech" vs. "Index
   Fund Only") by creating multiple named portfolios in the sidebar.

## Project structure

```
engine/                  # Core simulation engine (no Streamlit dependency; unit-tested)
  models.py              # SQLModel tables: Portfolio, Transaction
  db.py                  # SQLite engine/session setup
  market_data.py         # yfinance wrapper + local cache (quotes + historical closes)
  valuation.py           # "Value this portfolio as of date X" — the core, reusable engine
  trading.py             # Buy/sell validation and execution
  portfolio_service.py   # High-level API the UI calls (create portfolio, performance, charts)
app.py                   # Streamlit UI
tests/                   # pytest suite for trading + valuation logic
data/                    # SQLite databases (gitignored)
```

## Design decisions

**SQLite over JSON/CSV.** Single-user and local, but there's real relational
structure (one portfolio has many transactions, holdings are computed by
aggregating them) and it needs to be queried by date range for the
performance chart. SQLite (via SQLModel) gives ACID writes, indexed queries,
and a real schema for basically no extra setup cost over flat files, and it
scales fine to years of daily transaction history.

**Holdings are derived, not stored.** There's no `Position` table. Current
shares held and average cost basis are always recomputed by replaying the
transaction log (`engine/valuation.py:reconstruct_snapshot`). This avoids a
whole class of bugs where a stored position table drifts out of sync with
the trades that produced it, and it's what makes "value as of an arbitrary
past date" possible at all — you replay the log up to that date instead of
mutating a running total.

**One valuation engine, two price sources.** `reconstruct_snapshot(cash,
transactions, as_of_date)` and `build_value_history(...)` don't know or care
whether `as_of_date` is today or five years ago — they just ask a
`price_source(ticker, date) -> price` callable for prices. Phase 1 (live
game) plugs in `make_live_price_source`, which uses a cached live quote for
today and historical closes for every earlier date. Phase 2 (backtest
replay, not yet built) would plug in `make_historical_price_source` and pass
a simulated "today" instead of the real one — same reconstruction logic,
different date and price source. This is also why trades already carry an
explicit `trade_date` field even though Phase 1 always uses today: Phase 2
can place them on any simulated date without a schema change.

**Missing price data (weekends, holidays, delistings).** Historical lookups
backfill to the most recent prior trading day within a 10-day window
(`MarketData.price_as_of`), which is the standard "last known price" way of
handling non-trading days. A ticker with no data at all (bad symbol,
delisted with no history) raises `UnknownTickerError`, which the UI surfaces
as a rejected trade rather than crashing.

**Current-price refresh.** Quotes are cached with a 60-second TTL by
default (adjustable in the sidebar), so navigating the app doesn't hammer
Yahoo Finance on every rerun, but prices still feel "live enough" for a
paper-trading game. A manual "Refresh prices now" button bypasses the cache
for anyone who wants an up-to-the-second price before placing a trade. If a
live fetch fails (offline), the app falls back to the last cached price and
flags it as stale rather than blocking the trade entirely.

## Testing

```bash
pytest
```

Tests cover the core engine only (`engine/trading.py`, `engine/valuation.py`)
against an in-memory SQLite database and a fake, network-free market data
source — no real API calls are made during tests.

## Roadmap: Phase 2 (backtest / replay mode)

Not yet built. The plan is a "rewind to a past date" mode where you place
trades against historical prices and step a simulated clock forward through
real history. Because the valuation engine is already generic over
`as_of_date`, this should mostly be new UI (a date picker, a "step forward"
control) plus a `simulated_today` concept threaded through
`portfolio_service`, rather than a rewrite of the trading/valuation logic.
