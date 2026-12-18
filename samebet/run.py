"""
Same Bet, Two Prices: one command that downloads real data and writes every result table.

    python -m samebet.run

Steps
 1. Find the last N completed trading days and each day's official S&P 500 close (from
    Kalshi's settled markets) plus the close the day before.
 2. Kalshi KXINXU ("S&P at or above K at 4pm"): 1-minute quotes, cut to 5-minute blocks.
    Keep the N_STRIKES strikes nearest the level Kalshi priced as a coin flip at 9:35.
 3. Kalshi KXINX (range brackets): every bracket, for the all-YES / all-NO bundle test.
 4. Polymarket "SPX Up or Down": used only if its rules settle on the official S&P close.
 5. Same-day options from the configured provider (or none).
 6. Per block and strike: options fair odds, guaranteed-profit tests after fees, the
    overpay a regular buyer faces, cross-venue tests, bundle tests, lead-lag, accuracy.

Everything lands in samebet/output/. Raw API responses are kept in samebet/raw/.
"""
import json, math, os, sys, traceback
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from . import config, kalshi, options, polymarket, pricing, timegrid
from .net import LOG

NY = timegrid.NY
notes = []
POOLS = {}          # day -> Kalshi "or above" markets downloaded
POLY_TOKENS = {}    # day -> Polymarket "Up" token id


def say(*a):
    print(*a, flush=True)


def et(ts):
    return pd.Timestamp(ts).tz_convert(NY).strftime("%H:%M")


# ---------------------------------------------------------------- 1. days and closes -------
def official_close(series, d):
    vals = {kalshi.settled_value(m) for m in kalshi.event_markets(series, d)}
    vals.discard(None)
    if len(vals) > 1:
        notes.append(f"{d}: Kalshi markets disagree on the settled value {sorted(vals)}; using the median")
    return float(np.median(sorted(vals))) if vals else None


# ---------------------------------------------------------------- 2. Kalshi ladder ---------
def kalshi_ladder(d, prev_close, mult, close=None):
    ms = [m for m in kalshi.event_markets(config.KALSHI_ABOVE, d) if kalshi.threshold(m) is not None]
    if not ms:
        notes.append(f"{d}: no Kalshi {config.KALSHI_ABOVE} markets found")
        return None, None, None
    # Strikes from POOL_POINTS below the lower of (yesterday's close, today's close) to POOL_POINTS
    # above the higher, so a big move (Nov 23: +327 points) doesn't leave the day's level outside.
    anchors = [x for x in (prev_close, close) if x] or [float(np.median([kalshi.threshold(m) for m in ms]))]
    lo, hi = min(anchors) - config.POOL_POINTS, max(anchors) + config.POOL_POINTS
    pool = [m for m in ms if lo <= kalshi.threshold(m) <= hi]
    POOLS[d] = pool
    ends = timegrid.blocks(d)
    frames = []
    for m in pool:
        b = kalshi.to_blocks(kalshi.candles(config.KALSHI_ABOVE, m, d), ends)
        b["strike"] = kalshi.threshold(m)
        b["ticker"] = m["ticker"]
        b["result"] = m.get("result")
        frames.append(b)
    q = pd.concat(frames, ignore_index=True)
    q["day"] = d
    q["mid"] = (q["bid"] + q["ask"]) / 2
    # The level Kalshi treats as a coin flip, block by block; the N strikes nearest it are analyzed.
    levels = {}
    for t, g in q.groupby("block_end"):
        levels[t] = pricing.kalshi_median(list(g[["strike", "bid", "ask"]].itertuples(index=False, name=None)))
    lv = pd.Series(levels).sort_index().ffill().bfill()
    if lv.isna().all():
        lv[:] = center
        notes.append(f"{d}: Kalshi ladder never crossed 50%; centered strikes on yesterday's close")
    q["level"] = q["block_end"].map(lv)
    q["dist"] = (q["strike"] - q["level"]).abs()
    q["rank"] = q.groupby("block_end")["dist"].rank(method="first")
    q["selected"] = q["rank"] <= config.N_STRIKES
    strikes = sorted(q.loc[q["selected"], "strike"].unique())
    say(f"  {len(pool)} strikes downloaded; {len(strikes)} distinct strikes selected across the day")
    return q.drop(columns=["dist", "rank"]), strikes, float(lv.iloc[0])


# ---------------------------------------------------------------- 3. Kalshi ranges ---------
def kalshi_ranges(d):
    ms = [m for m in kalshi.event_markets(config.KALSHI_RANGE, d) if kalshi.bracket(m) is not None]
    if not ms:
        return None
    ends = timegrid.blocks(d)
    frames = []
    for m in ms:
        b = kalshi.to_blocks(kalshi.candles(config.KALSHI_RANGE, m, d), ends)
        lo, hi = kalshi.bracket(m)
        b["lo"], b["hi"], b["ticker"], b["result"] = lo, hi, m["ticker"], m.get("result")
        frames.append(b)
    q = pd.concat(frames, ignore_index=True)
    q["day"] = d
    return q


# ---------------------------------------------------------------- main ---------------------
def main():
    os.makedirs(config.OUT, exist_ok=True)
    started = datetime.now(timezone.utc)
    days = timegrid.last_trading_days(config.N_DAYS)
    say("trading days:", [str(d) for d in days])

    mult_above = kalshi.fee_multiplier(config.KALSHI_ABOVE)
    mult_range = kalshi.fee_multiplier(config.KALSHI_RANGE)
    kfee1 = lambda p: pricing.kalshi_fee(p, 1, mult_above)
    kfee_hedge = lambda p: pricing.kalshi_fee(p, config.KALSHI_HEDGE_SIZE, mult_above)
    kfee_range = lambda p: pricing.kalshi_fee(p, 1, mult_range)

    closes, prev_closes = {}, {}
    for d in days:
        closes[d] = official_close(config.KALSHI_ABOVE, d)
        prev_closes[d] = official_close(config.KALSHI_ABOVE, timegrid.previous_trading_day(d))
    say("official closes:", {str(k): v for k, v in closes.items()})

    # Kalshi ladder and ranges
    ladders, strikes_by_day, level0 = [], {}, {}
    ranges = []
    for d in days:
        say(f"Kalshi {d} ...")
        q, ks, lv = kalshi_ladder(d, prev_closes[d], mult_above, closes.get(d))
        if q is not None:
            ladders.append(q)
            strikes_by_day[d], level0[d] = ks, lv
        r = kalshi_ranges(d)
        if r is not None:
            ranges.append(r)
    if not ladders:
        say("No Kalshi data came back. See samebet/output/run_log.csv for the HTTP statuses.")
        write_log(started, days, "none", None)
        sys.exit(1)
    lad = pd.concat(ladders, ignore_index=True)
    rng = pd.concat(ranges, ignore_index=True) if ranges else pd.DataFrame()

    # Polymarket
    poly_rows, poly_meta = [], {}
    for d in days:
        m = polymarket.find_market(d)
        if not m:
            notes.append(f"{d}: no matching Polymarket S&P close market")
            continue
        poly_meta[str(d)] = {k: v for k, v in m.items() if k != "up_token"}
        POLY_TOKENS[str(d)] = m["up_token"]
        hist = polymarket.price_history(m["up_token"], d)
        b = polymarket.to_blocks(hist, timegrid.blocks(d), config.POLY_SHIFT_INTERVALS * config.BLOCK_MIN)
        raw = polymarket.to_blocks(hist, timegrid.blocks(d), 0)
        b["price_unshifted"] = raw["price"].values
        b["day"] = d
        poly_rows.append(b)
    poly = pd.concat(poly_rows, ignore_index=True) if poly_rows else pd.DataFrame()
    say("Polymarket days matched:", list(poly_meta))
    minute = venue_minutes(days, prev_closes, poly_meta) if poly_meta else pd.DataFrame()

    # Options
    provider = options.choose_provider()
    say("options provider:", provider)
    plan = {d: strikes_by_day[d] + ([prev_closes[d]] if prev_closes.get(d) else []) for d in strikes_by_day}
    opt, opt_cost = pd.DataFrame(), None
    try:
        if provider == "databento":
            opt_cost = options.databento_cost(plan)
            say(f"Databento estimated cost: ${opt_cost:.2f}")
            if opt_cost > config.DATABENTO_MAX_COST:
                notes.append(f"Databento would cost ${opt_cost:.2f}, above the ${config.DATABENTO_MAX_COST:.2f} cap; skipped options")
                provider = "none"
            else:
                opt = options.databento_fetch(plan)
        elif provider == "alpaca":
            opt = options.alpaca_fetch(plan, prev_closes)
    except Exception as e:
        notes.append(f"options download failed ({provider}): {type(e).__name__}: {e}")
        traceback.print_exc()
        provider = provider + " (failed)"
    if not opt.empty:
        parts = []
        for d, g in opt.groupby("day"):
            b = options.to_blocks(g.drop(columns="day"), timegrid.blocks(d))
            b["day"] = d
            parts.append(b)
        opt = pd.concat(parts, ignore_index=True)
        opt.to_csv(os.path.join(config.OUT, "options_blocks.csv"), index=False)
    executable_opts = provider.startswith("databento")

    # ---------------------------------------------------------- per-block analysis --------
    rows, poly_out, xv_out, level_rows = [], [], [], []
    for (d, t), g in lad.groupby(["day", "block_end"]):
        chain = None
        if not opt.empty:
            og = opt[(opt["day"] == d) & (opt["block_end"] == t)]
            if not og.empty:
                chain = pricing.Chain(og.to_dict("records"), scale=float(og["scale"].iloc[0]),
                                      executable=executable_opts)
        quotes = list(g[["strike", "bid", "ask"]].itertuples(index=False, name=None))   # every strike downloaded
        fwd = chain.forward() if chain else None
        kmed = pricing.kalshi_median(quotes)
        level_rows.append({"day": d, "block_end": t, "time_et": et(t), "options_level": fwd, "kalshi_coinflip": kmed,
                           "n_two_sided": int(g.dropna(subset=["bid", "ask"]).shape[0])})
        for r in g[g["selected"]].itertuples(index=False):                           # the N nearest strikes
            row = {"day": d, "block_end": t, "time_et": et(t), "strike": r.strike, "ticker": r.ticker,
                   "result": r.result, "bid": r.bid, "ask": r.ask, "mid": r.mid, "volume": r.volume,
                   "fee_1": kfee1(r.ask) if r.ask is not None else None}
            if chain:
                fair = chain.fair(r.strike)
                fb, ca, wf, wc = chain.bounds(r.strike)
                row.update({"fair": fair, "floor_bid": fb, "ceiling_ask": ca})
                if fair is not None:
                    if r.ask is not None and not pd.isna(r.ask):
                        row["overpay_yes"] = r.ask + kfee1(r.ask) - fair
                    if r.bid is not None and not pd.isna(r.bid):
                        row["overpay_no"] = (1 - r.bid) + kfee1(1 - r.bid) - (1 - fair)
                    if r.mid is not None and not pd.isna(r.mid):
                        row["gap_mid"] = r.mid - fair
                if executable_opts and (wf or wc):
                    bid = None if pd.isna(r.bid) else r.bid
                    ask = None if pd.isna(r.ask) else r.ask
                    res = pricing.options_arbitrage(bid, ask, kfee_hedge, fb, ca,
                                                    pricing.option_fee_per_dollar(wf) if wf else None,
                                                    pricing.option_fee_per_dollar(wc) if wc else None)
                    if res:
                        row["arb_gross"], row["arb_net"], row["arb_side"] = res
                    row["legs_ok"] = chain.leg_sizes_ok(r.strike)
            rows.append(row)

        # Polymarket at the same block
        if not poly.empty and prev_closes.get(d):
            pg = poly[(poly["day"] == d) & (poly["block_end"] == t)]
            price = None if pg.empty or pd.isna(pg["price"].iloc[0]) else float(pg["price"].iloc[0])
            price_raw = None if pg.empty or pd.isna(pg["price_unshifted"].iloc[0]) else float(pg["price_unshifted"].iloc[0])
            c = round(prev_closes[d] + 0.01, 2)                   # Up = close above yesterday's close
            prate = (poly_meta.get(str(d)) or {}).get("fee_rate")
            k_fair = kalshi_fair(quotes, c)
            o_fair = chain.fair(c) if chain else None
            prow = {"day": d, "block_end": t, "time_et": et(t), "threshold": c, "poly_up": price,
                    "poly_up_unshifted": price_raw,
                    "kalshi_implied": k_fair, "options_fair": o_fair}
            if price is not None:
                prow["poly_fee"] = pricing.poly_fee(price, prate)
                if o_fair is not None:
                    prow["overpay_up"] = price + pricing.poly_fee(price, prate) - o_fair
                if k_fair is not None:
                    prow["poly_minus_kalshi"] = price - k_fair
            poly_out.append(prow)
            kq = [(k, None if pd.isna(b) else b, None if pd.isna(a) else a) for k, b, a in quotes]
            xv = pricing.cross_venue(kq, price, prev_closes[d], kfee1, prate)
            xv_raw = pricing.cross_venue(kq, price_raw, prev_closes[d], kfee1, prate)
            if xv:
                xv_out.append({"day": d, "block_end": t, "time_et": et(t), "net_profit": xv[0], "trade": xv[1],
                               "poly_up": price, "kalshi_implied": k_fair, "threshold": c,
                               "net_profit_unshifted": xv_raw[0] if xv_raw else None})

    blocks = pd.DataFrame(rows)
    blocks.to_csv(os.path.join(config.OUT, "kalshi_vs_options.csv"), index=False)
    pd.DataFrame(level_rows).to_csv(os.path.join(config.OUT, "levels.csv"), index=False)
    polydf = pd.DataFrame(poly_out)
    if not polydf.empty:
        polydf.to_csv(os.path.join(config.OUT, "polymarket.csv"), index=False)
    xvdf = pd.DataFrame(xv_out)
    if not xvdf.empty:
        xvdf.to_csv(os.path.join(config.OUT, "cross_venue.csv"), index=False)

    # ---------------------------------------------------------- bundle test ---------------
    bundles = []
    if not rng.empty:
        for (d, t), g in rng.groupby(["day", "block_end"]):
            bs = [(r.lo, r.hi, None if pd.isna(r.bid) else r.bid, None if pd.isna(r.ask) else r.ask)
                  for r in g.itertuples(index=False)]
            res = pricing.bundle(bs, kfee_range)
            if res:
                bundles.append({"day": d, "block_end": t, "time_et": et(t), **res})
    bdf = pd.DataFrame(bundles)
    if not bdf.empty:
        bdf.to_csv(os.path.join(config.OUT, "bundles.csv"), index=False)

    # ---------------------------------------------------------- summaries ---------------
    summary = summarize(days, closes, prev_closes, strikes_by_day, level0, blocks, polydf, xvdf, bdf,
                        provider, executable_opts, opt_cost, poly_meta, mult_above, mult_range)
    summary["leadlag_kalshi_vs_polymarket_1min"] = leadlag_minutes(minute)
    with open(os.path.join(config.OUT, "summary.json"), "w") as f:
        json.dump(summary, f, indent=2, default=str)
    write_log(started, days, provider, opt_cost)
    say(json.dumps(summary["headline"], indent=2, default=str))


def kalshi_fair(quotes, c):
    """Kalshi's own odds of closing at or above c, read off its ladder (mids, interpolated)."""
    pts = sorted((k, (b + a) / 2) for k, b, a in quotes if not (pd.isna(b) or pd.isna(a)))
    if len(pts) < 2 or not pts[0][0] <= c <= pts[-1][0]:
        return None
    ks, ps = zip(*pts)
    return float(np.interp(c, ks, np.minimum.accumulate(np.array(ps))))


def leadlag(blocks, levels):
    """Correlation of 5-minute changes: does the options fair value (or the index) move first?
    Positive lag L means options at t line up with Kalshi at t+L blocks (options lead)."""
    if "fair" not in blocks or blocks["fair"].isna().all():
        return None
    out = []
    for lag in range(-3, 4):
        xs, ys = [], []
        for (d, k), g in blocks.dropna(subset=["mid", "fair"]).groupby(["day", "strike"]):
            g = g.sort_values("block_end")
            dk, do = g["mid"].diff().values, g["fair"].diff().values
            if lag >= 0:
                a, b = do[1:len(do) - lag], dk[1 + lag:]
            else:
                a, b = do[1 - lag:], dk[1:len(dk) + lag]
            n = min(len(a), len(b))
            xs += list(a[:n]); ys += list(b[:n])
        x, y = np.array(xs), np.array(ys)
        ok = ~(np.isnan(x) | np.isnan(y))
        if ok.sum() > 10 and x[ok].std() > 0 and y[ok].std() > 0:
            out.append({"lag_blocks": lag, "lag_minutes": lag * config.BLOCK_MIN,
                        "corr": float(np.corrcoef(x[ok], y[ok])[0, 1]), "n": int(ok.sum())})
    return out


def venue_minutes(days, prev_closes, poly_meta):
    """Minute-by-minute Polymarket 'Up' price next to Kalshi's odds at the same level, to check
    timestamps and which venue moves first at a finer grain than 5 minutes."""
    frames = []
    for d in days:
        meta = poly_meta.get(str(d))
        if not meta or not prev_closes.get(d) or d not in POOLS:
            continue
        c = round(prev_closes[d] + 0.01, 2)
        t0, t1 = timegrid.session_utc(d)
        grid = list(pd.date_range(t0, t1, freq="1min")[1:])
        near = sorted(POOLS[d], key=lambda m: abs(kalshi.threshold(m) - c))[:6]
        ks = []
        for m in near:
            b = kalshi.to_blocks(kalshi.candles(config.KALSHI_ABOVE, m, d), grid)
            b["strike"] = kalshi.threshold(m)
            ks.append(b)
        kq = pd.concat(ks, ignore_index=True)
        kimp = {t: kalshi_fair(list(g[["strike", "bid", "ask"]].itertuples(index=False, name=None)), c)
                for t, g in kq.groupby("block_end")}
        raw = polymarket.price_history(POLY_TOKENS[str(d)], d, fidelity=1)
        pq = polymarket.to_blocks(raw, grid, config.POLY_SHIFT_INTERVALS * 1)
        pq["poly_up_unshifted"] = polymarket.to_blocks(raw, grid, 0)["price"].values
        pq["kalshi_implied"] = pq["block_end"].map(kimp)
        pq["day"] = d
        pq["poly_raw_points"] = len(raw)
        pq["poly_ts_second_of_minute"] = int(raw["ts"].dt.second.mode().iloc[0]) if len(raw) else None
        frames.append(pq.rename(columns={"price": "poly_up"}))
    out = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    if not out.empty:
        out.to_csv(os.path.join(config.OUT, "venues_by_minute.csv"), index=False)
    return out


def leadlag_minutes(minute):
    """Correlation of 1-minute changes, Kalshi (at t) vs Polymarket (at t+lag minutes)."""
    if minute.empty:
        return None
    out = []
    for lag in range(-10, 11):
        xs, ys = [], []
        for d, g in minute.dropna(subset=["poly_up", "kalshi_implied"]).groupby("day"):
            g = g.sort_values("block_end")
            dk, dp = g["kalshi_implied"].diff().values, g["poly_up"].diff().values
            a, b = (dk[1:len(dk) - lag], dp[1 + lag:]) if lag >= 0 else (dk[1 - lag:], dp[1:len(dp) + lag])
            n = min(len(a), len(b))
            xs += list(a[:n]); ys += list(b[:n])
        x, y = np.array(xs), np.array(ys)
        ok = ~(np.isnan(x) | np.isnan(y))
        if ok.sum() > 10 and x[ok].std() > 0 and y[ok].std() > 0:
            out.append({"lag_minutes": lag, "corr": round(float(np.corrcoef(x[ok], y[ok])[0, 1]), 4), "n": int(ok.sum())})
    return out


def leadlag_venues(polydf):
    """Correlation of 5-minute changes in Polymarket 'Up' and Kalshi's odds at the same level.
    Positive lag L: Kalshi at t lines up with Polymarket at t+L blocks (Kalshi leads)."""
    if polydf.empty or polydf["kalshi_implied"].isna().all():
        return None
    out = []
    for lag in range(-3, 4):
        xs, ys = [], []
        for d, g in polydf.dropna(subset=["poly_up", "kalshi_implied"]).groupby("day"):
            g = g.sort_values("block_end")
            dk, dp = g["kalshi_implied"].diff().values, g["poly_up"].diff().values
            if lag >= 0:
                a, b = dk[1:len(dk) - lag], dp[1 + lag:]
            else:
                a, b = dk[1 - lag:], dp[1:len(dp) + lag]
            n = min(len(a), len(b))
            xs += list(a[:n]); ys += list(b[:n])
        x, y = np.array(xs), np.array(ys)
        ok = ~(np.isnan(x) | np.isnan(y))
        if ok.sum() > 10 and x[ok].std() > 0 and y[ok].std() > 0:
            out.append({"lag_blocks": lag, "lag_minutes": lag * config.BLOCK_MIN,
                        "corr": float(np.corrcoef(x[ok], y[ok])[0, 1]), "n": int(ok.sum())})
    return out


def brier(blocks):
    """Accuracy at fixed times: Kalshi mid vs options fair, scored against what happened."""
    if "fair" not in blocks:
        return None
    b = blocks.dropna(subset=["mid", "fair", "result"]).copy()
    b = b[b["result"].isin(["yes", "no"])]
    if b.empty:
        return None
    b["y"] = (b["result"] == "yes").astype(float)
    out = []
    for t in ["10:00", "12:00", "14:00", "15:30"]:
        g = b[b["time_et"] == t]
        if len(g):
            out.append({"time_et": t, "n": len(g),
                        "brier_kalshi": float(((g["mid"] - g["y"]) ** 2).mean()),
                        "brier_options": float(((g["fair"] - g["y"]) ** 2).mean())})
    return out


def summarize(days, closes, prev_closes, strikes_by_day, level0, blocks, polydf, xvdf, bdf,
              provider, executable, cost, poly_meta, mult_above, mult_range):
    s = {"generated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
         "scope": {"days": [str(d) for d in days], "block_minutes": config.BLOCK_MIN,
                   "strikes_per_day": config.N_STRIKES},
         "official_close": {str(d): closes[d] for d in days},
         "previous_close": {str(d): prev_closes[d] for d in days},
         "kalshi_level_at_935": {str(d): level0.get(d) for d in days},
         "strikes": {str(d): strikes_by_day.get(d) for d in days},
         "options": {"provider": provider, "executable_quotes": executable, "estimated_cost_usd": cost},
         "fees": {"kalshi_rate": config.KALSHI_FEE_RATE, "kalshi_multiplier_KXINXU": mult_above,
                  "kalshi_multiplier_KXINX": mult_range, "kalshi_hedge_size": config.KALSHI_HEDGE_SIZE,
                  "poly_rate_fallback": config.POLY_FEE_RATE,
                  "poly_rate_by_day": {k: v.get("fee_rate") for k, v in poly_meta.items()},
                  "kalshi_fee_precision": config.KALSHI_FEE_PRECISION, "options_per_contract_per_leg": config.OPT_FEE_PER_CONTRACT},
         "polymarket_markets": poly_meta, "notes": notes}
    h = {"kalshi_strike_blocks": int(len(blocks)),
         "kalshi_blocks_with_two_sided_quote": int(blocks.dropna(subset=["bid", "ask"]).shape[0])}
    if "fair" in blocks:
        fb = blocks.dropna(subset=["fair", "mid"])
        h["blocks_with_options_fair"] = int(len(fb))
        if len(fb):
            h["median_abs_gap_cents"] = round(float((fb["gap_mid"].abs() * 100).median()), 2)
            inside = fb.dropna(subset=["bid", "ask"])
            h["share_fair_inside_kalshi_spread"] = round(float(((inside["fair"] >= inside["bid"]) &
                                                                 (inside["fair"] <= inside["ask"])).mean()), 3) if len(inside) else None
            ov = fb.dropna(subset=["overpay_yes"])
            buckets = pd.cut(ov["fair"], [-0.01, 0.15, 0.85, 1.01], labels=["long shot (<15%)", "middle", "favorite (>85%)"])
            h["kalshi_overpay_yes_cents_by_odds"] = {str(k): round(float(v * 100), 2)
                                                     for k, v in ov.groupby(buckets, observed=True)["overpay_yes"].mean().items()}
    if "arb_net" in blocks:
        a = blocks.dropna(subset=["arb_net"])
        h["funnel_kalshi_vs_options"] = {
            "checked": int(len(a)),
            "mid_gap_over_1c": int((a["gap_mid"].abs() >= 0.01).sum()) if "gap_mid" in a else None,
            "executable_before_fees": int((a["arb_gross"] > 0).sum()),
            "after_fees": int((a["arb_net"] > 0).sum()),
            "after_fees_and_option_size": int(((a["arb_net"] > 0) & a["legs_ok"].fillna(False).astype(bool)).sum()),
            "kalshi_size": "not in Kalshi's history (candles have prices only)",
            "best_net_cents": round(float(a["arb_net"].max() * 100), 2),
        }
    if not polydf.empty:
        h["polymarket_blocks"] = int(polydf["poly_up"].notna().sum())
        if "poly_minus_kalshi" in polydf:
            h["poly_minus_kalshi_median_cents"] = round(float(polydf["poly_minus_kalshi"].median() * 100), 2)
        if "overpay_up" in polydf:
            h["poly_overpay_up_mean_cents"] = round(float(polydf["overpay_up"].mean() * 100), 2)
    if not xvdf.empty:
        h["cross_venue_indicative"] = {
            "checked": int(len(xvdf)), "gap_after_fees": int((xvdf["net_profit"] > 0).sum()),
            "gap_after_fees_without_time_fix": int((xvdf["net_profit_unshifted"] > 0).sum()),
            "best_net_cents": round(float(xvdf["net_profit"].max() * 100), 2),
            "note": ("Polymarket's history has one price per interval, not a bid/ask, so these are price gaps, "
                     "not tradable arbitrage. Testing executability needs live order books.")}
    if not bdf.empty:
        h["bundles"] = {"checked": int(len(bdf))}
        for side in ("yes", "no"):
            col = f"{side}_net"
            if col in bdf:
                v = bdf[col].dropna()
                h["bundles"][f"all_{side}_cheaper_before_fees"] = int((bdf[f"{side}_gross"] > 0).sum())
                h["bundles"][f"all_{side}_profitable_after_fees"] = int((v > 0).sum())
    s["leadlag"] = leadlag(blocks, None)
    s["leadlag_kalshi_vs_polymarket"] = leadlag_venues(polydf)
    s["accuracy"] = brier(blocks)
    s["headline"] = h
    return s


def write_log(started, days, provider, cost):
    pd.DataFrame(LOG, columns=["venue", "url", "status"]).to_csv(os.path.join(config.OUT, "run_log.csv"), index=False)


if __name__ == "__main__":
    main()
