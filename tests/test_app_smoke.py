"""Runs the real app.py end to end with made-up market data and checks nothing crashes.

These tests click through every page the way a visitor would: different kinds of
stocks (normal, money-losing, a fund, non-US, delisted, unknown), the Compare page
and the Methodology page. Yahoo Finance is replaced with fake data, so they run
offline and give the same result every time.
"""

import re
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

import src.data as data

APP = str(Path(__file__).resolve().parents[1] / "app.py")
TODAY = pd.Timestamp.now().normalize()

COMPANIES = {
    "AAPL": {"longName": "Apple Inc.", "shortName": "Apple", "sector": "Technology",
             "industry": "Consumer Electronics", "currency": "USD", "marketCap": 3.4e12,
             "revenueGrowth": 0.06, "earningsGrowth": 0.1, "profitMargins": 0.25,
             "returnOnEquity": 1.5, "trailingPE": 33.0, "forwardPE": 29.0,
             "priceToSalesTrailing12Months": 8.7},
    # Losing money: Yahoo leaves trailingPE blank and EPS is negative.
    "LOSS": {"longName": "Losing Money Corp", "sector": "Consumer Cyclical", "currency": "USD",
             "marketCap": 2e9, "revenueGrowth": -0.2, "earningsGrowth": -0.9, "profitMargins": -0.3,
             "returnOnEquity": -0.4, "trailingPE": None, "trailingEps": -2.1, "forwardPE": -15.0},
    # A fund: no sector, no company fundamentals at all.
    "SPYX": {"longName": "Some Index Fund", "currency": "USD"},
    # Non-US stock priced in Canadian dollars.
    "ATZ.TO": {"longName": "Aritzia Inc.", "sector": "Consumer Cyclical", "industry": "Apparel Retail",
               "currency": "CAD", "marketCap": 6e9, "revenueGrowth": 0.1, "profitMargins": 0.05,
               "trailingPE": 45.0},
    "NVDA": {"longName": "NVIDIA Corporation", "sector": "Technology", "industry": "Semiconductors",
             "currency": "USD", "marketCap": 4e12, "revenueGrowth": 0.6, "profitMargins": 0.5, "trailingPE": 50.0},
    # Yahoo sometimes returns keys with empty values.
    "BLANK": {"longName": None, "shortName": None, "currency": None, "sector": None},
}


def fake_history(ticker, period="5y"):
    days = {"1y": 252, "3y": 756, "5y": 1260, "10y": 2520}[period]
    if ticker == "NOPE":
        raise ValueError(f"No price data found for '{ticker}'. Try searching by company name.")
    end = TODAY - pd.Timedelta(days=200) if ticker == "GONE" else TODAY  # GONE stopped trading
    rng = np.random.default_rng(sum(map(ord, ticker)))
    prices = pd.Series(100 * np.cumprod(1 + rng.normal(0.0004, 0.015, days)),
                       index=pd.bdate_range(end=end, periods=days), name=ticker)
    data.validate_prices(prices, ticker)
    return prices


@pytest.fixture(autouse=True)
def fake_yahoo(monkeypatch):
    monkeypatch.setattr(data, "get_price_history", fake_history)
    monkeypatch.setattr(data, "get_company_info", lambda t: dict(COMPANIES.get(t, {})))
    monkeypatch.setattr(data, "search_tickers", lambda q, limit=8: [])
    st.cache_data.clear()
    yield
    st.cache_data.clear()


def run_app(**query) -> AppTest:
    at = AppTest.from_file(APP, default_timeout=60)
    for key, value in query.items():
        at.query_params[key] = value
    return at.run()


def unescape(text):
    """Undo the app's Markdown escaping, so tests can check the words a visitor sees."""
    return re.sub(r"\\(.)", r"\1", text)


def errors(at):
    return [unescape(e.value) for e in at.error]


@pytest.mark.parametrize("ticker", ["AAPL", "LOSS", "SPYX", "ATZ.TO", "BLANK"])
@pytest.mark.parametrize("period", ["1Y", "5Y", "10Y"])
def test_report_card_loads(ticker, period):
    at = run_app(q=ticker, period=period)
    assert not at.exception, at.exception
    assert not errors(at)
    assert at.query_params["q"] == [ticker] or at.query_params["q"] == ticker


def test_delisted_stock_shows_a_clear_message():
    at = run_app(q="GONE")
    assert not at.exception
    assert any("hasn't traded since" in e for e in errors(at))


def test_unknown_ticker_shows_a_clear_message():
    at = run_app(q="NOPE")
    assert not at.exception
    assert any("No price data found" in e for e in errors(at))


def test_typing_a_new_search_reloads_the_card():
    at = run_app(q="AAPL")
    at.text_input(key="query").set_value("LOSS").run()
    assert not at.exception
    assert not errors(at)


def test_compare_page_ranks_stocks_and_skips_bad_ones():
    at = run_app(page="Compare")
    at.text_input(key="compare_input").set_value("AAPL, LOSS, SPYX, ATZ.TO, GONE, NOPE").run()
    assert not at.exception
    skipped = " ".join(w.value for w in at.warning)
    assert "GONE" in skipped and "NOPE" in skipped
    table = at.dataframe[0].value
    assert set(table["Ticker"]) == {"AAPL", "LOSS", "SPYX", "ATZ.TO"}
    graded = list(table["Score"].dropna())
    assert graded == sorted(graded, reverse=True)  # best first
    assert table["Score"].isna().sum() == 1 and pd.isna(table["Score"].iloc[-1])  # the fund: no score, last
    assert "SPY" not in list(table["Ticker"])  # the market benchmark isn't ranked


def test_compare_page_with_one_stock():
    at = run_app(page="Compare")
    at.text_input(key="compare_input").set_value("AAPL").run()
    assert not at.exception


def test_methodology_page():
    at = run_app(page="Methodology")
    assert not at.exception
    assert any("How the grading works" in h.value for h in at.header)


def test_markdown_in_the_url_is_shown_as_plain_text():
    at = run_app(q="[Log in again](https://evil.example)")
    assert not at.exception
    warning = at.warning[0].value
    assert "\\[Log in again\\]\\(https\\:\\/\\/evil\\.example\\)" in warning  # escaped, so no live link
    assert '"[Log in again](https://evil.example)"' in unescape(warning)  # and the visitor sees exactly what they typed


def test_bare_web_address_is_escaped():
    at = run_app(q="log in at www.evil.example")
    assert "www\\.evil\\.example" in at.warning[0].value


def test_theme_in_the_url_wins():
    at = run_app(q="AAPL", theme="light")
    assert not at.exception
    assert at.toggle[0].value is False  # the Dark mode switch is off in light mode


def test_compare_page_ranks_a_fund_below_real_companies():
    at = run_app(page="Compare")
    at.text_input(key="compare_input").set_value("SPYX, AAPL").run()
    assert list(at.dataframe[0].value["Ticker"]) == ["AAPL", "SPYX"]


def test_terms_and_privacy_page_loads():
    at = run_app(page="Terms & privacy")
    assert not at.exception
    text = " ".join(m.value for m in at.markdown)
    assert "Nothing here is financial advice" in text
    assert "What the app collects" in text


def test_opens_on_a_watchlist_stock_with_its_note():
    at = run_app()
    assert not at.exception
    assert at.text_input(key="query").value == "NVDA"
    assert any("On my watchlist" in c.value for c in at.caption)


def test_methodology_explains_why_i_built_it():
    at = run_app(page="Methodology")
    assert not at.exception
    text = " ".join(m.value for m in at.markdown)
    assert "TFSA" in text and "Why these cutoffs" in text


@pytest.mark.parametrize("window", ["1M", "6M", "1Y", "All"])
def test_price_chart_range_buttons(window):
    at = run_app(q="AAPL")
    at.session_state["chart_range"] = window
    at.session_state["last_chart_range"] = window  # what clicking the button records
    at.run()
    assert not at.exception
    assert len(at.get("plotly_chart")) >= 2  # the price chart plus the performance charts


def test_top_tabs_switch_pages():
    at = run_app()
    at.session_state["page"] = "Methodology"
    at.run()
    assert not at.exception
    assert any("Why I built this" in h.value for h in at.header)


def test_chart_range_survives_visiting_another_page():
    at = run_app(q="AAPL")
    at.session_state["chart_range"] = "6M"
    at.session_state["last_chart_range"] = "6M"
    at.run()
    at.session_state["page"] = "Compare"
    at.run()
    at.session_state["page"] = "Report card"
    at.run()
    assert not at.exception
    assert at.session_state["chart_range"] == "6M"


def test_clicking_the_open_tab_or_period_again_keeps_it():
    at = run_app(page="Compare")
    assert at.session_state["last_page"] == "Compare"  # remembered from the link, not only from a click
    at.session_state["page"] = None  # what Streamlit stores when the open tab is clicked again
    at.session_state["period_label"] = None
    at.run()
    assert not at.exception
    assert any("Compare stocks" in h.value for h in at.header)
    assert at.query_params["period"] in ("5Y", ["5Y"])
