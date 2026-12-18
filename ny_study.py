#!/usr/bin/env python3
"""
BTC study: over the last 100 New York sessions, how often is the 2nd 30-minute
candle the opposite of the 1st one?

Uses Binance BTCUSDT 30m candles. Sessions are Mon-Fri, New York time (handles daylight saving).
Results are printed and also written to the GitHub run "Summary" page.
"""
import os
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import requests

# ===================== SETTINGS =====================
SYMBOL = "BTCUSDT"
SESSIONS = 100
# Session starts to test (New York time). 9:30 = NYSE open, 8:00 = FX/futures-style NY open.
START_TIMES = [(9, 30), (8, 0)]
WEEKDAYS_ONLY = True
# ====================================================

NY = ZoneInfo("America/New_York")
UTC = ZoneInfo("UTC")
BASES = ["https://data-api.binance.vision", "https://api.binance.com"]
HALF_HOUR_MS = 30 * 60 * 1000


def api_get(path, params):
    last = None
    for base in BASES:
        for _ in range(2):
            try:
                r = requests.get(base + path, params=params, timeout=30)
                if r.status_code == 200:
                    return r.json()
                last = f"{base} -> HTTP {r.status_code}"
            except Exception as e:
                last = f"{base} -> {e}"
            time.sleep(1)
    raise RuntimeError(last)


def fetch_candles(start_ms, end_ms):
    """Returns {open_time_ms: (open, close)} for 30m candles."""
    out = {}
    t = start_ms
    while t < end_ms:
        data = api_get("/api/v3/klines", {
            "symbol": SYMBOL, "interval": "30m",
            "startTime": t, "endTime": end_ms, "limit": 1000,
        })
        if not data:
            break
        for k in data:
            out[int(k[0])] = (float(k[1]), float(k[4]))
        t = int(data[-1][0]) + HALF_HOUR_MS
        if len(data) < 1000:
            break
    return out


def session_days(n, now_ny):
    """Most recent days (New York dates) to examine, newest first."""
    days = []
    d = now_ny.date()
    while len(days) < n * 2:  # collect extra days, trimmed later
        if not (WEEKDAYS_ONLY and d.weekday() >= 5):
            days.append(d)
        d -= timedelta(days=1)
    return days


def analyse(candles, hour, minute, now_ms):
    rows = []
    for d in session_days(SESSIONS + 10, datetime.now(NY)):
        start = datetime(d.year, d.month, d.day, hour, minute, tzinfo=NY)
        k1 = int(start.astimezone(UTC).timestamp() * 1000)
        k2 = k1 + HALF_HOUR_MS
        if k2 + HALF_HOUR_MS > now_ms:  # 2nd candle not finished yet
            continue
        if k1 not in candles or k2 not in candles:
            continue
        rows.append((d, candles[k1], candles[k2]))
        if len(rows) == SESSIONS:
            break

    same = opp = flat = full = 0
    up_then_down = down_then_up = 0
    for d, (o1, c1), (o2, c2) in rows:
        dir1 = (c1 > o1) - (c1 < o1)
        dir2 = (c2 > o2) - (c2 < o2)
        if dir1 == 0 or dir2 == 0:
            flat += 1
        elif dir1 == dir2:
            same += 1
        else:
            opp += 1
            if dir1 == 1:
                up_then_down += 1
                if c2 < o1:  # 2nd candle closes below where the 1st one opened
                    full += 1
            else:
                down_then_up += 1
                if c2 > o1:
                    full += 1
    n = len(rows)
    pct = lambda x: f"{x / n * 100:.0f}%" if n else "n/a"
    first, last = (rows[-1][0], rows[0][0]) if rows else (None, None)
    lines = [
        f"### New York session start {hour:02d}:{minute:02d} ET  (BTCUSDT, 30m candles)",
        f"Sessions checked: {n}" + (f"  ({first} to {last})" if rows else ""),
        f"- 2nd candle SAME direction as 1st: {same} ({pct(same)})",
        f"- 2nd candle OPPOSITE direction to 1st: {opp} ({pct(opp)})",
        f"    - 1st up, 2nd down: {up_then_down}   |   1st down, 2nd up: {down_then_up}",
        f"    - FULL reversal (opposite AND closes beyond the 1st candle's open): {full} ({pct(full)})",
        f"- Flat candle (open = close, ignored): {flat}",
        "",
    ]
    return "\n".join(lines)


def main():
    now_ms = int(time.time() * 1000)
    start_ms = now_ms - 170 * 24 * 3600 * 1000  # ~170 days covers 100 weekday sessions
    candles = fetch_candles(start_ms, now_ms)
    print(f"Downloaded {len(candles)} thirty-minute candles.\n")
    report = "## BTC: is the 2nd New York 30m candle the opposite of the 1st?\n\n"
    for h, m in START_TIMES:
        report += analyse(candles, h, m, now_ms) + "\n"
    report += ("_Direction = candle colour (close vs open). Weekdays only. "
               "US market holidays are included because crypto trades 24/7._\n")
    print(report)
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a") as f:
            f.write(report)


if __name__ == "__main__":
    main()
