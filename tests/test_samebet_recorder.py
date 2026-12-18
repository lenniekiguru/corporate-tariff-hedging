"""
Recorder and live-scorer checks against FAKE responses shaped like Kalshi's and Polymarket's
live endpoints. Nothing here is used as data in any result.
"""
import gzip, json, math
from datetime import datetime, timedelta, timezone

import pandas as pd

from samebet import recorder, live_analysis, timegrid, config, kalshi as kmod, polymarket as pmod

DAY = datetime(2026, 11, 25, 11, 0, tzinfo=timegrid.NY)


CALLS = []


def fake_get_json(venue, url, params=None, headers=None, rate=5.0, cache=True, tries=6, timing=None):
    params = params or {}
    CALLS.append((venue, url.rsplit("/", 1)[-1], dict(params)))
    if timing is not None:
        timing.update({"req": "2026-11-25T16:00:00.000+00:00", "recv": "2026-11-25T16:00:00.120+00:00", "status": 200})
    if venue == "kalshi" and url.endswith("/markets"):
        ev = params["event_ticker"]
        if ev.startswith("KXINXU"):
            ms = []
            for k in range(6500, 6905, 5):
                p = min(max(0.5 - (k - 6700) / 200, 0.01), 0.99)
                ms.append({"ticker": f"{ev}-T{k - 0.01:.2f}", "strike_type": "greater", "floor_strike": k - 0.01,
                           "yes_bid_dollars": f"{p - 0.01:.4f}", "yes_ask_dollars": f"{p + 0.01:.4f}",
                           "yes_bid_size_fp": "10.00", "yes_ask_size_fp": "5.00"})
            return {"markets": ms}
        return {"markets": [{"ticker": f"{ev}-B6700", "strike_type": "between", "floor_strike": 6700,
                             "cap_strike": 6724.9999, "yes_bid_dollars": "0.1000", "yes_ask_dollars": "0.1200",
                             "yes_bid_size_fp": "40.00", "yes_ask_size_fp": "30.00"}]}
    if venue == "kalshi" and url.endswith("/orderbook"):
        k = float(url.split("-T")[1].split("/")[0]) + 0.01
        p = min(max(0.5 - (k - 6700) / 200, 0.01), 0.99)
        yes = [[f"{p - 0.01 - 0.01 * i:.4f}", "10.00"] for i in range(15)][::-1]   # ascending, like the API
        no = [[f"{1 - p - 0.01 - 0.01 * i:.4f}", "5.00"] for i in range(3)][::-1]
        return {"orderbook_fp": {"yes_dollars": yes, "no_dollars": no}}
    if venue == "polymarket" and url.endswith("/events"):
        return [{"markets": [{"question": "S&P 500 (SPX) Up or Down?",
                              "description": "Resolves Up if the official S&P 500 close is higher than the previous close.",
                              "outcomes": '["Up", "Down"]', "clobTokenIds": '["111", "222"]',
                              "outcomePrices": '["0.5", "0.5"]', "closed": False,
                              "feesEnabled": True, "feeSchedule": {"rate": 0.05, "takerOnly": True}}]}]
    if venue == "polymarket" and url.endswith("/book"):
        return {"bids": [{"price": f"0.{i:02d}", "size": "100"} for i in range(1, 40)],
                "asks": [{"price": f"0.{i:02d}", "size": "100"} for i in range(99, 41, -1)],
                "timestamp": str(int(datetime.now(timezone.utc).timestamp() * 1000))}
    return None


def setup(monkeypatch, tmp_path):
    monkeypatch.setattr(recorder, "LIVE", str(tmp_path))
    monkeypatch.setattr(live_analysis, "LIVE", str(tmp_path))
    monkeypatch.setattr(live_analysis, "OUT", str(tmp_path / "out"))
    for mod in (recorder, kmod, pmod):
        monkeypatch.setattr(mod, "get_json", fake_get_json, raising=False)
    monkeypatch.setattr(recorder, "yahoo_spx", lambda d, ts, level: [{"ts": ts, "venue": "yahoo_spx", "strike": 6700.0}])


def read(tmp_path, day="2026-11-25"):
    with gzip.open(tmp_path / day / "snapshots.jsonl.gz", "rt") as f:
        return [json.loads(line) for line in f]


def write_day(tmp_path, day, rows):
    (tmp_path / day).mkdir(parents=True, exist_ok=True)
    with gzip.open(tmp_path / day / "snapshots.jsonl.gz", "wt") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")


# ---------------------------------------------------------------- recorder -----------------

def test_snapshot_writes_trimmed_books(monkeypatch, tmp_path):
    setup(monkeypatch, tmp_path)
    recorder.snapshot(DAY)
    recorder.snapshot(DAY)            # a second append must still read back as one file
    rows = read(tmp_path)
    assert {r["venue"] for r in rows} == {"kalshi", "kalshi_range", "polymarket", "yahoo_spx"}
    assert all("fetched" in r for r in rows if r["venue"] != "yahoo_spx")
    k = [r for r in rows if r["venue"] == "kalshi"]
    strikes = sorted({r["strike"] for r in k})
    assert min(strikes) >= 6700 - recorder.NEAR - 0.01 and max(strikes) <= 6700 + recorder.NEAR + 0.01
    k0 = next(r for r in k if abs(r["strike"] - 6700) < 0.1)
    book = k0["book"]["yes_dollars"]
    assert len(book) == recorder.DEPTH and book[0][0] == "0.4900"         # best (highest) YES bid first
    assert k0["yes_ask_size"] == 5.0
    p = [r for r in rows if r["venue"] == "polymarket"]
    assert [x["phase"] for x in p[:2]] == ["before", "after"] and p[0]["fee_rate"] == 0.05
    assert p[0]["bids"][0]["price"] == "0.39" and p[0]["asks"][0]["price"] == "0.42"
    assert len(p[0]["bids"]) == recorder.DEPTH
    rg = next(r for r in rows if r["venue"] == "kalshi_range")
    assert rg["strike_type"] == "between" and (rg["lo"], rg["hi"]) == (6700.0, 6724.99) and rg["yes_bid_size"] == 40.0


def run_record(monkeypatch, start, until):
    clock = {"t": start}
    full, fast = [], []
    monkeypatch.setattr(recorder, "snapshot", lambda t, lists=None: full.append(t))
    monkeypatch.setattr(recorder, "fast_cycle", lambda d, state, write=True: (fast.append(clock["t"]), ([], None))[1])
    def fake_sleep(secs):
        clock["t"] += timedelta(seconds=secs)
    n = recorder.record(until, 5, clock=lambda: clock["t"], sleep=fake_sleep, fast_sec=10)
    return n, full, fast


def test_record_stops_at_until_and_skips_before_open(monkeypatch, tmp_path):
    setup(monkeypatch, tmp_path)
    n, full, fast = run_record(monkeypatch, datetime(2026, 11, 25, 9, 20, tzinfo=timegrid.NY),
                               datetime(2026, 11, 25, 10, 0, tzinfo=timegrid.NY))
    assert full[0].hour == 9 and full[0].minute == 30            # nothing before the open
    assert [t.minute for t in full] == [30, 35, 40, 45, 50, 55, 0]
    assert n == len(full) == 7
    assert len(fast) == 181                                       # every 10 seconds, 9:30 to 10:00 inclusive
    gaps = {(b - a).total_seconds() for a, b in zip(fast[:-1], fast[1:])}
    assert gaps == {10.0}


def test_half_day_stops_at_1pm(monkeypatch, tmp_path):
    setup(monkeypatch, tmp_path)
    n, full, fast = run_record(monkeypatch, datetime(2026, 11, 27, 12, 40, tzinfo=timegrid.NY),
                               datetime(2026, 11, 27, 16, 5, tzinfo=timegrid.NY))
    assert full[-1].hour == 13 and full[-1].minute == 0
    assert fast[-1] <= datetime(2026, 11, 27, 13, 0, 1, tzinfo=timegrid.NY)


def read_fast(tmp_path, day="2026-11-25"):
    with gzip.open(tmp_path / day / "fast.jsonl.gz", "rt") as f:
        return [json.loads(line) for line in f]


def test_fast_cycle_writes_only_changes(monkeypatch, tmp_path):
    setup(monkeypatch, tmp_path)
    CALLS.clear()
    state = recorder.FastState()
    recorder.fast_cycle(DAY.date(), state)
    order = [c[1] for c in CALLS if c[1] in ("book", "markets")]
    assert order == ["book", "markets", "markets", "book"]       # Polymarket, both Kalshi lists back to back, Polymarket
    series = [c[2]["event_ticker"].split("-")[0] for c in CALLS if c[1] == "markets"]
    assert series == ["KXINXU", "KXINX"]
    recorder.fast_cycle(DAY.date(), state)                        # nothing changed in between
    rows = read_fast(tmp_path)
    metas = [r for r in rows if r["kind"] == "meta"]
    assert len(metas) == len({m["ticker"] for m in metas}) == 82  # 81 thresholds + 1 range, written once
    k = [r for r in rows if r["kind"] == "kalshi"]
    assert len(k) == 4 and len(k[0]["changes"]) == 81 and k[2]["changes"] == []
    assert k[0]["req"] and k[0]["recv"] and k[0]["n"] == 81
    p = [r for r in rows if r["kind"] == "poly"]
    assert [x["phase"] for x in p] == ["before", "after", "before", "after"]
    assert p[0]["bids"][0][0] == "0.39" and len(p[0]["bids"]) == recorder.FAST_LEVELS and p[0]["recv"]


def test_snapshot_reuses_the_fast_lists(monkeypatch, tmp_path):
    setup(monkeypatch, tmp_path)
    state = recorder.FastState()
    _, lists = recorder.fast_cycle(DAY.date(), state)
    CALLS.clear()
    recorder.snapshot(DAY, lists)
    assert not [c for c in CALLS if c[1] == "markets"]            # no second read of the lists


# ---------------------------------------------------------------- scorer: building blocks ----

def utc(et_hhmmss, day="2026-11-25"):
    t = datetime.fromisoformat(f"{day}T{et_hhmmss}").replace(tzinfo=timegrid.NY)
    return t.astimezone(timezone.utc).isoformat(timespec="milliseconds")


def kbook(strike, ts, fetched, yes=None, no=None, key="dollars"):
    book = {}
    if yes is not None:
        book["yes_dollars" if key == "dollars" else "yes"] = yes
    if no is not None:
        book["no_dollars" if key == "dollars" else "no"] = no
    return {"ts": ts, "venue": "kalshi", "strike": strike, "fetched": fetched, "book": book}


def pbook(ts, phase, fetched, bid, ask, size="10", clock_offset_s=0):
    bt = int(pd.Timestamp(fetched).timestamp() * 1000) + clock_offset_s * 1000
    return {"ts": ts, "venue": "polymarket", "phase": phase, "fetched": fetched, "fee_rate": 0.05,
            "bids": [{"price": str(bid), "size": size}], "asks": [{"price": str(ask), "size": size}],
            "book_time": str(bt)}


def test_legacy_cent_book_reads_the_same_as_dollars():
    cents = live_analysis.kalshi_book_quote(kbook(6700.0, "", "", no=[[1, 20]], key="cents"))
    dollars = live_analysis.kalshi_book_quote(kbook(6700.0, "", "", no=[["0.0100", "20.00"]]))
    assert cents["ask"] == dollars["ask"] == 0.99 and cents["ask_size"] == 20


def test_zero_size_quote_never_wins():
    pq = {"bid": 0.60, "bid_size": 10.0, "ask": 0.62, "ask_size": 10.0}
    kq = [{"strike": 6675.0, "bid": None, "bid_size": None, "ask": 0.30, "ask_size": 0.0},   # great price, nothing there
          {"strike": 6670.0, "bid": None, "bid_size": None, "ask": 0.45, "ask_size": 3.0}]   # smaller edge, real size
    best = live_analysis.cross_venue_exec(kq, pq, 6690.0, 1.0, 0.05)
    assert best["trade"] == "Kalshi YES 6670 + Poly Down" and best["contracts"] == 3
    # 0.45 + fee(3 @ 0.45 -> 6 cents total) + Down 0.40 + Poly fee 0.05*0.4*0.6
    assert abs(best["net"] - (1 - (0.45 + 0.02 + 0.40 + 0.012))) < 1e-9
    assert live_analysis.cross_venue_exec(kq[:1], pq, 6690.0, 1.0, 0.05) is None


def test_polymarket_must_stand_still_and_be_current():
    ts, f1, f2 = utc("11:00:00"), utc("11:00:00.500"), utc("11:00:04")
    assert live_analysis.poly_standing(pbook(ts, "before", f1, 0.60, 0.62), pbook(ts, "after", f2, 0.60, 0.62))
    assert live_analysis.poly_standing(pbook(ts, "before", f1, 0.60, 0.62), pbook(ts, "after", f2, 0.58, 0.62)) is None
    old = pbook(ts, "before", f1, 0.60, 0.62, clock_offset_s=-400 * 86400)   # book clock a year off
    assert live_analysis.poly_standing(old, pbook(ts, "after", f2, 0.60, 0.62)) is None


def test_am_settled_spx_options_are_ignored():
    rows = [{"venue": "yahoo_spx", "right": "C", "strike": 6700.0, "bid": 5.0, "ask": 5.2, "contract": "SPX261218C06700000"}]
    assert live_analysis.yahoo_chain(rows) is None
    rows[0]["contract"] = "SPXW261125C06700000"
    assert live_analysis.yahoo_chain(rows) is not None


def test_delay_needs_enough_data_and_is_in_minutes():
    idx = pd.date_range("2026-11-25 15:00", periods=60, freq="5min", tz="UTC")
    rng = pd.Series(range(60), index=idx).map(lambda i: math.sin(i * 0.9) + 0.3 * math.cos(i * 2.3))
    k = 6700 + rng.cumsum()
    y = k.shift(3)                                   # options trail Kalshi by 3 steps = 15 minutes
    assert live_analysis.measure_delay(k, y)[0] == 15
    assert live_analysis.measure_delay(k.iloc[:6], y.iloc[:6]) == (None, None)


def test_bundle_scoring_uses_real_sizes():
    br = [(-math.inf, 6674.99, None, 0.02, 0.0, 100.0), (6675.00, 6699.99, 0.40, 0.45, 7.0, 50.0),
          (6700.00, math.inf, 0.65, 0.70, 0.0, 50.0)]           # last bracket's bid shows no contracts
    out = live_analysis.score_bundles(br, 1.0)
    assert out["bundle_covers_every_close"] and out["bundle_yes_contracts"] == 50
    assert "bundle_no_net" not in out                          # one NO leg has nothing behind it


# ---------------------------------------------------------------- scorer: a whole day -------

def snapshot_rows(hhmm, day="2026-11-25", poly_after_bid=0.60):
    ts = utc(f"{hhmm}:00", day)
    f = lambda s: utc(f"{hhmm}:{s:02d}", day)
    rows = [pbook(ts, "before", f(1), 0.60, 0.62)]
    for k, yb, na in ((6670.0, 0.50, 0.55), (6700.0, 0.48, 0.50), (6730.0, 0.30, 0.68)):
        r = kbook(k, ts, f(2), yes=[[f"{yb:.4f}", "10.00"]], no=[[f"{na:.4f}", "10.00"]])
        r.update({"yes_bid": yb, "yes_ask": round(1 - na, 2)})
        rows.append(r)
    rows.append(pbook(ts, "after", f(3), poly_after_bid, 0.62))
    for first, last, b, a in ((None, 6699.9999, 0.45, 0.50), (6700, None, 0.45, 0.52)):
        st = "less" if first is None else "greater_or_equal"
        rows.append({"ts": ts, "venue": "kalshi_range", "ticker": f"R{first}", "fetched": f(4), "strike_type": st,
                     "floor_strike": first, "cap_strike": None if first is not None else 6700,
                     "yes_bid": b, "yes_ask": a, "yes_bid_size": 20.0, "yes_ask_size": 20.0})
    return rows


def test_live_day_end_to_end(monkeypatch, tmp_path):
    setup(monkeypatch, tmp_path)
    monkeypatch.setattr(live_analysis, "previous_close", lambda day: 6690.0)
    rows = snapshot_rows("10:00") + snapshot_rows("10:05", poly_after_bid=0.59) + snapshot_rows("09:00")
    write_day(tmp_path, "2026-11-25", rows)
    s = live_analysis.analyze_day("2026-11-25")
    assert s["snapshots"] == 2                                  # the 9:00 snapshot is before the open
    assert s["polymarket_standing_share"] == 0.5                # Polymarket moved during the 10:05 read
    assert s["cross_venue"]["executable_checked"] == 1
    assert s["bundle_all_yes"]["executable_checked"] == 2       # two brackets cover every close
    assert s["bundle_no_set"]["executable_checked"] == 2        # bids 0.45 + 0.45 < $1: checked, not profitable
    assert s["bundle_no_set"]["profitable_after_fees"] == 0
    assert s["yahoo_delay_minutes"] is None and s["options_indicative"]["indicative_checked"] == 0


def test_half_day_rows_after_1pm_are_dropped(monkeypatch, tmp_path):
    setup(monkeypatch, tmp_path)
    monkeypatch.setattr(live_analysis, "previous_close", lambda day: 6690.0)
    late = snapshot_rows("12:59", day="2026-11-27")
    for r in late:                                             # snapshot started 12:59, rows read after 1:00
        r["fetched"] = utc("13:00:30", "2026-11-27")
    write_day(tmp_path, "2026-11-27", snapshot_rows("12:55", day="2026-11-27") + late)
    s = live_analysis.analyze_day("2026-11-27")
    assert s["snapshots"] == 1
