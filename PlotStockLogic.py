from dash import Input, Output, State, html
from AflABC import latest_abc_pattern
from AflTrendUS import sp500_breadth
from time import time
import yfinance as yf
from plotly.subplots import make_subplots
import plotly.graph_objects as go
import numpy as np
import pandas as pd

# Signal colours: red flags an entry, green means stand aside.
RED = "#d32f2f"
GREEN = "#2e7d32"
GRAY = "#757575"

# Historical buy signals plotted on the price chart.
SIGNAL_MARKER = "#ff8c00"

def metric_card(label, value, color="#000000"):
    """
    White card with a dark label and a coloured value.

    `color` tints the value text only, so a signal still reads as red or
    green while every card keeps the same white background.
    """
    return html.Div([
        html.Div(label, style={"fontSize": "11px", "color": "#333333", "fontFamily": "Arial, Helvetica, sans-serif"}),
        html.Div(value, style={"fontSize": "14px", "fontWeight": "bold", "color": color, "fontFamily": "Arial, Helvetica, sans-serif"})
    ], style={
        "backgroundColor": "white",
        "border": "1px solid #cccccc",
        "padding": "4px 8px",
        "borderRadius": "6px",
        "minWidth": "100px",
        "textAlign": "center",
        "fontFamily": "Arial, Helvetica, sans-serif"
    })

def rsi(close, window=14):
    """RSI using Wilder-style smoothing. Returns 0-100."""
    delta = close.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)

    avg_gain = gain.ewm(alpha=1 / window, min_periods=window, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1 / window, min_periods=window, adjust=False).mean()

    return 100 - (100 / (1 + avg_gain / avg_loss))


def buy_signal_series(close):
    """
    Flag every bar in `close` that met the buy thresholds.

    Same rule as entry_signal, vectorised over the whole history so the
    signals can be drawn on the chart. Always uses a 14-day Wilder span
    and a 14-day RSI, which is what the thresholds were calibrated on.

    Returns a boolean Series aligned with `close`.
    """
    wilder = close.ewm(span=14, adjust=False, min_periods=14).mean()
    disparity = close / wilder * 100

    return (disparity < 92) & (rsi(close) < 35)


def pullback_signal_series(data):
    """Trend pullback: rising SMA50, recent EMA20 touch, then bullish reclaim."""
    close = data["Close"]
    ema20 = close.ewm(span=20, adjust=False, min_periods=20).mean()
    sma50 = close.rolling(50, min_periods=50).mean()
    recent_touch = (data["Low"] <= ema20).shift(1).rolling(5, min_periods=1).max().fillna(0).astype(bool)
    trend_up = (close > sma50) & (sma50 > sma50.shift(10))
    reclaim = (
        (close > ema20)
        & (close.shift(1) <= ema20.shift(1))
        & (close > data["High"].shift(1))
    )
    return trend_up & recent_touch & reclaim


def breakout_signal_series(data):
    """Breakout: close above prior 20-session high on at least 1.5x volume."""
    resistance = data["High"].shift(1).rolling(20, min_periods=20).max()
    average_volume = data["Volume"].shift(1).rolling(20, min_periods=20).mean()
    return (data["Close"] > resistance) & (data["Volume"] >= 1.5 * average_volume)


def candlestick_pattern_series(data):
    """Return boolean series for common bullish and bearish candle patterns."""
    open_ = data["Open"]
    high = data["High"]
    low = data["Low"]
    close = data["Close"]

    body_top = pd.concat([open_, close], axis=1).max(axis=1)
    body_bottom = pd.concat([open_, close], axis=1).min(axis=1)
    body = body_top - body_bottom
    candle_range = (high - low).replace(0, np.nan)
    upper_wick = high - body_top
    lower_wick = body_bottom - low

    # Pin bars: long wick at least twice the body, a small opposite wick,
    # and the close in the outer 35% of the candle range.
    safe_body = body.replace(0, np.finfo(float).eps)
    bullish_pin = (
        (lower_wick >= 2 * safe_body)
        & (upper_wick <= safe_body)
        & ((close - low) / candle_range >= 0.65)
    )
    bearish_pin = (
        (upper_wick >= 2 * safe_body)
        & (lower_wick <= safe_body)
        & ((high - close) / candle_range >= 0.65)
    )

    previous_open = open_.shift(1)
    previous_close = close.shift(1)
    previous_top = pd.concat([previous_open, previous_close], axis=1).max(axis=1)
    previous_bottom = pd.concat([previous_open, previous_close], axis=1).min(axis=1)

    inside_bar = (high < high.shift(1)) & (low > low.shift(1))
    bullish_engulfing = (
        (previous_close < previous_open)
        & (close > open_)
        & (open_ <= previous_bottom)
        & (close >= previous_top)
    )
    bearish_engulfing = (
        (previous_close > previous_open)
        & (close < open_)
        & (open_ >= previous_top)
        & (close <= previous_bottom)
    )
    piercing_line = (
        (previous_close < previous_open)
        & (close > open_)
        & (open_ < previous_close)
        & (close > (previous_open + previous_close) / 2)
        & (close < previous_open)
    )

    return {
        "Bullish pin bar": bullish_pin.fillna(False),
        "Bearish pin bar": bearish_pin.fillna(False),
        "Inside bar": inside_bar.fillna(False),
        "Bullish engulfing": bullish_engulfing.fillna(False),
        "Bearish engulfing": bearish_engulfing.fillna(False),
        "Piercing line": piercing_line.fillna(False),
    }


def entry_signal(disparity, rsi_value):
    """
    Classify a mean-reversion long entry from disparity and RSI.

    Thresholds are empirical, measured over 30 large-cap tech names,
    2018-2026 (59,910 daily bars) against a +0.74% 5-day baseline:

        disparity < 88 and RSI < 30   n= 350   +4.49% / 5d   65% win
        disparity < 92 and RSI < 35   n=1444   +2.47% / 5d   61% win

    Both conditions must hold; either one alone is much weaker.
    Returns (label, colour).
    """
    if disparity is None or rsi_value is None:
        return "NO DATA", GRAY

    if np.isnan(disparity) or np.isnan(rsi_value):
        return "NO DATA", GRAY

    if disparity < 88 and rsi_value < 30:
        return "STRONG BUY SIGNAL", RED

    if disparity < 92 and rsi_value < 35:
        return "BUY SIGNAL", RED

    return "NO SIGNAL", GREEN


def calc_growth(series):
    if series is not None and len(series) >= 2:
        latest = series.iloc[0]
        prev = series.iloc[1]
        if prev != 0:
            return f"{(latest - prev) / abs(prev) * 100:.2f}%"
    return "N/A"


def next_earnings_date(calendar):
    """Return the next earnings date from the calendar shapes yfinance uses."""
    if calendar is None:
        return None

    values = []
    if isinstance(calendar, pd.DataFrame):
        for label in calendar.index:
            if str(label).strip().lower() == "earnings date":
                values.extend(np.asarray(calendar.loc[label]).reshape(-1).tolist())
        for label in calendar.columns:
            if str(label).strip().lower() == "earnings date":
                values.extend(calendar[label].tolist())
    elif isinstance(calendar, pd.Series):
        for label, value in calendar.items():
            if str(label).strip().lower() == "earnings date":
                values.append(value)
    elif isinstance(calendar, dict):
        for label, value in calendar.items():
            if str(label).strip().lower() == "earnings date":
                values.append(value)
    else:
        values.append(calendar)

    def flatten(items):
        for item in items:
            if isinstance(item, (list, tuple, np.ndarray, pd.Series, pd.Index)):
                yield from flatten(item)
            else:
                yield item

    today = pd.Timestamp.now().date()
    upcoming = []
    for value in flatten(values):
        try:
            parsed = pd.Timestamp(value)
        except (TypeError, ValueError, OverflowError):
            continue
        if pd.isna(parsed):
            continue
        earnings_day = parsed.date()
        if earnings_day >= today:
            upcoming.append(earnings_day)

    return min(upcoming) if upcoming else None

def register_callbacks(app):

    @app.callback(
        Output("ticker-input", "options"),
        Input("ticker-history", "data"),
        Input("ticker-input", "search_value"),
    )
    def update_ticker_options(history, search_value):
        saved = []
        for ticker in history or []:
            normalized = str(ticker).strip().upper()
            if normalized and normalized not in saved:
                saved.append(normalized)

        query = (search_value or "").strip().upper()
        ordered = ([query] if query and query not in saved else []) + saved
        return [{"label": ticker, "value": ticker} for ticker in ordered]

    @app.callback(
        Output("ticker-history", "data"),
        Input("ticker-input", "value"),
        State("ticker-history", "data"),
        prevent_initial_call=True,
    )
    def remember_ticker(ticker, history):
        normalized = (ticker or "").strip().upper()
        if not normalized:
            return history or ["INTC"]
        saved = [str(item).strip().upper() for item in (history or []) if str(item).strip()]
        return [normalized] + [item for item in saved if item != normalized]

    @app.callback(
        Output("stock-chart", "figure"),
        Output("indicator-history", "data"),
        Output("fundamental-info", "children"),
        Output("profit-info", "children"),
        Output("signal-info", "children"),
        Output("earnings-date", "children"),
        Input("ticker-input", "value"),
        Input("period-dropdown", "value"),
        Input("chart-type", "value"),
        Input("wilder-days", "value"),
        Input("chart-height", "value"),
    )
    def update_chart(ticker, period, chart_type, wilder_days, chart_height):
        if not ticker:
            return go.Figure(), {}, [], [], [], "N/A"

        stock = yf.Ticker(ticker)
        df = stock.history(period=period)
        if df.empty:
            return go.Figure(), {}, [], [], [], "N/A"

        # Keep enough warm-up history for the 100-session BestTrend and the
        # pivot history used by the AFL ABC pattern.
        indicator_df = df if len(df) >= 200 else stock.history(period="2y")
        if indicator_df.empty:
            indicator_df = df
        previous_close = indicator_df["Close"].shift(1)
        true_range = pd.concat([
            indicator_df["High"] - indicator_df["Low"],
            (indicator_df["High"] - previous_close).abs(),
            (indicator_df["Low"] - previous_close).abs(),
        ], axis=1).max(axis=1)
        atr14 = true_range.ewm(alpha=1 / 14, min_periods=14, adjust=False).mean()
        atrp14 = atr14 / indicator_df["Close"] * 100
        log_returns = np.log(indicator_df["Close"] / indicator_df["Close"].shift(1))
        hv20 = log_returns.rolling(20).std(ddof=1) * np.sqrt(252) * 100
        rsi14 = rsi(indicator_df["Close"])
        buy_signals = buy_signal_series(indicator_df["Close"]).reindex(df.index).fillna(False).astype(bool)
        pullback_signals = pullback_signal_series(indicator_df).reindex(df.index).fillna(False).astype(bool)
        breakout_signals = breakout_signal_series(indicator_df).reindex(df.index).fillna(False).astype(bool)
        candle_patterns = candlestick_pattern_series(df)
        abc_pattern = latest_abc_pattern(indicator_df)
        visible_abc = None
        if abc_pattern:
            visible_start = df.index.min()
            visible_end = df.index.max()
            pattern_dates = [point[0] for point in abc_pattern["points"]]
            if all(visible_start <= point_date <= visible_end for point_date in pattern_dates):
                visible_abc = abc_pattern

        # Align the indicator values to the visible chart dates and keep
        # their warm-up data from indicator_df when the selected period is short.
        hover_customdata = np.column_stack([
            df["Close"].shift(1).to_numpy(),
            hv20.reindex(df.index).to_numpy(),
            atrp14.reindex(df.index).to_numpy(),
            rsi14.reindex(df.index).to_numpy(),
        ])
        previous_close_visible = df["Close"].shift(1)
        hv20_visible = hv20.reindex(df.index)
        atrp14_visible = atrp14.reindex(df.index)
        rsi14_visible = rsi14.reindex(df.index)

        def json_number(value):
            return float(value) if pd.notna(value) and np.isfinite(value) else None

        hover_rows = {}
        for index, row in df.iterrows():
            date_key = pd.Timestamp(index).strftime("%Y-%m-%d")
            hover_rows[date_key] = {
                "open": json_number(row["Open"]),
                "high": json_number(row["High"]),
                "low": json_number(row["Low"]),
                "close": json_number(row["Close"]),
                "volume": json_number(row["Volume"]),
                "previous_close": json_number(previous_close_visible.loc[index]),
                "hv20": json_number(hv20_visible.loc[index]),
                "atrp14": json_number(atrp14_visible.loc[index]),
                "rsi14": json_number(rsi14_visible.loc[index]),
                "candle_patterns": [
                    name for name, matches in candle_patterns.items()
                    if bool(matches.loc[index])
                ],
            }

        # --- Chart ---
        fig = make_subplots(
            rows=2, cols=1,
            shared_xaxes=True,
            vertical_spacing=0.04,
            row_heights=[0.78, 0.22],
        )

        # Candlestick / line
        if chart_type == "candlestick":
            fig.add_trace(go.Candlestick(
                x=df.index,
                open=df["Open"],
                high=df["High"],
                low=df["Low"],
                close=df["Close"],
                name="Price",
                customdata=hover_customdata,
                hovertemplate=(
                    "Date: %{x|%Y-%m-%d}<br>"
                    "Open: %{open:.2f}<br>"
                    "High: %{high:.2f}<br>"
                    "Low: %{low:.2f}<br>"
                    "Close: %{close:.2f}<br>"
                    "HV20: %{customdata[1]:.2f}%<br>"
                    "ATRP14: %{customdata[2]:.2f}%<br>"
                    "RSI14: %{customdata[3]:.2f}"
                    "<extra></extra>"
                ),
            ), row=1, col=1)
        else:
            fig.add_trace(go.Scatter(
                x=df.index,
                y=df["Close"],
                mode="lines",
                name="Price"
            ), row=1, col=1)

        # Wilder
        df["Wilder"] = df["Close"].ewm(span=wilder_days, adjust=False, min_periods=wilder_days).mean()
        fig.add_trace(go.Scatter(
            x=df.index,
            y=df["Wilder"],
            mode="lines",
            name=f"Wilder {wilder_days}d"
        ), row=1, col=1)

        # Historical mean-reversion signals.
        if buy_signals.any():
            signal_days = df[buy_signals]
            fig.add_trace(go.Scatter(
                x=signal_days.index,
                y=signal_days["Low"] * 0.985,
                mode="markers",
                name="Buy signal",
                marker=dict(
                    symbol="triangle-up",
                    size=11,
                    color=SIGNAL_MARKER,
                    line=dict(width=1, color="#b36200"),
                ),
                hovertemplate="Buy signal<br>%{x|%Y-%m-%d}<extra></extra>",
            ), row=1, col=1)

        if pullback_signals.any():
            signal_days = df[pullback_signals]
            fig.add_trace(go.Scatter(
                x=signal_days.index,
                y=signal_days["Low"] * 0.97,
                mode="markers",
                name="Trend pullback",
                marker=dict(symbol="triangle-up", size=10, color="#00897b"),
                hovertemplate="Trend pullback signal<br>%{x|%Y-%m-%d}<extra></extra>",
            ), row=1, col=1)

        if breakout_signals.any():
            signal_days = df[breakout_signals]
            fig.add_trace(go.Scatter(
                x=signal_days.index,
                y=signal_days["Low"] * 0.955,
                mode="markers",
                name="20-session breakout",
                marker=dict(symbol="diamond", size=10, color="#7e57c2"),
                hovertemplate="20-session breakout signal<br>%{x|%Y-%m-%d}<extra></extra>",
            ), row=1, col=1)

        pattern_styles = {
            "Bullish pin bar": ("triangle-up", "#00897b", "low", 0),
            "Bearish pin bar": ("triangle-down", "#e53935", "high", 0),
            "Inside bar": ("square", "#546e7a", "low", 1),
            "Bullish engulfing": ("diamond", "#2e7d32", "low", 2),
            "Bearish engulfing": ("diamond", "#c62828", "high", 1),
            "Piercing line": ("star", "#1565c0", "low", 3),
        }
        candle_range_visible = df["High"] - df["Low"]
        for pattern_name, matches in candle_patterns.items():
            if not matches.any():
                continue
            signal_days = df[matches]
            symbol, color, side, lane = pattern_styles[pattern_name]
            candle_gap = np.maximum(
                0.45 * candle_range_visible.loc[signal_days.index],
                0.0025 * signal_days["Close"].abs(),
            ) + lane * 0.35 * candle_range_visible.loc[signal_days.index]
            marker_y = (
                signal_days["Low"] - candle_gap
                if side == "low"
                else signal_days["High"] + candle_gap
            )
            fig.add_trace(go.Scatter(
                x=signal_days.index,
                y=marker_y,
                mode="markers",
                name=pattern_name,
                marker=dict(symbol=symbol, size=9, color=color, line=dict(width=1, color="white")),
                hovertemplate=f"{pattern_name}<br>%{{x|%Y-%m-%d}}<extra></extra>",
            ), row=1, col=1)

        if visible_abc:
            abc_points = visible_abc["points"]
            fig.add_trace(go.Scatter(
                x=[point[0] for point in abc_points],
                y=[point[1] for point in abc_points],
                text=[point[2] for point in abc_points],
                mode="lines+markers+text",
                textposition="top center",
                name=visible_abc["type"],
                line=dict(color="#ef6c00", width=2),
                marker=dict(size=8, color="#ef6c00", line=dict(width=1, color="white")),
                hovertemplate=(
                    "%{text}<br>%{x|%Y-%m-%d}<br>$%{y:.2f}"
                    "<extra>" + visible_abc["type"] + "</extra>"
                ),
            ), row=1, col=1)

        # Volume
        fig.add_trace(go.Bar(
            x=df.index,
            y=df["Volume"],
            name="Volume",
            marker_color="rgba(0,100,200,0.4)"
        ), row=2, col=1)

        fig.update_layout(
            height=max(400, min(1000, int(chart_height or 700))),
            margin=dict(l=50, r=25, t=35, b=35),
            hovermode="x",
            xaxis=dict(showspikes=True, spikemode="across"),
            xaxis2=dict(showspikes=True, spikemode="across"),
            yaxis=dict(title="Price (USD)"),
            yaxis2=dict(title="Volume"),
            template="plotly_white"
        )

        # --- Static metrics ---
        info = stock.info
        try:
            upcoming_earnings = next_earnings_date(stock.calendar)
        except Exception:
            upcoming_earnings = None
        if upcoming_earnings is None:
            earnings_timestamps = []
            for key in ("earningsTimestampStart", "earningsTimestamp", "earningsTimestampEnd"):
                value = info.get(key)
                if value is None:
                    continue
                if isinstance(value, (int, float, np.integer, np.floating)):
                    parsed_value = pd.to_datetime(value, unit="s", errors="coerce")
                else:
                    parsed_value = pd.to_datetime(value, errors="coerce")
                if not pd.isna(parsed_value):
                    earnings_timestamps.append(parsed_value)
            upcoming_earnings = next_earnings_date({"Earnings Date": earnings_timestamps})
        earnings_text = upcoming_earnings.strftime("%Y-%m-%d") if upcoming_earnings else "N/A"
        pe_ratio = info.get("trailingPE","N/A")
        pb_ratio = info.get("priceToBook","N/A")
        current_ratio = info.get("currentRatio","N/A")
        quick_ratio = info.get("quickRatio","N/A")

        fundamental_info = [
            metric_card("P/E Ratio", pe_ratio),
            metric_card("P/B Ratio", pb_ratio),
            metric_card("Current Ratio", current_ratio),
            metric_card("Quick Ratio", quick_ratio)
        ]

        financials = stock.financials if stock.financials is not None else None
        cashflow = stock.cashflow if stock.cashflow is not None else None
        revenue_growth = calc_growth(financials.loc["Total Revenue"]) if financials is not None and "Total Revenue" in financials.index else "N/A"
        eps_growth = calc_growth(financials.loc["Diluted EPS"]) if financials is not None and "Diluted EPS" in financials.index else "N/A"
        fcf_growth = calc_growth(cashflow.loc["Operating Cash Flow"]) if cashflow is not None and "Operating Cash Flow" in cashflow.index else "N/A"

        profit_info = [
            metric_card("Revenue Growth", revenue_growth),
            metric_card("EPS Growth", eps_growth),
            metric_card("Free Cash Flow Growth", fcf_growth)
        ]

        # --- Entry signal ---
        # The thresholds were calibrated on a 14-day Wilder span, so the
        # signal is always evaluated on 14 regardless of the chart setting.
        wilder14 = indicator_df["Close"].ewm(span=14, adjust=False, min_periods=14).mean()
        signal_disparity = indicator_df["Close"].iloc[-1] / wilder14.iloc[-1] * 100
        signal_rsi = rsi14.iloc[-1]

        label, color = entry_signal(signal_disparity, signal_rsi)

        # A period shorter than the 14-day window leaves these as NaN.
        disparity_text = "N/A" if np.isnan(signal_disparity) else f"{signal_disparity:.2f}"
        rsi_text = "N/A" if np.isnan(signal_rsi) else f"{signal_rsi:.1f}"
        latest_hv20 = hv20.iloc[-1]
        latest_atrp14 = atrp14.iloc[-1]
        hv20_text = "N/A" if not np.isfinite(latest_hv20) else f"{latest_hv20:.2f}%"
        atrp14_text = "N/A" if not np.isfinite(latest_atrp14) else f"{latest_atrp14:.2f}%"
        pullback_active = bool(pullback_signals.iloc[-1])
        breakout_active = bool(breakout_signals.iloc[-1])

        prior_low_5 = indicator_df["Low"].shift(1).rolling(5, min_periods=5).min().iloc[-1]
        prior_low_10 = indicator_df["Low"].shift(1).rolling(10, min_periods=10).min().iloc[-1]
        prior_high_20 = indicator_df["High"].shift(1).rolling(20, min_periods=20).max().iloc[-1]
        prior_low_20 = indicator_df["Low"].shift(1).rolling(20, min_periods=20).min().iloc[-1]
        latest_atr14 = atr14.iloc[-1]

        pullback_stop = prior_low_5 - 0.25 * latest_atr14
        pullback_target = prior_high_20
        breakout_stop = prior_low_10
        breakout_target = prior_high_20 + (prior_high_20 - prior_low_20)

        def plan_text(active, stop, target):
            if not active:
                return "—"
            stop_text = f"${stop:.2f}" if np.isfinite(stop) else "N/A"
            target_text = f"${target:.2f}" if np.isfinite(target) else "N/A"
            return f"Stop {stop_text} / Target {target_text}"

        signal_info = [
            metric_card(
                "ABC Correction",
                (
                    f"{visible_abc['type']} · C/A {visible_abc['c_to_a_percent']:.0f}%"
                    if visible_abc else "No visible pattern"
                ),
                "#ef6c00" if visible_abc else "#000000",
            ),
            metric_card("Disparity (14d)", disparity_text),
            metric_card("RSI (14d)", rsi_text),
            metric_card("HV20 (annualized)", hv20_text),
            metric_card("ATRP14", atrp14_text),
            metric_card("Mean Reversion", label, color),
            metric_card(
                "MR signals in period",
                str(int(buy_signals.sum())),
                SIGNAL_MARKER if buy_signals.any() else "#000000",
            ),
            metric_card(
                "Trend Pullback",
                "BUY SETUP" if pullback_active else "NO SIGNAL",
                RED if pullback_active else GREEN,
            ),
            metric_card(
                "Pullback stop / target",
                plan_text(pullback_active, pullback_stop, pullback_target),
            ),
            metric_card("Pullback signals in period", str(int(pullback_signals.sum()))),
            metric_card(
                "20-session Breakout",
                "BUY SETUP" if breakout_active else "NO SIGNAL",
                RED if breakout_active else GREEN,
            ),
            metric_card(
                "Breakout stop / target",
                plan_text(breakout_active, breakout_stop, breakout_target),
            ),
            metric_card("Breakout signals in period", str(int(breakout_signals.sum()))),
            html.Div(
                [
                    html.Div("Mean reversion: Disparity < 92 and RSI < 35; strong < 88 / 30."),
                    html.Div("Pullback: rising SMA50; after recent EMA20 touch, close reclaims EMA20 and prior high."),
                    html.Div("Breakout: close > prior 20-day high with volume >= 1.5x its prior 20-day average."),
                    html.Div("Pullback stop: prior 5-day low minus 0.25 ATR14; target: prior 20-day high."),
                    html.Div("Breakout stop: prior 10-day low; target: breakout level plus prior 20-day range height."),
                ],
                style={"fontSize": "11px", "color": "#333333", "lineHeight": "1.35"}
            )
        ]

        pattern_dates = [
            index for index in df.index
            if any(bool(matches.loc[index]) for matches in candle_patterns.values())
        ]
        latest_pattern_text = "None"
        if pattern_dates:
            latest_pattern_date = pattern_dates[-1]
            latest_pattern_names = [
                name for name, matches in candle_patterns.items()
                if bool(matches.loc[latest_pattern_date])
            ]
            latest_pattern_text = (
                f"{pd.Timestamp(latest_pattern_date).strftime('%Y-%m-%d')}: "
                + ", ".join(latest_pattern_names)
            )
        signal_info.extend([
            metric_card("Latest candle pattern", latest_pattern_text, "#1565c0" if pattern_dates else "#000000"),
            html.Div(
                [
                    html.Div("Pin bar: wick >= 2x body; opposite wick <= body; close in outer 35% of range."),
                    html.Div("Inside bar: current high and low are inside the previous candle's range."),
                    html.Div("Engulfing: opposite-color candle body fully engulfs the previous body."),
                    html.Div("Piercing line: bullish candle opens below prior close and closes above prior-body midpoint, below prior open."),
                ],
                style={"fontSize": "11px", "color": "#333333", "lineHeight": "1.35"}
            ),
        ])

        return fig, hover_rows, fundamental_info, profit_info, signal_info, earnings_text

    @app.callback(
        Output("market-trend-panel", "children"),
        Input("market-trend-refresh", "n_intervals"),
    )
    def update_market_trend(_refresh_count):
        try:
            breadth = sp500_breadth(int(time() // 3600))
        except Exception:
            return html.Div([
                metric_card("S&P 500 trend meter", "Data unavailable", GRAY),
                html.Div(
                    "Could not load the current S&P 500 constituent prices.",
                    style={"fontSize": "11px", "color": GRAY, "marginTop": "4px"},
                ),
            ], style={"marginBottom": "8px"})

        percent = breadth["percent"]
        if breadth["coverage_percent"] < 85:
            status, color = "DATA INCOMPLETE", GRAY
        elif percent > 50:
            status, color = "UPTREND", "#2e7d32"
        elif percent < 50:
            status, color = "DOWNTREND", "#c62828"
        else:
            status, color = "NEUTRAL", "#edaa00"

        bar = html.Div(
            html.Div(style={
                "width": f"{max(0, min(100, percent)):.1f}%",
                "height": "100%",
                "borderRadius": "5px",
                "backgroundColor": color,
            }),
            style={
                "height": "8px",
                "backgroundColor": "#e5e9f0",
                "borderRadius": "5px",
                "margin": "5px 0",
            },
        )
        coverage = (
            f"{breadth['strong']} of {breadth['eligible']} available stocks above SMA130 "
            f"({breadth['eligible']} of {breadth['constituents']} constituents covered). "
            f"Threshold: 50% · Data through {breadth['data_date']}."
        )
        return html.Div([
            html.Div([
                metric_card("S&P 500 trend meter", f"{percent:.1f}% above SMA130", color),
                metric_card("Market trend", status, color),
            ], style={"display": "flex", "flexWrap": "wrap", "gap": "8px"}),
            bar,
            html.Div(coverage, style={"fontSize": "11px", "color": GRAY}),
        ], style={
            "padding": "7px",
            "border": "1px solid #ddd",
            "borderRadius": "8px",
            "backgroundColor": "white",
            "fontFamily": "Arial, Helvetica, sans-serif",
        })

    @app.callback(
        Output("live-quote-panel", "children"),
        Input("ticker-input", "value"),
        Input("quote-refresh", "n_intervals"),
    )
    def update_live_quote(ticker, _refresh_count):
        if not ticker:
            return html.Div("Select a ticker to see its quote.", style={"color": GRAY})

        stock = yf.Ticker(ticker)
        try:
            quote_info = stock.info or {}
        except Exception:
            quote_info = {}
        try:
            fast_info = stock.fast_info
        except Exception:
            fast_info = {}

        sources = [quote_info, fast_info]

        def quote_number(keys):
            for source in sources:
                for key in keys:
                    try:
                        value = source.get(key)
                    except Exception:
                        continue
                    try:
                        number = float(value)
                    except (TypeError, ValueError):
                        continue
                    if np.isfinite(number):
                        return number
            return None

        price = quote_number(("regularMarketPrice", "currentPrice", "last_price", "lastPrice", "price"))
        previous_close = quote_number(("regularMarketPreviousClose", "previousClose", "previous_close"))
        day_low = quote_number(("regularMarketDayLow", "dayLow", "day_low"))
        day_high = quote_number(("regularMarketDayHigh", "dayHigh", "day_high"))
        bid = quote_number(("bid",))
        ask = quote_number(("ask",))
        currency = quote_info.get("currency") or quote_number(("currency",)) or "USD"

        # Fall back to Yahoo's intraday candles if quote metadata omits the
        # current price or today's range.
        if price is None or day_low is None or day_high is None:
            try:
                intraday = stock.history(period="1d", interval="1m")
                if not intraday.empty:
                    if price is None:
                        price = float(intraday["Close"].dropna().iloc[-1])
                    if day_low is None:
                        day_low = float(intraday["Low"].min())
                    if day_high is None:
                        day_high = float(intraday["High"].max())
            except Exception:
                pass

        change = (
            price - previous_close
            if price is not None and previous_close is not None
            else None
        )
        change_percent = (
            change / previous_close * 100
            if change is not None and previous_close not in (None, 0)
            else None
        )
        up_color = "#2e7d32"
        down_color = "#c62828"
        change_color = up_color if change is not None and change >= 0 else down_color

        def price_text(value):
            return f"{value:,.2f}" if value is not None else "N/A"

        price_display = price_text(price)
        change_display = (
            f"{change:+,.2f}  ({change_percent:+.2f}%)"
            if change is not None and change_percent is not None
            else "Change unavailable"
        )
        spread = ask - bid if ask is not None and bid is not None else None
        spread_percent = spread / price * 100 if spread is not None and price not in (None, 0) else None
        spread_display = (
            f"{spread:,.2f} ({spread_percent:.3f}%)"
            if spread is not None and spread_percent is not None
            else "N/A"
        )

        range_position = None
        if price is not None and day_low is not None and day_high is not None and day_high > day_low:
            range_position = max(0, min(100, (price - day_low) / (day_high - day_low) * 100))

        range_bar = html.Div("Today's range unavailable", style={"color": GRAY, "fontSize": "12px"})
        if range_position is not None:
            range_bar = html.Div([
                html.Div(
                    "▼",
                    style={
                        "position": "absolute",
                        "left": f"{range_position:.1f}%",
                        "top": "-14px",
                        "transform": "translateX(-50%)",
                        "fontSize": "14px",
                        "color": change_color,
                    },
                ),
                html.Div(
                    style={
                        "width": f"{range_position:.1f}%",
                        "height": "100%",
                        "borderRadius": "8px",
                        "backgroundColor": change_color,
                    },
                ),
            ], style={
                "position": "relative",
                "height": "8px",
                "marginTop": "10px",
                "borderRadius": "8px",
                "backgroundColor": "#e5e9f0",
            })

        return html.Div([
            html.Div([
                html.Span(f"{ticker.upper()} · {currency}", style={"fontSize": "9px", "color": GRAY}),
                html.Strong(price_display, style={"fontSize": "21px", "color": "#42464a"}),
                html.Span(change_display, style={"fontSize": "12px", "color": change_color, "fontWeight": "bold"}),
            ], style={"display": "flex", "alignItems": "baseline", "gap": "7px", "whiteSpace": "nowrap"}),
            html.Div([
                html.Span([html.Span("Ask ", style={"color": down_color}), html.Strong(price_text(ask), style={"color": down_color})]),
                html.Span([html.Span("Bid ", style={"color": "#2855b7"}), html.Strong(price_text(bid), style={"color": "#2855b7"})]),
                html.Span([html.Span("Spread ", style={"color": GRAY}), html.Strong(spread_display, style={"color": GRAY})]),
            ], style={"display": "flex", "alignItems": "center", "gap": "12px", "fontSize": "11px", "whiteSpace": "nowrap"}),
            html.Div([
                html.Span("Today's Range", style={"fontSize": "10px", "color": "#42464a", "whiteSpace": "nowrap"}),
                html.Span(price_text(day_low), style={"fontSize": "11px", "whiteSpace": "nowrap"}),
                html.Div(range_bar, style={"flex": "1", "minWidth": "70px"}),
                html.Span(price_text(day_high), style={"fontSize": "11px", "whiteSpace": "nowrap"}),
            ], style={"display": "flex", "alignItems": "center", "gap": "8px", "flex": "1 1 250px"}),
            html.Span(
                f"Updated {pd.Timestamp.now().strftime('%H:%M:%S')}",
                style={"fontSize": "8px", "color": GRAY, "whiteSpace": "nowrap", "marginLeft": "auto"},
            ),
        ], style={
            "display": "flex",
            "flexWrap": "wrap",
            "alignItems": "center",
            "gap": "8px 14px",
            "padding": "6px 10px",
            "border": "1px solid #d8dce2",
            "borderRadius": "10px",
            "backgroundColor": "white",
            "fontFamily": "Arial, Helvetica, sans-serif",
        })
