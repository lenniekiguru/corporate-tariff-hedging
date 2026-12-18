"""
Run the basket optimizer (basket.py) on every 10-second read in samebet/live/<date>/fast.jsonl.gz.

    python -m samebet.basket_live              # every recorded day
    python -m samebet.basket_live 2026-11-25   # one day
    python -m samebet.basket_live 2026-11-25 --all-hours   # include reads outside market hours (testing)

For each read it rebuilds every Kalshi quote (thresholds and range brackets, from the two market
lists read back to back) and, when its best prices were the same just before and just after the
Kalshi reads, Polymarket's Up/Down. Then, with and without Polymarket:
  cheapest $1 basket before fees and with (linear) fees, and its legs
  most guaranteed dollars at the sizes shown, with the exact-fee replay status
  the range of odds that the close beats yesterday's close, consistent with every quote after fees
Writes samebet/output/live/<date>_basket.csv and adds a summary to basket_summary.json.
"""
import gzip, json, math, os, sys
from datetime import date

import pandas as pd

from . import config, kalshi, timegrid, basket as B
from .live_analysis import previous_close, poly_clock_ok

LIVE = os.path.join(config.HERE, "live")
OUT = os.path.join(config.OUT, "live")


def _f(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(v) else v


def cycles(day):
    """Yield (time, kalshi quotes usable this cycle {ticker: [bid, ask, bid_size, ask_size]}, meta,
    poly_before, poly_after) for each fast read. Rows carry a run id and cycle number; older rows
    without them are grouped by Polymarket's 'before' read. A Kalshi series whose list failed this
    cycle contributes no quotes this cycle; tickers a good list no longer returns are dropped.
    At the start of a recorder run (new run id, a cycle counter that goes back, or a list marked
    full) the series' book is cleared before its first good list, so no quote carries over from
    an earlier run."""
    path = os.path.join(LIVE, day, "fast.jsonl.gz")
    meta, top = {}, {}
    cur, legacy = None, 0
    last_run, last_cycle = None, None
    needs_full = set()          # series whose next good list must replace the whole book

    def finish(c):
        if c is None:
            return None
        ok = c["ok_series"]
        usable = {t: q for t, q in top.items() if meta.get(t, {}).get("series") in ok}
        return c["t"], usable, meta, c["before"], c["after"]

    with gzip.open(path, "rt") as f:
        for line in f:
            r = json.loads(line)
            k = r.get("kind")
            if k == "meta":
                meta[r["ticker"]] = r
                continue
            if "cycle" in r:
                run = r.get("run")
                if last_cycle is not None and (run != last_run or r["cycle"] < last_cycle):
                    needs_full = {config.KALSHI_ABOVE, config.KALSHI_RANGE}     # a new recorder run began
                last_run, last_cycle = run, r["cycle"]
                cid = (run, r["cycle"])
            else:
                if k == "poly" and r.get("phase") == "before":
                    legacy += 1
                cid = ("legacy", legacy)
            if cur is None or cur["id"] != cid:
                out = finish(cur)
                if out:
                    yield out
                cur = {"id": cid, "t": r.get("req"), "before": None, "after": None, "ok_series": set()}
            if k == "poly":
                cur[r["phase"]] = r
            elif k == "kalshi":
                if r.get("ok", True):
                    if r.get("full") or r["series"] in needs_full:
                        for t in [t for t in top if meta.get(t, {}).get("series") == r["series"]]:
                            del top[t]
                        needs_full.discard(r["series"])
                    for t in r.get("removed") or []:
                        top.pop(t, None)
                    for t, *q in r.get("changes") or []:
                        top[t] = q
                    cur["ok_series"].add(r["series"])
                cur["t"] = cur["t"] or r.get("req")
    out = finish(cur)
    if out:
        yield out


def best(levels, high):
    lv = [(float(p), float(s)) for p, s in (levels or []) if _f(p) is not None and _f(s) is not None]
    return max(lv, default=(None, None)) if high else min(lv, default=(None, None))


def poly_standing(before, after):
    if not before or not after or not (poly_clock_ok({**before, "fetched": before.get("recv")}) and
                                       poly_clock_ok({**after, "fetched": after.get("recv")})):
        return None
    b1, a1 = best(before.get("bids"), True), best(before.get("asks"), False)
    b2, a2 = best(after.get("bids"), True), best(after.get("asks"), False)
    if b1[0] != b2[0] or a1[0] != a2[0]:
        return None
    return {"bid": b1[0], "ask": a1[0], "bid_size": min(b1[1] or 0, b2[1] or 0) if b1[0] else None,
            "ask_size": min(a1[1] or 0, a2[1] or 0) if a1[0] else None, "fee_rate": before.get("fee_rate")}


def higher_event(prev_close):
    """The event 'the close is strictly above yesterday's close'. (Not Polymarket Up's payoff,
    which also pays half on a tie.)"""
    return B.digital(round(prev_close + 0.01, 2))


def kalshi_quotes(top, meta):
    out = []
    for t, (bid, ask, bsz, asz) in top.items():
        m = meta.get(t)
        if not m:
            continue
        if m["series"] == config.KALSHI_ABOVE:
            k = kalshi.threshold(m)
            if k is None:
                continue
            pay = B.digital(k)
        else:
            br = kalshi.bracket(m)
            if br is None:
                continue
            pay = B.range_(*br)
        out.append(B.Quote(t.split("-", 2)[-1] + ("" if m["series"] == config.KALSHI_ABOVE else " rng"), pay,
                           bid=bid if bid and bid > 0 else None, ask=ask if ask is not None and ask < 1 else None,
                           bid_size=bsz, ask_size=asz, venue="kalshi"))
    return out


def analyze(day, all_hours=False):
    d = date.fromisoformat(day)
    t0, t1 = timegrid.session_utc(d)
    prev = previous_close(day)
    higher = higher_event(prev) if prev else None
    rows, last_key, last = [], None, None
    for t, top, meta, pb, pa in cycles(day):
        ts = pd.Timestamp(t) if t else None
        if ts is None or (not all_hours and not (t0 <= ts <= t1)):
            continue
        pq = poly_standing(pb, pa) if prev else None
        key = json.dumps([sorted(top.items()), pq], default=str)
        if key == last_key:                 # nothing changed since the last read: same answers
            rows.append({**last, "ts": t})
            continue
        kq = kalshi_quotes(top, meta)
        rec = {"ts": t, "kalshi_contracts": len(kq), "poly_standing": pq is not None}
        variants = {"kalshi": kq}
        if pq:
            variants["all"] = kq + [B.Quote("Poly Up", B.poly_up(prev), bid=pq["bid"], ask=pq["ask"],
                                            bid_size=pq["bid_size"], ask_size=pq["ask_size"],
                                            venue="poly", fee_rate=pq["fee_rate"])]
        for name, qs in variants.items():
            legs = B.legs_from_quotes(qs)
            c0 = B.cheapest_basket(legs, fees=False)
            c1 = B.cheapest_basket(legs, fees=True)
            md = B.most_dollars(legs)
            rec[f"{name}_cheapest"] = c0["cost"] if c0 else None
            rec[f"{name}_cheapest_with_fees"] = c1["cost"] if c1 else None
            rec[f"{name}_cheapest_legs"] = json.dumps({k: round(v, 3) for k, v in c0["quantities"].items()}) if c0 else None
            rec[f"{name}_dollars"] = md["net_dollars"]
            rec[f"{name}_status"] = md["status"]
            rec[f"{name}_contracts"] = json.dumps(md["contracts"]) if md["contracts"] else None
            if higher is not None:
                rng = B.odds_range(qs, higher, fees=True)
                rec[f"{name}_higher_odds_low"], rec[f"{name}_higher_odds_high"] = rng if rng else (None, None)
                rec[f"{name}_quotes_contradict"] = rng is None
        rows.append(rec)
        last_key, last = key, rec
    df = pd.DataFrame(rows)
    os.makedirs(OUT, exist_ok=True)
    if df.empty:
        return {"day": day, "reads": 0}
    df.insert(1, "time_et", pd.to_datetime(df["ts"], utc=True).dt.tz_convert(timegrid.NY).dt.strftime("%H:%M:%S"))
    df.to_csv(os.path.join(OUT, f"{day}_basket.csv"), index=False)
    out = {"day": day, "reads": len(df), "previous_close": prev,
           "polymarket_standing_share": round(float(df["poly_standing"].mean()), 3)}
    for name in ("kalshi", "all"):
        col = f"{name}_cheapest"
        if col not in df:
            continue
        c = pd.to_numeric(df[col], errors="coerce")
        cf = pd.to_numeric(df[f"{name}_cheapest_with_fees"], errors="coerce")
        status = df[f"{name}_status"].value_counts().to_dict()
        i = c.idxmin() if c.notna().any() else None
        out[name] = {
            "reads": int(c.notna().sum()),
            "cheapest_ever_before_fees": None if i is None else round(float(c.min()), 4),
            "cheapest_ever_at_et": None if i is None else df.loc[i, "time_et"],
            "cheapest_ever_legs": None if i is None else json.loads(df.loc[i, f"{name}_cheapest_legs"]),
            "median_cheapest_before_fees": None if c.isna().all() else round(float(c.median()), 4),
            "reads_under_1_before_fees": int((c < 1 - 1e-9).sum()),
            "reads_under_1_with_fees": int((cf < 1 - 1e-9).sum()),
            "status_counts": {k: int(v) for k, v in status.items()},
            "best_verified_dollars": round(float(pd.to_numeric(df[f"{name}_dollars"]).max()), 4),
            "reads_where_quotes_contradict": int(df.get(f"{name}_quotes_contradict", pd.Series(dtype=bool)).fillna(False).sum()),
        }
        if f"{name}_higher_odds_low" in df:
            w = pd.to_numeric(df[f"{name}_higher_odds_high"]) - pd.to_numeric(df[f"{name}_higher_odds_low"])
            out[name]["median_higher_odds_band"] = None if w.isna().all() else round(float(w.median()), 4)
    if "all_higher_odds_low" in df:
        # how much adding Polymarket narrows the band, measured within each paired read
        wk = pd.to_numeric(df["kalshi_higher_odds_high"]) - pd.to_numeric(df["kalshi_higher_odds_low"])
        wa = pd.to_numeric(df["all_higher_odds_high"]) - pd.to_numeric(df["all_higher_odds_low"])
        diff = (wk - wa).dropna()
        out["polymarket_narrows_band"] = {"paired_reads": int(len(diff)),
                                          "median_points": None if diff.empty else round(float(diff.median()) * 100, 2)}
    return out


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    all_hours = "--all-hours" in argv
    days = [a for a in argv if not a.startswith("--")] or sorted(
        d for d in os.listdir(LIVE) if os.path.exists(os.path.join(LIVE, d, "fast.jsonl.gz")))
    res = {"note": "Cheapest basket = least you could pay for contracts that pay at least $1 at every close. "
                   "Dollars = most guaranteed profit in whole contracts at the sizes shown, exact fees replayed.",
           "days": [analyze(d, all_hours) for d in days]}
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, "basket_summary.json"), "w") as f:
        json.dump(res, f, indent=1, default=str)
    print(json.dumps(res, indent=1, default=str))


if __name__ == "__main__":
    main()
