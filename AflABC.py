"""Small Python port of the ABC pattern logic in ABC + BestTrend Scan.afl."""

import numpy as np
import pandas as pd


def _zigzag_pivots(values, change_percent, pivot_kind):
    """Return confirmed ZigZag pivots as (bar_position, value) pairs."""
    values = np.asarray(values, dtype=float)
    threshold = float(change_percent) / 100.0
    valid = np.flatnonzero(np.isfinite(values))
    if len(valid) < 2 or threshold <= 0:
        return []

    first = int(valid[0])
    high_pos = low_pos = first
    high_value = low_value = values[first]
    direction = 0
    pivots = []

    for pos in valid[1:]:
        pos = int(pos)
        value = values[pos]

        if direction == 0:
            if value > high_value:
                high_pos, high_value = pos, value
            if value < low_value:
                low_pos, low_value = pos, value

            if low_value > 0 and value >= low_value * (1 + threshold):
                if pivot_kind == "trough":
                    pivots.append((low_pos, low_value))
                direction = 1
                high_pos, high_value = pos, value
            elif high_value > 0 and value <= high_value * (1 - threshold):
                if pivot_kind == "peak":
                    pivots.append((high_pos, high_value))
                direction = -1
                low_pos, low_value = pos, value
            continue

        if direction > 0:
            if value >= high_value:
                high_pos, high_value = pos, value
            if high_value > 0 and value <= high_value * (1 - threshold):
                if pivot_kind == "peak":
                    pivots.append((high_pos, high_value))
                direction = -1
                low_pos, low_value = pos, value
        else:
            if value <= low_value:
                low_pos, low_value = pos, value
            if low_value > 0 and value >= low_value * (1 + threshold):
                if pivot_kind == "trough":
                    pivots.append((low_pos, low_value))
                direction = 1
                high_pos, high_value = pos, value

    return pivots


def latest_abc_pattern(data, change_percent=3.0):
    """Return the newest ABC correction that satisfies the AFL pattern rules.

    The AFL scan uses the latest three confirmed peaks in High and troughs in
    Low, then checks their order, durations, shape, and C-to-A ratio. This
    returns only the latest pattern, matching the AFL chart's LastValue plot.
    """
    required = {"High", "Low", "Close"}
    if data is None or len(data) < 20 or not required.issubset(data.columns):
        return None

    peaks = _zigzag_pivots(data["High"].to_numpy(), change_percent, "peak")
    troughs = _zigzag_pivots(data["Low"].to_numpy(), change_percent, "trough")
    if len(peaks) < 3 or len(troughs) < 2:
        return None

    s3, s2, s1 = peaks[-3], peaks[-2], peaks[-1]
    d2, d1 = troughs[-2], troughs[-1]
    s3_pos, s3_value = s3
    s2_pos, s2_value = s2
    s1_pos, s1_value = s1
    d2_pos, d2_value = d2
    d1_pos, d1_value = d1

    # AFL bars-ago ordering: S2, D2, S1, D1 from older to newer.
    if not (s2_pos < d2_pos < s1_pos < d1_pos):
        return None
    if not (s1_value > d1_value and s2_value > d2_value and s2_value > s3_value):
        return None

    bars_since = len(data) - 1
    s1_bars_ago = bars_since - s1_pos
    d1_bars_ago = bars_since - d1_pos
    s2_bars_ago = bars_since - s2_pos
    d2_bars_ago = bars_since - d2_pos
    duration_a = d2_pos - s2_pos
    duration_b = s1_pos - d2_pos
    duration_c = d1_pos - s1_pos

    if not (duration_a >= 3 and duration_b >= 2 and duration_c >= 3):
        return None
    if not (d2_bars_ago > s1_bars_ago > d1_bars_ago):
        return None

    high_after_b = data["High"].iloc[s1_pos:]
    low_after_c = data["Low"].iloc[d1_pos:]
    if high_after_b.max() > s1_value or low_after_c.min() < d1_value:
        return None

    moving_average = data["Close"].rolling(15, min_periods=15).mean().iloc[-1]
    if not np.isfinite(moving_average) or s2_value <= moving_average:
        return None

    if s1_value > s2_value and d1_value > d2_value:
        pattern_type = "ABC pędząca"
        max_b_duration = duration_a + 3
    elif s1_value < s2_value and d1_value < d2_value:
        pattern_type = "ABC regularna"
        max_b_duration = min(duration_a, duration_c)
    elif s1_value < s2_value and d1_value > d2_value:
        pattern_type = "ABC płaska"
        max_b_duration = min(duration_a, duration_c)
    else:
        return None

    if duration_b > max_b_duration:
        return None

    if s1_value == d1_value or s2_value == d2_value:
        return None
    c_to_a_percent = 100 * (s1_value - d1_value) / (s2_value - d2_value)
    if not 60 < c_to_a_percent < 120:
        return None

    return {
        "type": pattern_type,
        "c_to_a_percent": float(c_to_a_percent),
        "points": [
            (data.index[s2_pos], float(s2_value), ""),
            (data.index[d2_pos], float(d2_value), "A"),
            (data.index[s1_pos], float(s1_value), "B"),
            (data.index[d1_pos], float(d1_value), "C"),
        ],
    }
