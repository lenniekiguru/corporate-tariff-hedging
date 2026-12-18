"""
Live recorder: every 5 minutes during market hours, save the real order books for the same
S&P 500 close bet on Kalshi and Polymarket, plus same-day SPX options quotes from Yahoo.

Why: the history APIs give prices but not tradable bid/ask with sizes (Polymarket has no
historical book at all, and option quotes need a paid feed). The recorder captures what a
trader could actually have hit on each venue at the same moment.

    python -m samebet.recorder --auto --until 12:45   # how the scheduled job runs it
    python -m samebet.recorder --once                 # one snapshot now, then exit

--auto: on a trading day, wait for the open if it is less than 75 minutes away and record
until --until (or the close). Any other time it takes one test snapshot and exits; on a
holiday or weekend it does nothing.

Two files per day in samebet/live/<date>/:
  fast.jsonl.gz       every FAST_SEC seconds (10 by default): Polymarket's best levels read just
                      before and just after both Kalshi market lists (read back to back), which give
                      the best bid, ask and sizes for every Kalshi contract. Only Kalshi quotes that
                      changed since the last read are written; each contract's wording is written once.
                      Every call has its request and receipt time.
  snapshots.jsonl.gz  every 5 minutes: full Kalshi order books near the money (best 10 levels),
                      Polymarket's book before and after them, all range brackets, Yahoo SPXW options.
"""
import argparse, gzip, json, os, time
from datetime import datetime, timedelta, timezone

from . import config, kalshi, polymarket, timegrid
from .net import get_json
from .pricing import kalshi_median
LIVE = os.path.join(config.HERE, "live")
NEAR = 120.0      # record Kalshi strikes within this many points of the coin-flip level
DEPTH = 10        # price levels kept per side
RATE = 10.0       # Kalshi requests per second while reading books (keeps one snapshot to a few seconds)


def now_et():
    return datetime.now(timezone.utc).astimezone(timegrid.NY)


def stamp():
    """When this row's data was fetched (UTC, milliseconds)."""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def session_et(d):
    start = datetime.combine(d, datetime.min.time(), timegrid.NY).replace(hour=9, minute=30)
    end = datetime.combine(d, timegrid.close_time(d), timegrid.NY)
    return start, end


def trim_levels(levels, best_high: bool):
    """Keep the best DEPTH levels. Works for [[price, size], ...] and [{'price':..,'size':..}, ...]."""
    if not isinstance(levels, list):
        return levels
    def price(l):
        p = l.get("price") if isinstance(l, dict) else l[0]
        return float(p)
    try:
        return sorted(levels, key=price, reverse=best_high)[:DEPTH]
    except (TypeError, ValueError, IndexError, KeyError):
        return levels[:DEPTH]


def trim_kalshi_book(book):
    """Kalshi books list YES bids and NO bids; the best of each is the highest price.
    Keys are kept as sent ('yes_dollars' = dollars, 'yes' = cents) so units stay unambiguous."""
    if not isinstance(book, dict):
        return book
    return {k: trim_levels(v, best_high=True) for k, v in book.items()}


def summary_fields(m):
    """Top of book from the market list: one response for every market in the event, so these
    quotes are all from the same moment. Prices in dollars, sizes in contracts."""
    return {"yes_bid": kalshi.dollars(m, "yes_bid"), "yes_ask": kalshi.dollars(m, "yes_ask"),
            "yes_bid_size": kalshi.size(m, "yes_bid"), "yes_ask_size": kalshi.size(m, "yes_ask")}


def kalshi_list(series, d):
    """Every market in the day's event, from the market list (one response, all quotes from the
    same moment), with when the request went out and the answer came back."""
    timing, ms, cursor = {}, [], None
    for _ in range(5):                                   # pages, in the rare case of > 1000 markets
        params = {"event_ticker": kalshi.event_ticker(series, d), "limit": 1000}
        if cursor:
            params["cursor"] = cursor
        page = {}
        j = get_json("kalshi", config.KALSHI_API + "/markets", params, rate=RATE, cache=False, timing=page) or {}
        timing.setdefault("req", page.get("req"))
        timing["recv"], timing["status"] = page.get("recv"), page.get("status")
        ms += j.get("markets") or []
        cursor = j.get("cursor")
        if not cursor or len(j.get("markets") or []) < 1000:
            break
    return ms, timing


def kalshi_lists(d):
    """Both Kalshi lists, read back to back so thresholds and ranges are priced together."""
    above, t1 = kalshi_list(config.KALSHI_ABOVE, d)
    ranges, t2 = kalshi_list(config.KALSHI_RANGE, d)
    return {"above": (above, t1), "ranges": (ranges, t2)}


def kalshi_books(d, ts, listed=None):
    rows = []
    ms, timing = listed or kalshi_list(config.KALSHI_ABOVE, d)
    listed_at = timing.get("recv")
    ms = [m for m in ms if kalshi.threshold(m) is not None]
    if not ms:
        return rows, None
    quotes = []
    for m in ms:
        f = summary_fields(m)
        b, a = f["yes_bid"], f["yes_ask"]
        quotes.append((kalshi.threshold(m), b if b and b > 0 else None, a if a is not None and a < 1 else None))
    level = kalshi_median(quotes)
    near = [m for m in ms if level is None or abs(kalshi.threshold(m) - level) <= NEAR]
    for m in near:
        bk = get_json("kalshi", config.KALSHI_API + f"/markets/{m['ticker']}/orderbook",
                      rate=RATE, cache=False) or {}
        rows.append({"ts": ts, "venue": "kalshi", "ticker": m["ticker"], "strike": kalshi.threshold(m),
                     "listed_at": listed_at, **summary_fields(m), "fetched": stamp(),
                     "book": trim_kalshi_book(bk.get("orderbook_fp") or bk.get("orderbook"))})
    return rows, level


def kalshi_ranges(d, ts, listed=None):
    """Top of book (price and size) for every KXINX range bracket from one response, so the
    whole bundle is priced at a single moment. Keeps Kalshi's own strike wording."""
    ms, timing = listed or kalshi_list(config.KALSHI_RANGE, d)
    fetched = timing.get("recv") or stamp()
    out = []
    for m in ms:
        br = kalshi.bracket(m)
        if br is None:
            continue
        out.append({"ts": ts, "venue": "kalshi_range", "ticker": m.get("ticker"), "fetched": fetched,
                    "strike_type": m.get("strike_type"), "floor_strike": m.get("floor_strike"),
                    "cap_strike": m.get("cap_strike"), "lo": br[0], "hi": br[1], **summary_fields(m)})
    return out


def poly_trades(d, ts, limit=500):
    """Polymarket's latest fills with their own timestamps (public trade history), for checking
    the clock of Polymarket's price history against what actually traded."""
    m = polymarket.find_market(d)
    if not m or not m.get("condition_id"):
        return []
    timing = {}
    # GET data-api.polymarket.com/v2/trades?condition=<id>: public, newest first, {data, pagination}
    # (the older /trades?market= address now answers 410 Gone)
    j = get_json("polymarket", config.POLY_DATA + "/v2/trades", {"condition": m["condition_id"], "limit": limit},
                 rate=10, cache=False, timing=timing)
    items = j.get("data") if isinstance(j, dict) else (j if isinstance(j, list) else None)
    keep = ("timestamp", "price", "size", "side", "outcome", "outcome_index", "token_id", "transaction_hash")
    trades = [{k: t.get(k) for k in keep if k in t} for t in items] if isinstance(items, list) else None
    return [{"ts": ts, "venue": "polymarket_trades", **timing, "trades": trades,
             "raw_keys": sorted(items[0].keys()) if isinstance(items, list) and items and isinstance(items[0], dict) else None}]


def poly_book(d, ts, phase):
    """Polymarket 'Up' book. Read once before and once after the Kalshi books: if it didn't
    change, its quote was standing the whole time the Kalshi books were read."""
    m = polymarket.find_market(d)
    if not m:
        return []
    b = get_json("polymarket", config.POLY_CLOB + "/book", {"token_id": m["up_token"]}, rate=10, cache=False) or {}
    return [{"ts": ts, "venue": "polymarket", "phase": phase, "slug": m["slug"], "fee_rate": m.get("fee_rate"),
             "fetched": stamp(), "bids": trim_levels(b.get("bids"), best_high=True),
             "asks": trim_levels(b.get("asks"), best_high=False),
             "book_time": b.get("timestamp"), "last_trade": b.get("last_trade_price")}]


def yahoo_spx(d, ts, level):
    """Same-day SPXW options from Yahoo, near the money (delayed quotes, no key)."""
    try:
        import yfinance as yf
        t = yf.Ticker("^SPX")
        exp = d.isoformat()
        if exp not in t.options:   # (both SPX and SPXW can list; analysis keeps only SPXW, which settles on the close)
            return [{"ts": ts, "venue": "yahoo_spx", "error": f"no {exp} expiry listed"}]
        ch = t.option_chain(exp)
        out = []
        for right, df in (("C", ch.calls), ("P", ch.puts)):
            if level:
                df = df[(df["strike"] - level).abs() <= NEAR + 20]
            for r in df.itertuples(index=False):
                out.append({"ts": ts, "venue": "yahoo_spx", "right": right, "strike": float(r.strike),
                            "bid": float(r.bid), "ask": float(r.ask), "last": float(r.lastPrice),
                            "last_trade_time": str(r.lastTradeDate), "volume": float(r.volume or 0),
                            "contract": r.contractSymbol, "fetched": stamp()})
        return out
    except Exception as e:
        return [{"ts": ts, "venue": "yahoo_spx", "error": f"{type(e).__name__}: {e}"}]


def snapshot(t=None, lists=None):
    t = t or now_et()
    d = t.date()
    ts = datetime.now(timezone.utc).isoformat(timespec="seconds")
    rows = poly_book(d, ts, "before")
    lists = lists or kalshi_lists(d)
    krows, level = kalshi_books(d, ts, lists["above"])
    rows += krows
    rows += poly_book(d, ts, "after")
    rows += kalshi_ranges(d, ts, lists["ranges"])
    rows += poly_trades(d, ts)
    if os.environ.get("SAMEBET_RECORD_OPTIONS", "yahoo") == "yahoo":
        rows += yahoo_spx(d, ts, level)
    folder = os.path.join(LIVE, d.isoformat())
    os.makedirs(folder, exist_ok=True)
    with gzip.open(os.path.join(folder, "snapshots.jsonl.gz"), "at") as f:   # each append is a valid gzip member
        for r in rows:
            f.write(json.dumps(r, default=str) + "\n")
    counts = {}
    for r in rows:
        counts[r["venue"]] = counts.get(r["venue"], 0) + 1
    print(f"{t:%Y-%m-%d %H:%M} ET  coin-flip level {level and round(level, 1)}  {counts}", flush=True)
    return rows


FAST_SEC = int(os.environ.get("SAMEBET_FAST_SEC", 10))
EARLY_MIN = 75    # a run started up to this many minutes before the open waits for it
FAST_LEVELS = 3   # Polymarket levels kept per side in the fast file


class FastState:
    """What the fast file already holds today, so only changes are written."""
    def __init__(self):
        self.top, self.meta, self.cycle = {}, set(), 0
        self.tickers = {}          # series -> tickers in the last complete list
        # one id per recorder run (the morning and afternoon jobs are separate runs): a reader
        # must not carry one run's quotes into the next
        self.run = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%f")


def _top(m):
    f = summary_fields(m)
    return [f["yes_bid"], f["yes_ask"], f["yes_bid_size"], f["yes_ask_size"]]


def poly_top(d, phase):
    m = polymarket.find_market(d)
    if not m:
        return None
    timing = {}
    b = get_json("polymarket", config.POLY_CLOB + "/book", {"token_id": m["up_token"]}, rate=10,
                 cache=False, timing=timing) or {}
    lv = lambda side, high: [[x.get("price"), x.get("size")] for x in trim_levels(b.get(side), high)[:FAST_LEVELS]] \
        if isinstance(b.get(side), list) else None
    return {"kind": "poly", "phase": phase, **timing, "book_time": b.get("timestamp"),
            "fee_rate": m.get("fee_rate"), "bids": lv("bids", True), "asks": lv("asks", False),
            "last_trade": b.get("last_trade_price")}


def fast_cycle(d, state, write=True):
    """One fast read: Polymarket, both Kalshi lists back to back, Polymarket again.
    Every row carries the cycle number. A Kalshi list that failed is written as ok: false (its
    quotes must not be used this cycle); tickers missing from a good list are written as removed.
    Returns (rows written, the two Kalshi lists) so a full snapshot can reuse the lists."""
    state.cycle += 1
    cyc = state.cycle
    rows = []
    before = poly_top(d, "before")
    lists = kalshi_lists(d)
    after = poly_top(d, "after")
    if before:
        rows.append({**before, "run": state.run, "cycle": cyc})
    for key, series in (("above", config.KALSHI_ABOVE), ("ranges", config.KALSHI_RANGE)):
        ms, timing = lists[key]
        if timing.get("status") != 200:
            rows.append({"kind": "kalshi", "series": series, "run": state.run, "cycle": cyc, "ok": False, **timing})
            lists[key] = ([], timing)
            continue
        changes = []
        full = series not in state.tickers       # first good list of this run: every ticker is written
        returned = {m.get("ticker") for m in ms}
        removed = sorted(state.tickers.get(series, set()) - returned)
        for t in removed:
            state.top.pop(t, None)
        state.tickers[series] = returned
        for m in ms:
            t = m.get("ticker")
            if t not in state.meta:
                state.meta.add(t)
                rows.append({"kind": "meta", "ticker": t, "series": series, "strike_type": m.get("strike_type"),
                             "floor_strike": m.get("floor_strike"), "cap_strike": m.get("cap_strike")})
            top = _top(m)
            if state.top.get(t) != top:
                state.top[t] = top
                changes.append([t] + top)
        rows.append({"kind": "kalshi", "series": series, "run": state.run, "cycle": cyc, "ok": True, **timing,
                     "n": len(ms), "full": full, "changes": changes, "removed": removed})
    if after:
        rows.append({**after, "run": state.run, "cycle": cyc})
    if write and rows:
        folder = os.path.join(LIVE, d.isoformat())
        os.makedirs(folder, exist_ok=True)
        with gzip.open(os.path.join(folder, "fast.jsonl.gz"), "at") as f:
            for r in rows:
                f.write(json.dumps(r, default=str) + "\n")
    return rows, lists


def record(until_et, every_min, clock=now_et, sleep=time.sleep, fast_sec=None):
    """Fast reads every fast_sec seconds; a full snapshot at every every_min-minute mark."""
    fast_sec = fast_sec or FAST_SEC
    d = clock().date()
    start, end = session_et(d)
    stop = min(end, until_et)
    state, last_full, n, n_fast = FastState(), None, 0, 0
    grace = timedelta(seconds=fast_sec)       # the read that wakes just after the close still counts
    while True:
        t = clock()
        if t > stop + grace:
            break
        if t >= start:
            lists = None
            try:
                _, lists = fast_cycle(d, state)
                n_fast += 1
            except Exception as e:
                print(f"{t:%H:%M:%S} fast read failed: {type(e).__name__}: {e}", flush=True)
            mark = t.replace(second=0, microsecond=0, minute=t.minute - t.minute % every_min)
            if mark != last_full:
                last_full = mark
                try:
                    snapshot(t, lists)
                    n += 1
                except Exception as e:      # one bad snapshot shouldn't end the day
                    print(f"{t:%H:%M} snapshot failed: {type(e).__name__}: {e}", flush=True)
        now = clock().timestamp()
        sleep(fast_sec - (now % fast_sec) + 0.5)   # wake just after the next fast mark
    print(f"fast reads: {n_fast}", flush=True)
    return n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true", help="one snapshot now, then exit")
    ap.add_argument("--auto", action="store_true", help="record if the market is open or about to open")
    ap.add_argument("--until", default="16:05", help="stop at this New York time (HH:MM)")
    ap.add_argument("--every", type=int, default=config.BLOCK_MIN, help="minutes between snapshots")
    a = ap.parse_args()
    t = now_et()
    if a.once:
        _, lists = fast_cycle(t.date(), FastState())
        snapshot(t, lists)
        return
    hh, mm = map(int, a.until.split(":"))
    until = t.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if a.auto:
        if not timegrid.is_trading_day(t.date()):
            print(f"{t:%Y-%m-%d} is not a trading day; nothing to record.")
            return
        start, end = session_et(t.date())
        if not (start - timedelta(minutes=EARLY_MIN) <= t <= min(end, until)):
            print("Market not open now; taking one test read and snapshot.")
            _, lists = fast_cycle(t.date(), FastState())
            snapshot(t, lists)
            return
    n = record(until, a.every)
    print(f"done: {n} snapshots")


if __name__ == "__main__":
    main()
