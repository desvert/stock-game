import pytest

from engine.watchlist import add_to_watchlist, get_watchlist_rows, list_watchlist, remove_from_watchlist


def test_add_normalizes_and_lists_sorted(session):
    add_to_watchlist(session, " msft ")
    add_to_watchlist(session, "aapl")
    assert [i.ticker for i in list_watchlist(session)] == ["AAPL", "MSFT"]


def test_add_rejects_duplicates_and_blank(session):
    add_to_watchlist(session, "AAPL")
    with pytest.raises(ValueError, match="already"):
        add_to_watchlist(session, "aapl")
    with pytest.raises(ValueError, match="Enter a ticker"):
        add_to_watchlist(session, "   ")


def test_remove(session):
    add_to_watchlist(session, "AAPL")
    assert remove_from_watchlist(session, "aapl") is True
    assert remove_from_watchlist(session, "AAPL") is False
    assert list_watchlist(session) == []


def test_rows_include_quotes_and_isolate_failures(session, fake_market_data):
    add_to_watchlist(session, "AAPL")
    add_to_watchlist(session, "NOPE")
    rows = {r.ticker: r for r in get_watchlist_rows(session, fake_market_data)}

    assert rows["AAPL"].price == 150.0 and rows["AAPL"].error is None
    assert rows["NOPE"].price is None and rows["NOPE"].error
