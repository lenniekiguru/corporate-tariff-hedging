"""
Turn the live snapshots (samebet/live/<date>/snapshots.jsonl.gz) into results, using only
prices and sizes someone could actually have traded at that moment.

    python -m samebet.live_analysis            # every recorded day
    python -m samebet.live_analysis 2026-11-25 # one day

A trade counts as "executable" only when every leg shows at least one contract at the quoted
price AND the quotes were standing at the same time:
  1. Cross-venue: Kalshi "K or above" against Polymarket "Up or Down" (same close). Polymarket's
     book is read just before and just after the Kalshi books; the pair counts only if the
     Polymarket best bid and ask didn't change in between and the book's own clock is current.
     Strikes within config.CROSS_GUARD_POINTS of the previous close are skipped.
  2. Bundles: Kalshi KXINX range brackets, all priced from ONE market-list response. YES on
     every bracket pays $1 if the brackets cover every close exactly once. NO on any set of
     non-overlapping brackets pays at least (set size - 1), so it's free money when their YES
     bids add up to more than $1 plus fees; brackets with no bid are left out.
  3. Options (INDICATIVE): Kalshi against SPXW call/put spreads from Yahoo. Yahoo quotes are
     delayed and show no sizes, so these can never be called executable. The delay is measured
     in minutes from the data; option snapshots are matched to the Kalshi snapshot that many
     minutes earlier, and only when the options-implied level is within LEVEL_TOL points of
     Kalshi's. The Kalshi leg must show at least KALSHI_HEDGE_SIZE contracts (one 5-point SPXW
     spread pays up to $500).
Only rows fetched while the market was open are used. Writes samebet/output/live/<date>.csv
(one row per snapshot) and live_summary.json.
"""
import gzip, json, math, os, sys
from datetime import date

import numpy as np
import pandas as pd

from . import config, timegrid, kalshi
from .pricing import (Chain, kalshi_fee, poly_fee, option_fee_per_dollar, options_arbitrage, bundle,
                      kalshi_median)

LIVE = os.path.join(config.HERE, "live")
OUT = os.path.join(config.OUT, "live")
MAX_LAG_MIN = 30       # minutes searched for the Yahoo delay
MIN_LAG_OBS = 12       # 5-minute changes needed before the delay is trusted
LEVEL_TOL = 5.0        # points: option quotes count only when their implied level matches Kalshi's
POLY_CLOCK_TOL = 60.0  # seconds: Polymarket's book timestamp must be this close to when we read it


def load(day: str) -> list[dict]:
    path = os.path.join(LIVE, day, "snapshots.jsonl.gz")
    with gzip.open(path, "rt") as f:
        return [json.loads(line) for line in f if line.strip()]


def _num(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(v) else v


def _levels(levels, cents: bool):
    """[(price_in_dollars, size)] from [[p, s], ...] or [{'price', 'size'}, ...]."""
    out = []
    for l in levels or []:
        p, sz = (l.get("price"), l.get("size")) if isinstance(l, dict) else (l[0], l[1])
        p, sz = _num(p), _num(sz)
        if p is None or sz is None:
            continue
        out.append((p / 100 if cents else p, sz))
    return out


def kalshi_book_quote(r):
    """Best YES bid and YES ask (= 1 - best NO bid) with sizes, from the recorded order book.
    Units come from the field name: 'yes_dollars' is dollars, 'yes' is integer cents."""
    book = r.get("book") or {}
    yes = no = []
    for k, v in book.items():
        cents = not k.endswith("_dollars")
        if k.startswith("yes"):
            yes = _levels(v, cents)
        elif k.startswith("no"):
            no = _levels(v, cents)
    bid = bsz = ask = asz = None
    if yes:
        bid, bsz = max(yes, key=lambda x: x[0])
    if no:
        nb, asz = max(no, key=lambda x: x[0])
        ask = round(1 - nb, 6)
    return {"strike": r["strike"], "bid": bid, "bid_size": bsz, "ask": ask, "ask_size": asz}


def poly_quote(r):
    bids = _levels(r.get("bids"), cents=False)
    asks = _levels(r.get("asks"), cents=False)
    b = max(bids, key=lambda x: x[0]) if bids else (None, None)
    a = min(asks, key=lambda x: x[0]) if asks else (None, None)
    return {"bid": b[0], "bid_size": b[1], "ask": a[0], "ask_size": a[1]}


def poly_clock_ok(r):
    bt, fetched = _num(r.get("book_time")), r.get("fetched")
    if bt is None or not fetched:
        return False
    return abs(pd.Timestamp(fetched).timestamp() - bt / 1000) <= POLY_CLOCK_TOL


def poly_standing(before, after):
    """The Polymarket quote if it stood the whole time the Kalshi books were read, else None.
    Sizes are the smaller of the two reads."""
    if before is None or after is None or not (poly_clock_ok(before) and poly_clock_ok(after)):
        return None
    a, b = poly_quote(before), poly_quote(after)
    if a["bid"] != b["bid"] or a["ask"] != b["ask"]:
        return None
    return {"bid": a["bid"], "ask": a["ask"],
            "bid_size": min(a["bid_size"] or 0, b["bid_size"] or 0) if a["bid"] is not None else None,
            "ask_size": min(a["ask_size"] or 0, b["ask_size"] or 0) if a["ask"] is not None else None}


def previous_close(day: str):
    d = date.fromisoformat(day)
    prev = timegrid.previous_trading_day(d).isoformat()
    try:
        s = json.load(open(os.path.join(config.OUT, "summary.json")))
        # a stored value can be null (e.g. a half day added before it settled): fall through
        v = (s.get("official_close") or {}).get(prev)
        if v is None:
            v = (s.get("previous_close") or {}).get(day)
        if v is not None:
            return float(v)
    except (OSError, ValueError):
        pass
    try:   # needs network
        for m in kalshi.event_markets(config.KALSHI_ABOVE, date.fromisoformat(prev)):
            v = kalshi.settled_value(m)
            if v:
                return v
    except Exception:
        pass
    return None


def cross_venue_exec(kq, pq, prev_close, mult, poly_rate):
    """Best no-risk pair at quoted prices with at least 1 contract on both legs.
    Returns dict(net per contract, contracts, dollars, trade) or None."""
    best = None
    for q in kq:
        k = q["strike"]
        if abs(k - prev_close) < config.CROSS_GUARD_POINTS:
            continue
        if k <= prev_close and q["ask"] is not None and pq["bid"] is not None:
            size = math.floor(min(q["ask_size"] or 0, pq["bid_size"] or 0))
            if size < 1:
                continue
            down = 1 - pq["bid"]            # buying Down = selling Up at the Up bid
            cost = q["ask"] + kalshi_fee(q["ask"], size, mult) + down + poly_fee(down, poly_rate)
            trade = f"Kalshi YES {k:g} + Poly Down"
        elif k > prev_close and q["bid"] is not None and pq["ask"] is not None:
            size = math.floor(min(q["bid_size"] or 0, pq["ask_size"] or 0))
            if size < 1:
                continue
            no = 1 - q["bid"]
            cost = pq["ask"] + poly_fee(pq["ask"], poly_rate) + no + kalshi_fee(no, size, mult)
            trade = f"Poly Up + Kalshi NO {k:g}"
        else:
            continue
        cand = {"net": 1 - cost, "contracts": size, "dollars": (1 - cost) * size, "trade": trade}
        if best is None or cand["net"] > best["net"]:
            best = cand
    return best


def range_brackets(rows):
    """(first, last, yes_bid, yes_ask, bid_size, ask_size) per bracket, one per ticker."""
    seen, out = set(), []
    for r in rows:
        if r.get("ticker") in seen:
            continue
        seen.add(r.get("ticker"))
        if r.get("strike_type"):
            br = kalshi.bracket({"strike_type": r["strike_type"], "floor_strike": r.get("floor_strike"),
                                 "cap_strike": r.get("cap_strike")})
        else:
            br = (r["lo"], r["hi"])
        if br is None:
            continue
        b, a = _num(r.get("yes_bid")), _num(r.get("yes_ask"))
        out.append((br[0], br[1], b if b and b > 0 else None, a if a is not None and a < 1 else None,
                    _num(r.get("yes_bid_size")), _num(r.get("yes_ask_size"))))
    return out


def score_bundles(br, mult):
    """Bundle results with real sizes: the bundle size is the smallest size among its legs."""
    out = {}
    yes_size = min((s or 0) for *_, s in br) if br else 0
    with_bid = [x for x in br if x[2] is not None]
    no_size = min((x[4] or 0) for x in with_bid) if with_bid else 0
    kf_yes = lambda p: kalshi_fee(p, max(math.floor(yes_size), 1), mult)
    kf_no = lambda p: kalshi_fee(p, max(math.floor(no_size), 1), mult)
    res_yes = bundle([x[:4] for x in br], kf_yes)
    res_no = bundle([x[:4] for x in br], kf_no)
    if res_yes is None:
        return {"bundle_overlap": True}
    out["bundle_n"] = res_yes["n"]
    out["bundle_covers_every_close"] = res_yes["covers_every_close"]
    if "yes_net" in res_yes and yes_size >= 1:
        out["bundle_yes_net"], out["bundle_yes_contracts"] = res_yes["yes_net"], math.floor(yes_size)
    if res_no and "no_net" in res_no and no_size >= 1:
        out["bundle_no_net"], out["bundle_no_contracts"] = res_no["no_net"], math.floor(no_size)
        out["bundle_no_brackets"] = res_no["no_n"]
    return out


def yahoo_chain(rows):
    """SPXW only: PM-settled on the official close, like Kalshi. (SPX is AM-settled.)"""
    good = []
    for r in rows:
        if "error" in r or r.get("strike") is None or not str(r.get("contract", "")).startswith("SPXW"):
            continue
        b, a = _num(r.get("bid")), _num(r.get("ask"))
        b = b if b and b > 0 else None
        a = a if a and a > 0 else None
        mid = (b + a) / 2 if b is not None and a is not None else None
        good.append({"strike": r["strike"], "right": r["right"], "bid": b, "ask": a, "mid": mid})
    return Chain(good, scale=1.0, executable=True) if good else None


def measure_delay(grid_k: pd.Series, grid_y: pd.Series):
    """Minutes by which Yahoo's options-implied level trails Kalshi's coin-flip level: the shift
    with the highest correlation of 5-minute changes, on a regular 5-minute clock. Returns
    (None, None) when there aren't enough observations to trust it."""
    k, y = grid_k.diff(), grid_y.diff()
    best = (None, None)
    for lag in range(0, MAX_LAG_MIN + 1, config.BLOCK_MIN):
        ks = k.shift(lag // config.BLOCK_MIN)
        both = pd.concat([y, ks], axis=1).dropna()
        if len(both) < MIN_LAG_OBS:
            continue
        c = both.iloc[:, 0].corr(both.iloc[:, 1])
        if not math.isnan(c) and (best[1] is None or c > best[1]):
            best = (lag, c)
    return best


def analyze_day(day: str, mult=None):
    mult = mult if mult is not None else config.KALSHI_FEE_MULT_DEFAULT
    d = date.fromisoformat(day)
    t0, t1 = timegrid.session_utc(d)
    rows = [r for r in load(day) if t0 <= pd.Timestamp(r.get("fetched") or r["ts"]) <= t1]   # market hours only
    prev = previous_close(day)
    by = {}
    for r in rows:
        by.setdefault(r["ts"], []).append(r)
    recs = []
    for ts in sorted(by):
        rs = by[ts]
        krows = [r for r in rs if r["venue"] == "kalshi"]
        summ = [(r["strike"], _num(r.get("yes_bid")), _num(r.get("yes_ask"))) for r in krows]
        summ = [(k, b if b and b > 0 else None, a if a is not None and a < 1 else None) for k, b, a in summ]
        level = kalshi_median(summ)                       # from one market-list response
        kq = [kalshi_book_quote(r) for r in krows]
        rec = {"ts": ts, "grid": pd.Timestamp(ts).floor(f"{config.BLOCK_MIN}min"), "kalshi_level": level,
               "kalshi_strikes": len(kq),
               "kalshi_two_sided": sum(q["bid"] is not None and q["ask"] is not None for q in kq)}
        near = sorted(kq, key=lambda q: abs(q["strike"] - (level or q["strike"])))[:config.N_STRIKES]
        spreads = [q["ask"] - q["bid"] for q in near if q["bid"] is not None and q["ask"] is not None]
        rec["kalshi_spread_median"] = float(np.median(spreads)) if spreads else None

        pb = next((r for r in rs if r["venue"] == "polymarket" and r.get("phase") == "before"), None)
        pa = next((r for r in rs if r["venue"] == "polymarket" and r.get("phase") == "after"), None)
        if pb or pa:
            q0 = poly_quote(pb or pa)
            rec.update({f"poly_{k}": v for k, v in q0.items()})
            pq = poly_standing(pb, pa)
            rec["poly_standing"] = pq is not None
            if pq and prev is not None:
                cv = cross_venue_exec(kq, pq, prev, mult, (pb or pa).get("fee_rate"))
                if cv:
                    rec.update({f"cross_{k}": v for k, v in cv.items()})

        br = range_brackets([r for r in rs if r["venue"] == "kalshi_range"])
        if br:
            rec.update(score_bundles(br, mult))

        ch = yahoo_chain([r for r in rs if r["venue"] == "yahoo_spx"])
        rec["yahoo_forward"] = ch.forward() if ch else None
        rec["_kq"], rec["_chain"] = near, ch
        recs.append(rec)

    if not recs:
        return {"day": day, "snapshots": 0, "note": "no market-hours snapshots"}

    grid = pd.date_range(min(r["grid"] for r in recs), max(r["grid"] for r in recs), freq=f"{config.BLOCK_MIN}min")
    at = {r["grid"]: r for r in recs}
    gk = pd.Series([at[g]["kalshi_level"] if g in at else None for g in grid], index=grid, dtype=float)
    gy = pd.Series([at[g]["yahoo_forward"] if g in at else None for g in grid], index=grid, dtype=float)
    lag, corr = measure_delay(gk, gy)
    if lag is not None:
        hedge = lambda p: kalshi_fee(p, config.KALSHI_HEDGE_SIZE, mult)
        for rec in recs:
            ch, match = rec["_chain"], at.get(rec["grid"] - pd.Timedelta(minutes=lag))
            if ch is None or match is None:
                continue
            fwd, lvl = rec["yahoo_forward"], match["kalshi_level"]
            rec["options_level_gap"] = None if fwd is None or lvl is None else fwd - lvl
            if rec["options_level_gap"] is None or abs(rec["options_level_gap"]) > LEVEL_TOL:
                continue                 # quotes look stale against Kalshi: don't count this snapshot
            best = fair_gap = None
            for q in match["_kq"]:
                fb, ca, wf, wc = ch.bounds(q["strike"])
                if fb is not None and ca is not None and fb > ca:
                    rec["options_chain_crossed"] = True   # options contradict themselves: stale quotes
                    best = fair_gap = None
                    break
                # the Kalshi leg must be big enough to match one spread
                yes_ask = q["ask"] if (q["ask_size"] or 0) >= config.KALSHI_HEDGE_SIZE else None
                yes_bid = q["bid"] if (q["bid_size"] or 0) >= config.KALSHI_HEDGE_SIZE else None
                a = options_arbitrage(yes_bid, yes_ask, hedge, fb, ca,
                                      option_fee_per_dollar(wf) if wf else None,
                                      option_fee_per_dollar(wc) if wc else None)
                if a and (best is None or a[1] > best[1]):
                    best = a
                f = ch.fair(q["strike"])
                if f is not None and q["bid"] is not None and q["ask"] is not None:
                    g = (q["bid"] + q["ask"]) / 2 - f
                    fair_gap = g if fair_gap is None or abs(g) > abs(fair_gap) else fair_gap
            if best and not rec.get("options_chain_crossed"):
                rec["options_gross"], rec["options_net"], rec["options_trade"] = best
            rec["kalshi_minus_options_fair_max"] = fair_gap

    df = pd.DataFrame([{k: v for k, v in r.items() if not k.startswith("_") and k != "grid"} for r in recs])
    df.insert(1, "time_et", pd.to_datetime(df["ts"], utc=True).dt.tz_convert(timegrid.NY).dt.strftime("%H:%M"))
    os.makedirs(OUT, exist_ok=True)
    df.to_csv(os.path.join(OUT, f"{day}.csv"), index=False)

    def count(col, size_col=None):
        s = pd.to_numeric(df[col], errors="coerce").dropna() if col in df else pd.Series(dtype=float)
        out = {"executable_checked": int(len(s)), "profitable_after_fees": int((s > 0).sum()),
               "best_per_contract": None if s.empty else round(float(s.max()), 4)}
        if size_col and size_col in df and not s.empty:
            out["contracts_at_best"] = float(df.loc[s.idxmax(), size_col])
        return out

    opt = count("options_net")
    opt = {"indicative_checked": opt["executable_checked"], "positive_after_fees": opt["profitable_after_fees"],
           "best_per_dollar": opt["best_per_contract"]}
    return {"day": day, "snapshots": len(df), "previous_close": prev,
            "polymarket_standing_share": None if "poly_standing" not in df else round(float(df["poly_standing"].mean()), 3),
            "yahoo_delay_minutes": lag, "yahoo_delay_corr": None if corr is None else round(corr, 3),
            "kalshi_spread_median": float(pd.to_numeric(df["kalshi_spread_median"], errors="coerce").median()),
            "cross_venue": count("cross_net", "cross_contracts"),
            "bundle_all_yes": count("bundle_yes_net", "bundle_yes_contracts"),
            "bundle_no_set": count("bundle_no_net", "bundle_no_contracts"),
            "options_indicative": opt}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    days = argv or sorted(d for d in os.listdir(LIVE) if os.path.exists(os.path.join(LIVE, d, "snapshots.jsonl.gz")))
    out = {"note": "Executable = every leg showed at least 1 contract and the quotes stood at the same moment; "
                   "fees included. Options results are indicative (delayed Yahoo quotes, no sizes).",
           "days": [analyze_day(d) for d in days]}
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, "live_summary.json"), "w") as f:
        json.dump(out, f, indent=1, default=str)
    print(json.dumps(out, indent=1, default=str))


if __name__ == "__main__":
    main()
