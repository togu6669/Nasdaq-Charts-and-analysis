"""S&P 500 approximation of the market breadth formula in trend USA long.afl."""

from functools import lru_cache
import re

import pandas as pd
import yfinance as yf


SP500_COMPONENTS_URL = "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"
MA_PERIOD = 130
BATCH_SIZE = 100


@lru_cache(maxsize=1)
def _sp500_symbols():
    """Read the current S&P 500 symbols from the constituents table."""
    tables = pd.read_html(SP500_COMPONENTS_URL)
    for table in tables:
        symbol_column = next(
            (column for column in table.columns if str(column).strip().lower() == "symbol"),
            None,
        )
        if symbol_column is None:
            continue

        symbols = []
        for value in table[symbol_column].dropna().astype(str):
            symbol = value.strip().upper().replace(".", "-")
            if re.fullmatch(r"[A-Z0-9-]+", symbol) and symbol not in symbols:
                symbols.append(symbol)
        if len(symbols) >= 400:
            return tuple(symbols)

    raise ValueError("Could not find the S&P 500 symbol column on the constituents page.")


def _close_series(downloaded, ticker):
    """Extract one ticker's Close series across yfinance column layouts."""
    if downloaded is None or downloaded.empty:
        return None
    if not isinstance(downloaded.columns, pd.MultiIndex):
        return downloaded["Close"] if "Close" in downloaded.columns else None

    for level in (0, 1):
        if ticker not in downloaded.columns.get_level_values(level):
            continue
        try:
            selected = downloaded.xs(ticker, axis=1, level=level)
        except KeyError:
            continue
        if isinstance(selected, pd.DataFrame) and "Close" in selected.columns:
            return selected["Close"]
    return None


@lru_cache(maxsize=4)
def sp500_breadth(cache_bucket):
    """Return current S&P 500 breadth using Close > SMA(130).

    `cache_bucket` is an hourly integer supplied by the caller. It keeps the
    several Yahoo Finance downloads out of the chart callback on every redraw.
    """
    symbols = _sp500_symbols()
    latest_closes = {}

    for offset in range(0, len(symbols), BATCH_SIZE):
        batch = symbols[offset:offset + BATCH_SIZE]
        try:
            downloaded = yf.download(
                tickers=" ".join(batch),
                period="1y",
                interval="1d",
                auto_adjust=True,
                group_by="ticker",
                progress=False,
                threads=True,
                timeout=20,
            )
        except Exception:
            continue

        for ticker in batch:
            close = _close_series(downloaded, ticker)
            if close is None:
                continue
            close = pd.to_numeric(close, errors="coerce").dropna()
            if len(close) < MA_PERIOD:
                continue
            average = close.rolling(MA_PERIOD, min_periods=MA_PERIOD).mean().iloc[-1]
            last_close = close.iloc[-1]
            if pd.notna(average) and pd.notna(last_close):
                latest_closes[ticker] = (float(last_close), float(average), close.index[-1])

    if not latest_closes:
        raise RuntimeError("Yahoo Finance returned no usable S&P 500 daily prices.")

    strong = sum(close > average for close, average, _date in latest_closes.values())
    eligible = len(latest_closes)
    latest_date = max(item[2] for item in latest_closes.values())
    return {
        "strong": strong,
        "eligible": eligible,
        "constituents": len(symbols),
        "percent": 100.0 * strong / eligible,
        "coverage_percent": 100.0 * eligible / len(symbols),
        "data_date": pd.Timestamp(latest_date).strftime("%Y-%m-%d"),
    }
