"""
Polymarket "S&P 500 (SPX) Up or Down on <date>".

It resolves Up when the official S&P 500 close is higher than the previous trading day's
official close (a tie pays 50-50). That is a digital on the same close Kalshi uses, with the
strike set at yesterday's close, so it qualifies as a matching S&P closing market.

Polymarket's price history keeps a price per interval but no bid/ask, so the Polymarket side
is a relative-value comparison, not an executable one.
"""
import json
from datetime import date

import pandas as pd

from . import config, timegrid
from .net import get_json


def slug(d: date) -> str:
    return config.POLY_SLUG.format(month=d.strftime("%B").lower(), day=d.day, year=d.year)


def find_market(d: date) -> dict | None:
    """The day's Up/Down market, only if its rules say it settles on the official S&P 500 close."""
    evs = get_json("polymarket", config.POLY_GAMMA + "/events", {"slug": slug(d)}, rate=4) or []
    if not evs:
        return None
    ev = evs[0]
    for m in ev.get("markets") or []:
        rules = (m.get("description") or ev.get("description") or "")
        text = rules.lower()
        if not ("s&p 500" in text or "spx" in text) or "close" not in text:
            continue
        outcomes = json.loads(m.get("outcomes") or "[]")
        tokens = json.loads(m.get("clobTokenIds") or "[]")
        if "Up" not in outcomes or len(tokens) != len(outcomes):
            continue
        prices = json.loads(m.get("outcomePrices") or "[]")
        up = outcomes.index("Up")
        fs = m.get("feeSchedule") or {}
        try:
            fee_rate = float(fs["rate"]) if m.get("feesEnabled", True) else 0.0
        except (KeyError, TypeError, ValueError):
            fee_rate = config.POLY_FEE_RATE
        return {"slug": slug(d), "question": m.get("question"), "rules": rules, "fee_rate": fee_rate,
                "up_token": tokens[up], "condition_id": m.get("conditionId"), "closed": m.get("closed"),
                "final_up_price": float(prices[up]) if prices else None,
                "official_close_source": "wsj" if "wsj" in text else "unspecified in rules"}
    return None


def price_history(token: str, d: date, fidelity: int = config.BLOCK_MIN) -> pd.DataFrame:
    """Polymarket's 'Up' price over the session, one point per `fidelity` minutes."""
    t0, t1 = timegrid.session_utc(d)
    j = get_json("polymarket", config.POLY_CLOB + "/prices-history",
                 {"market": token, "startTs": int(t0.timestamp()) - 3600, "endTs": int(t1.timestamp()),
                  "fidelity": fidelity}, rate=4) or {}
    rows = [{"ts": pd.Timestamp(int(h["t"]), unit="s", tz="UTC"), "price": float(h["p"])}
            for h in j.get("history") or []]
    return pd.DataFrame(rows, columns=["ts", "price"])


def to_blocks(df: pd.DataFrame, block_ends, shift_min: int = 0) -> pd.DataFrame:
    """Price at each block end. shift_min moves Polymarket's timestamps earlier by that many minutes:
    its history is stamped one interval later than Kalshi's (see config.POLY_SHIFT_INTERVALS)."""
    out = pd.DataFrame({"block_end": timegrid.ns(pd.DatetimeIndex(block_ends))})
    if df.empty:
        out["price"] = None
        return out
    ts = timegrid.ns(df["ts"]) - pd.Timedelta(minutes=shift_min)
    q = pd.merge_asof(out, df.assign(ts=ts).sort_values("ts"), left_on="block_end", right_on="ts", direction="backward")
    return q.drop(columns="ts")
