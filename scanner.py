#!/usr/bin/env python3
"""
Head & Shoulders scanner + USDT.D level alerts -> Telegram.

Scans the most-traded USDT coins on Binance (1h, 4h, 1d) and messages you when a
Head & Shoulders is forming (or when the neckline just broke).

Run locally for a test:   python scanner.py --dry
Real run:                 python scanner.py        (needs TELEGRAM_TOKEN and TELEGRAM_CHAT_ID)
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

# --- Pattern rules (tuned from real Head & Shoulders examples) ---
# A "swing" = a move of at least this % in the opposite direction.
# Bigger = only big, clear swings count (small wiggles are ignored).
ZIGZAG_DEV = {"1h": 0.03, "4h": 0.03, "1d": 0.045}

# Whole pattern (head down to neckline) must be at least this % of price.
MIN_PATTERN_PCT = {"1h": 7.0, "4h": 7.0, "1d": 9.0}

HEAD_MIN_FRAC = 0.20       # head must stand out above the higher shoulder by this share of pattern height
SHOULDER_TOLERANCE = 0.40  # how different the two shoulders may be (share of pattern height)
NECKLINE_TOLERANCE = 0.40  # how tilted the neckline may be (share of pattern height)
SHOULDER_MIN_FRAC = 0.35   # both shoulders must rise at least this share of pattern height above the neckline
MIN_SPAN_BARS = 24         # left shoulder to right shoulder must span at least this many candles
MAX_SPAN_BARS = 150        # ...and at most this many
RS_PULLBACK_FRAC = 0.15    # price must have dropped this share of pattern height from the right shoulder top
MAX_ABOVE_NECK_FRAC = 0.70 # and still be within this share of pattern height above the neckline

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
def zigzag(highs, lows, dev):
    """
    Finds the main swing highs/lows, ignoring wiggles smaller than `dev` (e.g. 0.035 = 3.5%).
    Returns a list of (index, price, 'H' or 'L'). The last point is still developing.
    """
    n = len(highs)
    piv = []
    up_i = dn_i = 0
    direction = 0
    ext_i = 0
    start = n
    for i in range(1, n):
        if highs[i] > highs[up_i]:
            up_i = i
        if lows[i] < lows[dn_i]:
            dn_i = i
        if highs[up_i] - lows[dn_i] >= dev * abs(lows[dn_i]):
            if up_i > dn_i:
                piv.append((dn_i, lows[dn_i], "L"))
                direction, ext_i = 1, up_i
            else:
                piv.append((up_i, highs[up_i], "H"))
                direction, ext_i = -1, dn_i
            start = i + 1
            break
    if direction == 0:
        return []
    for i in range(start, n):
        if direction == 1:
            if highs[i] > highs[ext_i]:
                ext_i = i
            elif highs[ext_i] - lows[i] >= dev * abs(highs[ext_i]):
                piv.append((ext_i, highs[ext_i], "H"))
                direction, ext_i = -1, i
        else:
            if lows[i] < lows[ext_i]:
                ext_i = i
            elif highs[i] - lows[ext_i] >= dev * abs(lows[ext_i]):
                piv.append((ext_i, lows[ext_i], "L"))
                direction, ext_i = 1, i
    if direction == 1:
        piv.append((ext_i, highs[ext_i], "H"))
    else:
        piv.append((ext_i, lows[ext_i], "L"))
    return piv


def detect(highs, lows, closes, tf):
    """
    Looks for a Head & Shoulders TOP (for the inverse pattern the caller passes flipped series).
    Returns None or a dict describing the pattern.
    """
    n = len(closes)
    piv = zigzag(highs, lows, ZIGZAG_DEV[tf])
    if len(piv) < 5:
        return None
    r = len(piv) - 1 if piv[-1][2] == "H" else len(piv) - 2
    if r < 4:
        return None
    (ls_i, LS, _), (t1_i, T1, _), (h_i, H, _), (t2_i, T2, _), (rs_i, RS, _) = piv[r - 4:r + 1]

    if not (H > LS and H > RS):
        return None

    neck_avg = (T1 + T2) / 2
    height = H - neck_avg
    if height <= 0 or height / abs(H) * 100 < MIN_PATTERN_PCT[tf]:
        return None
    if H - max(LS, RS) < HEAD_MIN_FRAC * height:
        return None
    if abs(LS - RS) > SHOULDER_TOLERANCE * height:
        return None
    if abs(T1 - T2) > NECKLINE_TOLERANCE * height:
        return None
    if min(LS, RS) - neck_avg < SHOULDER_MIN_FRAC * height:
        return None

    d1, d2 = h_i - ls_i, rs_i - h_i
    if d2 == 0 or not (0.4 <= d1 / d2 <= 2.5):
        return None
    span = rs_i - ls_i
    if span < MIN_SPAN_BARS or span > MAX_SPAN_BARS:
        return None
    if n - 1 - rs_i > d2:  # right shoulder too old
        return None

    after = highs[rs_i + 1:]
    if after and max(after) >= H:  # head exceeded again -> pattern invalid
        return None

    slope = (T2 - T1) / (t2_i - t1_i)

    def neckline(i):
        return T2 + slope * (i - t2_i)

    broke = None
    for i in range(rs_i + 1, n):
        if closes[i] < neckline(i):
            broke = i
            break

    neck_now = neckline(n - 1)
    if broke is None:
        if RS - closes[-1] < RS_PULLBACK_FRAC * height:  # right shoulder not clearly in yet
            return None
        if closes[-1] - neck_now > MAX_ABOVE_NECK_FRAC * height:
            return None
        status = "forming"
    elif n - 1 - broke <= 2:
        status = "breakout"
    else:
        return None

    return {
        "status": status,
        "head": H, "ls": LS, "rs": RS,
        "neck_now": neck_now,
        "target": neck_now - height,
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

    jobs = []
    if DETECT_REGULAR:
        jobs.append(("regular", 1, (h, l, c)))
    if DETECT_INVERSE:
        jobs.append(("inverse", -1, ([-x for x in l], [-x for x in h], [-x for x in c])))

    for kind, sign, (hh, ll, cc) in jobs:
        res = detect(hh, ll, cc, tf)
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
        target = sign * res["target"]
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
            f"Head {fmt(head)} | Neckline ~{fmt(neck)}\n{line3}\n"
            f"Measured-move target ~{fmt(target)}\n{link}"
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
