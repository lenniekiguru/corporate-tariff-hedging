"""Live pull of tariff and trade-deal markets from public, keyless APIs.

Run on a laptop or in GitHub Actions (our sandbox's network blocks these hosts):

    python -m tariffhedge.fetch --out data/snapshot_live.json

Endpoints (checked Dec 1-2, 2026):
  Polymarket Gamma  https://gamma-api.polymarket.com/events/slug/{slug}
  Polymarket CLOB   https://clob.polymarket.com/book?token_id=...
                    https://clob.polymarket.com/prices-history?market={token_id}&interval=max&fidelity=1440
  Kalshi            https://api.elections.kalshi.com/trade-api/v2/markets?series_ticker=...
                    https://api.elections.kalshi.com/trade-api/v2/markets/{ticker}/orderbook
                    https://api.elections.kalshi.com/trade-api/v2/historical/markets?series_ticker=...
"""
from __future__ import annotations

import argparse
import json
import time
from datetime import datetime, timezone

import requests

GAMMA = "https://gamma-api.polymarket.com"
CLOB = "https://clob.polymarket.com"
KALSHI = "https://api.elections.kalshi.com/trade-api/v2"

POLY_EVENTS = [
    "us-canada-diplomatic-agreement-to-lower-tariffs-by-august-31",
    "us-canada-deal-to-cut-section-338-tariffs-by-december-30-2027",
    "us-tariff-rate-on-china-on-december-31-2026",
    "tariff-increase-on-canada-in-effect-by-june-30",
    "section-232-rate-on-canadian-primary-aluminum",
]
KALSHI_SERIES = ["KXUSCANADA338DEAL", "KXCANUSDEAL", "KXTARIFFRATECAN", "KXTARIFFRATEPRC",
                 "KXUSCHINATRUCE", "KXINDIATARIFF", "KX232ALUMCA"]


def _get(url, **params):
    for attempt in range(3):
        r = requests.get(url, params=params, timeout=20)
        if r.status_code == 429:
            time.sleep(2 ** attempt); continue
        r.raise_for_status()
        return r.json()
    r.raise_for_status()


def polymarket_event(slug: str) -> dict:
    ev = _get(f"{GAMMA}/events/slug/{slug}")
    out = {"slug": slug, "title": ev["title"], "volume_usd": ev.get("volume"), "description": ev.get("description"), "markets": []}
    for m in ev["markets"]:
        yes_tok, no_tok = json.loads(m["clobTokenIds"])
        row = {"label": m.get("groupItemTitle") or m["question"], "question": m["question"],
               "conditionId": m["conditionId"], "questionID": m.get("questionID"),
               "end_utc": m.get("endDate"), "closed": m.get("closed"), "closed_utc": m.get("closedTime"),
               "outcomePrices": m.get("outcomePrices"), "volume_usd": m.get("volumeNum"),
               "fees_enabled": m.get("feesEnabled"), "fee_schedule": m.get("feeSchedule"),
               "resolver": m.get("resolvedBy"), "uma_statuses": m.get("umaResolutionStatuses")}
        if not m.get("closed"):
            yb, nb = _get(f"{CLOB}/book", token_id=yes_tok), _get(f"{CLOB}/book", token_id=no_tok)
            row["yes_asks"] = sorted([(float(a["price"]), float(a["size"])) for a in yb.get("asks", [])])
            row["no_asks"] = sorted([(float(a["price"]), float(a["size"])) for a in nb.get("asks", [])])
        h = _get(f"{CLOB}/prices-history", market=yes_tok, interval="max", fidelity=1440)
        row["hist"] = [[datetime.fromtimestamp(x["t"], timezone.utc).strftime("%Y-%m-%d"), x["p"]] for x in h.get("history", [])]
        out["markets"].append(row)
    return out


def kalshi_series(series: str) -> dict:
    live = _get(f"{KALSHI}/markets", series_ticker=series, limit=200).get("markets", [])
    hist = _get(f"{KALSHI}/historical/markets", series_ticker=series, limit=200).get("markets", [])
    rows = []
    for m in live + hist:
        row = {k: m.get(k) for k in ("ticker", "title", "status", "result", "rules_primary", "close_time",
                                     "settlement_ts", "yes_bid_dollars", "yes_ask_dollars", "no_bid_dollars",
                                     "no_ask_dollars", "volume_fp", "open_interest_fp")}
        if m.get("status") == "active":
            row["orderbook"] = _get(f"{KALSHI}/markets/{m['ticker']}/orderbook").get("orderbook_fp") or {}
        rows.append(row)
    return {"series": series, "markets": rows}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="data/snapshot_live.json")
    a = ap.parse_args()
    snap = {"pulled_at_utc": datetime.now(timezone.utc).isoformat(),
            "polymarket": [polymarket_event(s) for s in POLY_EVENTS],
            "kalshi": [kalshi_series(s) for s in KALSHI_SERIES]}
    with open(a.out, "w") as f:
        json.dump(snap, f, indent=1)
    print("wrote", a.out)


if __name__ == "__main__":
    main()
