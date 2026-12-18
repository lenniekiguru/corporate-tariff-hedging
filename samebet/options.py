"""
Same-day S&P options at 5-minute steps, from one of two real data sources.

databento  SPXW 0DTE options, OPRA consolidated best bid/offer (cbbo-1m).
           Settles on the official S&P 500 close, European, cash: an exact match with
           Kalshi. Needs DATABENTO_API_KEY (new accounts get free credit). The run checks
           the price first and stops if it would cost more than DATABENTO_MAX_COST.
alpaca     SPY 0DTE options, 5-minute bars (trade prices only). Free with an Alpaca account.
           SPY tracks the S&P 500 at about 1/10 scale, so this is a close proxy, not an exact
           match, and with no bid/ask it can measure fair value but not executable arbitrage.

Both return a tidy table: day, block_end, strike (in S&P points), right, bid, ask, mid,
bid_size, ask_size, plus the scale (S&P points per option strike point).
"""
import os
from datetime import date

import pandas as pd

from . import config, timegrid
from .net import get_json


def choose_provider() -> str:
    p = config.OPTIONS_PROVIDER
    if p != "auto":
        return p
    if os.environ.get("DATABENTO_API_KEY"):
        return "databento"
    if os.environ.get("ALPACA_API_KEY_ID") and os.environ.get("ALPACA_API_SECRET_KEY"):
        return "alpaca"
    return "none"


def strike_grid(lo: float, hi: float, step: float) -> list[float]:
    k = (int(lo // step)) * step
    out = []
    while k <= hi + 1e-9:
        out.append(round(k, 2))
        k += step
    return out


def to_blocks(quotes: pd.DataFrame, block_ends) -> pd.DataFrame:
    """Last quote at or before each block end, per contract."""
    if quotes.empty:
        return quotes
    grid = pd.DataFrame({"block_end": timegrid.ns(pd.DatetimeIndex(block_ends))})
    quotes = quotes.assign(ts=timegrid.ns(quotes["ts"]))
    out = []
    for (k, right), g in quotes.groupby(["strike", "right"]):
        m = pd.merge_asof(grid, g.sort_values("ts"), left_on="block_end", right_on="ts", direction="backward")
        m["strike"], m["right"] = k, right
        out.append(m.drop(columns="ts"))
    return pd.concat(out, ignore_index=True)


# ---------------------------------------------------------------- Databento SPXW ----------
def occ(root: str, d: date, right: str, strike: float) -> str:
    """OPRA symbol, e.g. 'SPXW  261119C06700000'."""
    return f"{root:<6}{d:%y%m%d}{right}{int(round(strike * 1000)):08d}"


def databento_requests(plan: dict[date, list[float]]):
    """Symbols and time window for each day. plan: day -> SPX strikes to cover."""
    reqs = []
    for d, ks in plan.items():
        grid = strike_grid(min(ks) - config.OPTION_STRIKE_PAD, max(ks) + config.OPTION_STRIKE_PAD, config.STRIKE_STEP)
        syms = [occ("SPXW", d, r, k) for k in grid for r in "CP"]
        t0, t1 = timegrid.session_utc(d)
        reqs.append((d, syms, (t0 - pd.Timedelta(minutes=10)).isoformat(), (t1 + pd.Timedelta(minutes=1)).isoformat()))
    return reqs


def databento_cost(plan) -> float:
    import databento as db
    client = db.Historical(os.environ["DATABENTO_API_KEY"])
    total = 0.0
    for d, syms, start, end in databento_requests(plan):
        total += float(client.metadata.get_cost(dataset=config.DATABENTO_DATASET, schema=config.DATABENTO_SCHEMA,
                                                symbols=syms, stype_in="raw_symbol", start=start, end=end))
    return total


def parse_databento(df: pd.DataFrame, d: date) -> pd.DataFrame | None:
    """Databento cbbo rows -> tidy quotes (strike in S&P points, prices in dollars)."""
    if df is None or df.empty:
        return None
    df = df.reset_index()
    tcol = "ts_recv" if "ts_recv" in df.columns else df.columns[0]
    col = lambda prefix: next(c for c in df.columns if c.startswith(prefix))
    sym = df["symbol"].astype(str)
    q = pd.DataFrame({
        "day": d,
        "ts": pd.to_datetime(df[tcol], utc=True),
        "right": sym.str[12],
        "strike": sym.str[13:21].astype(int) / 1000.0,
        "bid": pd.to_numeric(df[col("bid_px")], errors="coerce"),
        "ask": pd.to_numeric(df[col("ask_px")], errors="coerce"),
        "bid_size": pd.to_numeric(df[col("bid_sz")], errors="coerce"),
        "ask_size": pd.to_numeric(df[col("ask_sz")], errors="coerce"),
    })
    q.loc[~(q["bid"] > 0), "bid"] = None
    q.loc[~(q["ask"] > 0), "ask"] = None
    q["mid"] = (q["bid"] + q["ask"]) / 2
    q["scale"] = 1.0
    return q


def databento_fetch(plan) -> pd.DataFrame:
    import databento as db
    client = db.Historical(os.environ["DATABENTO_API_KEY"])
    frames = []
    for d, syms, start, end in databento_requests(plan):
        cache = os.path.join(config.RAW, "databento", f"{d}.parquet")
        if os.path.exists(cache):
            df = pd.read_parquet(cache)
        else:
            store = client.timeseries.get_range(dataset=config.DATABENTO_DATASET, schema=config.DATABENTO_SCHEMA,
                                                symbols=syms, stype_in="raw_symbol", start=start, end=end)
            df = store.to_df()
            os.makedirs(os.path.dirname(cache), exist_ok=True)
            df.to_parquet(cache)
        q = parse_databento(df, d)
        if q is not None:
            frames.append(q)
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


# ---------------------------------------------------------------- Alpaca SPY --------------
def _alpaca_headers():
    return {"APCA-API-KEY-ID": os.environ["ALPACA_API_KEY_ID"],
            "APCA-API-SECRET-KEY": os.environ["ALPACA_API_SECRET_KEY"]}


def spy_close(d: date) -> float | None:
    j = get_json("alpaca", config.ALPACA_DATA + "/v2/stocks/bars",
                 {"symbols": "SPY", "timeframe": "1Day", "start": d.isoformat(), "end": d.isoformat(),
                  "feed": "iex", "adjustment": "raw"}, headers=_alpaca_headers(), rate=3) or {}
    bars = (j.get("bars") or {}).get("SPY") or []
    return float(bars[-1]["c"]) if bars else None


def alpaca_fetch(plan, prev_spx_close: dict[date, float]) -> pd.DataFrame:
    """plan: day -> SPX strikes. prev_spx_close: day -> official S&P close the trading day before,
    used with SPY's close that day to convert SPX strikes to SPY strikes."""
    frames = []
    for d, ks in plan.items():
        prev = timegrid.previous_trading_day(d)
        spx, spy = prev_spx_close.get(d), spy_close(prev)
        if not spx or not spy:
            continue
        scale = spx / spy
        lo = (min(ks) - config.OPTION_STRIKE_PAD) / scale
        hi = (max(ks) + config.OPTION_STRIKE_PAD) / scale
        grid = strike_grid(lo, hi, 1.0)
        syms = [f"SPY{d:%y%m%d}{r}{int(round(k * 1000)):08d}" for k in grid for r in "CP"]
        t0, t1 = timegrid.session_utc(d)
        rows = []
        for i in range(0, len(syms), 100):
            token = None
            while True:
                params = {"symbols": ",".join(syms[i:i + 100]), "timeframe": f"{config.BLOCK_MIN}Min",
                          "start": t0.isoformat(), "end": t1.isoformat(), "limit": 10000}
                if token:
                    params["page_token"] = token
                j = get_json("alpaca", config.ALPACA_DATA + "/v1beta1/options/bars", params,
                             headers=_alpaca_headers(), rate=3) or {}
                for s, bars in (j.get("bars") or {}).items():
                    for b in bars:
                        rows.append({"day": d, "sym": s, "ts": pd.Timestamp(b["t"]) + pd.Timedelta(minutes=config.BLOCK_MIN),
                                     "price": float(b["c"])})
                token = j.get("next_page_token")
                if not token:
                    break
        if not rows:
            continue
        q = pd.DataFrame(rows)
        q["right"] = q["sym"].str[9]
        q["strike"] = q["sym"].str[10:18].astype(int) / 1000.0 * scale   # in S&P points
        q["bid"] = q["ask"] = None
        q["mid"] = q["price"]
        q["bid_size"] = q["ask_size"] = None
        q["scale"] = scale
        frames.append(q.drop(columns=["sym", "price"]))
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
