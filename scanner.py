#!/usr/bin/env python3
"""
Head & Shoulders scanner + USDT.D level alerts -> Telegram.
"""
import json
import os
import sys
import time

import requests

# =====================  SETTINGS (edit these)  =====================
TIMEFRAMES = ["1h", "4h", "1d"]

TOP_COINS = 150                  # how many coins to scan (ranked by 24h volume)
MIN_24H_VOLUME_USDT = 5_000_000  # ignore coins trading less than this per day

DETECT_REGULAR = True            # normal Head & Shoulders (bearish)
DETECT_INVERSE = True            # Inverse Head & Shoulders (bullish). Set False to disable
ALERT_ON_BREAKOUT = True         # also alert when price breaks the neckline

# How "swingy" a high/low must be to count. Bigger = fewer, bigger patterns.
PIVOT_STRENGTH = {"1h": 4, "4h": 4, "1d": 3}

# Pattern strictness (bigger numbers = more lenient, smaller = stricter)
MIN_HEAD_PCT = 2.0         # head must be at least this % higher than both shoulders
MIN_PATTERN_PCT = 3.0      # whole pattern (head to neckline) must be at least this % tall
SHOULDER_TOLERANCE = 0.40  # how different the two shoulders may be (fraction of pattern height)
NECKLINE_TOLERANCE = 0.40  # how tilted the neckline may be (fraction of pattern height)

# USDT dominance alerts. Example: USDTD_LEVELS = [5.8, 6.2, 6.5]
USDTD_LEVELS = []

STATE_FILE = "state.json"
# ===================================================================

BASE_URLS = ["https://data-api.binance.vision", "https://api.binance.com"]
STABLES = {
    "USDC", "FDUSD", "TUSD", "USDP", "DAI", "BUSD", "EUR", "AEUR", "USDE", "XUSD",
    "PYUSD", "USD1", "UST", "EURI", "GBP", "TRY", "BRL", "RLUSD", "USDS", "BFUSD",
}
TV_INTERVAL = {"1h": "60", "4h": "240", "1d": "D"}

DRY = False


# ---------------------------- helpers ----------------------------
def api_get(path, params=None):
    last = None
    for base in BASE_URLS:
        for _ in range(2):
            try:
                r = requests.get(base + path, params=params, timeout=20)
                if r.status_code == 200:
                    return r.json()
                last = f"{base} -> HTTP {r.status_code}"
            except Exception as e:  # network hiccup
                last = f"{base} -> {e}"
            time.sleep(0.5)
    raise RuntimeError(last)


def send(text):
    if DRY:
        print("\n--- TELEGRAM (dry run) ---\n" + text)
        return
    token = "".join((os.environ.get("TELEGRAM_TOKEN") or "").split()).strip('"')
    chat = "".join((os.environ.get("TELEGRAM_CHAT_ID") or "").split()).strip('"')
    if not token or not chat:
        print("Missing TELEGRAM_TOKEN / TELEGRAM_CHAT_ID")
        return
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            data={"chat_id": chat, "text": text, "disable_web_page_preview": "true"},
            timeout=20,
        )
        if r.status_code != 200:
            print("Telegram error:", r.status_code, r.text[:200])
    except Exception as e:
        print("Telegram error:", e)


def fmt(x):
    return f"{x:.6g}"


def load_state():
    try:
        with open(STATE_FILE) as f:
            s = json.load(f)
    except Exception:
        s = {}
    s.setdefault("sent", {})
    cutoff = time.time() - 30 * 86400
    s["sent"] = {k: v for k, v in s["sent"].items() if v > cutoff}
    return s


def save_state(s):
    with open(STATE_FILE, "w") as f:
        json.dump(s, f, indent=1)


# ------------------------ pattern detection ------------------------
def pivot_highs(vals, k):
    """Indexes of swing highs: higher than k bars on the left and right."""
    out = []
    for i in range(k, len(vals) - k):
        v = vals[i]
        if v > max(vals[i - k:i]) and v >= max(vals[i + 1:i + k + 1]):
            out.append(i)
    return out


def detect(highs, lows, closes, k):
    """
    Looks for a Head & Shoulders TOP in the given series.
    (For the inverse pattern, the caller passes in flipped series.)
    Returns None or a dict describing the pattern.
    """
    n = len(closes)
    peaks = pivot_highs(highs, k)
    if len(peaks) < 3:
        return None
    ls_i, h_i, rs_i = peaks[-3:]
    LS, H, RS = highs[ls_i], highs[h_i], highs[rs_i]

    if not (H > LS and H > RS):
        return None
    if (H - max(LS, RS)) / abs(H) * 100 < MIN_HEAD_PCT:
        return None

    t1_i = min(range(ls_i, h_i + 1), key=lambda i: lows[i])
    t2_i = min(range(h_i, rs_i + 1), key=lambda i: lows[i])
    T1, T2 = lows[t1_i], lows[t2_i]
    neck_avg = (T1 + T2) / 2
    height = H - neck_avg

    if height / abs(H) * 100 < MIN_PATTERN_PCT:
        return None
    if abs(LS - RS) > SHOULDER_TOLERANCE * height:
        return None
    if abs(T1 - T2) > NECKLINE_TOLERANCE * height:
        return None
    if min(LS, RS) - neck_avg < 0.25 * height:
        return None

    d1, d2 = h_i - ls_i, rs_i - h_i
    if d2 == 0 or not (0.4 <= d1 / d2 <= 2.5):
        return None
    if n - 1 - rs_i > d2:  # right shoulder too old
        return None

    slope = (T2 - T1) / (t2_i - t1_i)

    def neckline(i):
        return T2 + slope * (i - t2_i)

    if max(highs[rs_i + 1:]) >= H:  # head exceeded again -> pattern invalid
        return None

    broke = None
    for i in range(rs_i + 1, n):
        if closes[i] < neckline(i):
            broke = i
            break

    if broke is None:
        status = "forming"
    elif n - 1 - broke <= 2:
        status = "breakout"
    else:
        return None

    return {
        "status": status,
        "head": H, "ls": LS, "rs": RS,
        "neck_now": neckline(n - 1),
        "head_idx": h_i,
    }


# ----------------------------- scanning -----------------------------
def get_symbols():
    data = api_get("/api/v3/ticker/24hr")
    rows = []
    for d in data:
        s = d["symbol"]
        if not s.endswith("USDT"):
            continue
        if s[:-4] in STABLES:
            continue
        vol = float(d["quoteVolume"])
        if vol >= MIN_24H_VOLUME_USDT:
            rows.append((vol, s))
    rows.sort(reverse=True)
    return [s for _, s in rows[:TOP_COINS]]


def analyse(symbol, tf, state):
    kl = api_get("/api/v3/klines", {"symbol": symbol, "interval": tf, "limit": 200})
    if len(kl) < 60:
        return
    kl = kl[:-1]  # drop the candle that is still open
    t = [int(x[0]) for x in kl]
    h = [float(x[2]) for x in kl]
    l = [float(x[3]) for x in kl]
    c = [float(x[4]) for x in kl]
    k = PIVOT_STRENGTH[tf]

    jobs = []
    if DETECT_REGULAR:
        jobs.append(("regular", 1, (h, l, c)))
    if DETECT_INVERSE:
        jobs.append(("inverse", -1, ([-x for x in l], [-x for x in h], [-x for x in c])))

    for kind, sign, (hh, ll, cc) in jobs:
        res = detect(hh, ll, cc, k)
        if not res:
            continue
        if res["status"] == "breakout" and not ALERT_ON_BREAKOUT:
            continue

        key = f"{symbol}|{tf}|{kind}|{res['status']}|{t[res['head_idx']]}"
        if key in state["sent"]:
            continue
        state["sent"][key] = time.time()

        head = sign * res["head"]
        neck = sign * res["neck_now"]
        price = c[-1]
        dist = abs(price - neck) / neck * 100

        if kind == "regular":
            title = "Head & Shoulders (bearish)"
            icon = "🔻"
            side = "above" if price > neck else "below"
        else:
            title = "Inverse Head & Shoulders (bullish)"
            icon = "🔺"
            side = "below" if price < neck else "above"

        if res["status"] == "forming":
            line1 = f"{icon} {title} FORMING"
            line3 = f"Price {fmt(price)} is {dist:.1f}% {side} the neckline"
        else:
            line1 = f"⚡ {title} NECKLINE BROKEN"
            line3 = f"Price {fmt(price)} is {dist:.1f}% through the neckline"

        link = f"https://www.tradingview.com/chart/?symbol=BINANCE:{symbol}&interval={TV_INTERVAL[tf]}"
        msg = (
            f"{line1}\n{symbol} · {tf}\n"
            f"Head {fmt(head)} | Neckline ~{fmt(neck)}\n{line3}\n{link}"
        )
        send(msg)


def check_usdtd(state):
    if not USDTD_LEVELS:
        return
    try:
        r = requests.get("https://api.coingecko.com/api/v3/global", timeout=20).json()
        cur = float(r["data"]["market_cap_percentage"]["usdt"])
    except Exception as e:
        print("USDT.D fetch failed:", e)
        return
    prev = state.get("usdtd_last")
    print(f"USDT.D now {cur:.2f}%")
    if prev is not None:
        for lvl in USDTD_LEVELS:
            if prev < lvl <= cur:
                send(f"📈 USDT.D crossed UP through {lvl}% (now {cur:.2f}%)")
            elif prev > lvl >= cur:
                send(f"📉 USDT.D crossed DOWN through {lvl}% (now {cur:.2f}%)")
    state["usdtd_last"] = cur


def main():
    global DRY
    args = sys.argv[1:]
    DRY = "--dry" in args
    state = load_state()

    check_usdtd(state)

    symbols = get_symbols()
    print(f"Scanning {len(symbols)} coins on {TIMEFRAMES} ...")
    for sym in symbols:
        for tf in TIMEFRAMES:
            try:
                analyse(sym, tf, state)
            except Exception as e:
                print(f"{sym} {tf}: {e}")
            time.sleep(0.05)

    save_state(state)
    print("Done.")


if __name__ == "__main__":
    main()
