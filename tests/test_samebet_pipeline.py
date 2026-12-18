"""
End-to-end smoke test: runs samebet.run.main() against FAKE API responses shaped like Kalshi's,
Polymarket's and Databento's, to catch crashes before the real run. Writes to a temp folder.
Nothing here is used as data in any result.
"""
import json, math
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import pytest
from scipy.stats import norm

from samebet import config, run, timegrid, options, net, kalshi as kmod

NOW = datetime(2026, 11, 20, 3, 0, tzinfo=timezone.utc)
SPOT = {}   # day -> close


def fake_level(d, ts):
    base = 6700 + 10 * (d.toordinal() % 3)
    return base + 5 * math.sin(ts.timestamp() / 3000)


def bs_digital(s, k, minutes_left):
    t = max(minutes_left, 1) / (252 * 390)
    v = 0.15 * math.sqrt(t)
    return float(norm.cdf((math.log(s / k) - v * v / 2) / v))


def fake_get_json(venue, url, params=None, headers=None, rate=5.0, cache=True, tries=6):
    params = params or {}
    if venue == "kalshi":
        if "/series/" in url and "candlesticks" not in url:
            return {"series": {"fee_multiplier": 1}}
        if url.endswith("/markets") or url.endswith("/historical/markets"):
            if url.endswith("/historical/markets"):
                return {"markets": []}
            ev = params["event_ticker"]
            series, rest = ev.split("-")
            d = datetime.strptime(rest[:7], "%y%b%d").date()
            close = fake_level(d, pd.Timestamp(timegrid.session_utc(d)[1]))
            ms = []
            if series == "KXINXU":
                for k in np.arange(6600, 6805, 5):
                    ms.append({"ticker": f"{ev}-T{k}", "event_ticker": ev, "strike_type": "greater",
                               "floor_strike": float(k) - 0.01, "result": "yes" if close >= k else "no",
                               "expiration_value": f"{close:.2f}"})
            else:
                edges = list(np.arange(6625, 6800, 25))
                ms.append({"ticker": f"{ev}-B0", "strike_type": "less", "cap_strike": edges[0] - 0.0001,
                           "result": "no", "expiration_value": f"{close:.2f}"})
                for a, b in zip(edges[:-1], edges[1:]):
                    ms.append({"ticker": f"{ev}-B{a}", "strike_type": "between", "floor_strike": float(a),
                               "cap_strike": b - 0.0001, "result": "no", "expiration_value": f"{close:.2f}"})
                ms.append({"ticker": f"{ev}-BT", "strike_type": "greater", "floor_strike": edges[-1] - 0.0001,
                           "result": "no", "expiration_value": f"{close:.2f}"})
            return {"markets": ms}
        if "candlesticks" in url:
            ticker = url.split("/markets/")[1].split("/")[0]
            ev = ticker.rsplit("-", 1)[0]
            d = datetime.strptime(ev.split("-")[1][:7], "%y%b%d").date()
            cs = []
            t0, t1 = timegrid.session_utc(d)
            for ts in pd.date_range(t0, t1, freq="1min")[1:]:
                s = fake_level(d, ts)
                left = (t1 - ts).total_seconds() / 60
                if "-T" in ticker:
                    k = float(ticker.split("-T")[1])
                    p = bs_digital(s, k, left)
                else:
                    p = 0.1
                cs.append({"end_period_ts": int(ts.timestamp()),
                           "yes_bid": {"close_dollars": f"{max(p - 0.01, 0):.2f}"},
                           "yes_ask": {"close_dollars": f"{min(p + 0.01, 1):.2f}"}, "volume_fp": "3"})
            return {"candlesticks": cs}
    if venue == "polymarket":
        if url.endswith("/events"):
            return [{"markets": [{"question": "S&P 500 (SPX) Up or Down?",
                                  "description": "Resolves Up if the official S&P 500 close is higher than the previous close, per WSJ.",
                                  "outcomes": '["Up", "Down"]', "clobTokenIds": '["111", "222"]',
                                  "outcomePrices": '["1", "0"]', "closed": True}]}]
        if url.endswith("/prices-history"):
            t0 = int(params["startTs"])
            return {"history": [{"t": t0 + 300 * i, "p": 0.5} for i in range(100)]}
    return None


def fake_options(plan):
    rows = []
    for d, ks in plan.items():
        t0, t1 = timegrid.session_utc(d)
        for ts in pd.date_range(t0, t1, freq="1min")[1:]:
            s = fake_level(d, ts)
            t = max((t1 - ts).total_seconds() / 60, 1) / (252 * 390)
            v = 0.15 * math.sqrt(t)
            for k in np.arange(min(ks) - 20, max(ks) + 25, 5):
                d1 = (math.log(s / k) + v * v / 2) / v
                c = s * norm.cdf(d1) - k * norm.cdf(d1 - v)
                p = c - s + k
                for right, px in (("C", c), ("P", p)):
                    rows.append({"ts_recv": ts, "symbol": options.occ("SPXW", d, right, k),
                                 "bid_px_00": max(px - 0.05, 0), "ask_px_00": px + 0.05,
                                 "bid_sz_00": 5, "ask_sz_00": 5})
    df = pd.DataFrame(rows).set_index("ts_recv")
    return pd.concat([options.parse_databento(g, d) for d, g in
                      df.groupby(df["symbol"].str[6:12].map(lambda x: datetime.strptime(x, "%y%m%d").date()))])


def test_pipeline_runs_end_to_end(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "OUT", str(tmp_path))
    monkeypatch.setattr(config, "N_DAYS", 2)
    for mod in (kmod, run.polymarket, run.kalshi):
        monkeypatch.setattr(mod, "get_json", fake_get_json, raising=False)
    real_days = timegrid.last_trading_days
    monkeypatch.setattr(timegrid, "last_trading_days", lambda n, now=None: real_days(n, NOW))
    monkeypatch.setattr(options, "choose_provider", lambda: "databento")
    monkeypatch.setattr(options, "databento_cost", lambda plan: 0.42)
    monkeypatch.setattr(options, "databento_fetch", fake_options)
    run.main()
    s = json.load(open(tmp_path / "summary.json"))
    assert s["scope"]["days"] == ["2026-11-18", "2026-11-19"]
    h = s["headline"]
    assert h["blocks_with_options_fair"] > 0
    assert "funnel_kalshi_vs_options" in h
    assert h["bundles"]["checked"] > 0
    assert (tmp_path / "kalshi_vs_options.csv").exists()
    assert (tmp_path / "polymarket.csv").exists()
    k = pd.read_csv(tmp_path / "kalshi_vs_options.csv")
    assert k.groupby(["day", "block_end"])["strike"].nunique().max() == config.N_STRIKES
    assert s["leadlag_kalshi_vs_polymarket"] is not None
    assert k["fair"].between(0, 1).all()
