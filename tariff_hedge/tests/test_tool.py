import json
from pathlib import Path

from tariffhedge import backtest
from tariffhedge.fees import kalshi_fee, polymarket_fee
from tariffhedge.lp import Contract, cheapest_hedge, max_coverage

SNAP = json.load(open(Path(__file__).parents[1] / "data" / "snapshot_2026-12-02.json"))


def test_kalshi_fee_rounds_up_per_order():
    # 0.07 * 1 * 0.5 * 0.5 = 0.0175 -> 2 cents
    assert kalshi_fee(1, 0.5) == 0.02
    assert kalshi_fee(100, 0.5) == 1.75


def test_polymarket_fee():
    assert abs(polymarket_fee(100, 0.8, 0.01) - 0.16) < 1e-9
    assert polymarket_fee(100, 0.8, 0.01, enabled=False) == 0


def test_lp_reproduces_sp500_dollar_basket():
    # Our S&P worked example: three Kalshi contracts covering every close cost $1.00 at the asks.
    states = ["below", "middle", "above"]
    cs = [Contract("NO >= 7050", "Kalshi", ["below"], [(0.31, 1000)]),
          Contract("YES 7050-7074.99", "Kalshi", ["middle"], [(0.08, 1000)]),
          Contract("YES >= 7075", "Kalshi", ["above"], [(0.61, 1000)])]
    r = cheapest_hedge(cs, states, {s: 1.0 for s in states})
    assert abs(r.cost - 1.00) < 1e-9
    assert r.fees == 0.05  # 1-lot each: 2c + 1c + 2c after rounding up -> $1.05 total


def test_lp_walks_the_book_and_reports_thin_books():
    cs = [Contract("NO", "Polymarket", ["no_deal"], [(0.8, 100), (0.9, 100)], fee_rate=0.0)]
    r = cheapest_hedge(cs, ["no_deal", "deal"], {"no_deal": 150, "deal": 0})
    assert abs(r.cost - (80 + 45)) < 1e-6
    r2 = cheapest_hedge(cs, ["no_deal", "deal"], {"no_deal": 500, "deal": 0})
    assert r2.status.startswith("infeasible")
    r3 = max_coverage(cs, ["no_deal", "deal"], {"no_deal": 500, "deal": 0}, budget=1e6)
    assert abs(r3.worst_case_coverage - 0.4) < 1e-6


def test_backtest_hedge_paid_every_month_the_tariff_stayed():
    r = backtest.run(SNAP)
    assert all(row["result"] == "No" and row["gain"] > 0 for row in r["rows"])
    assert r["totals"]["extra_duty"] > 30_000


def test_direct_contracts_paid_nothing():
    assert all(c["paid"] == 0 for c in backtest.direct_contracts_report(SNAP))


def test_ladder_matches_the_loss_staircase():
    from tariffhedge import ladder
    r = ladder.run(SNAP)
    assert r["with_market_caps"]["guaranteed_share"] == 1.0
    assert 20_000 < r["with_market_caps"]["premium"] < 26_000


def test_simulation_ladder_cuts_risk():
    from tariffhedge import sim
    r, _ = sim.simulate(n=4000)
    assert r["ladder"]["variance_cut"] > 0.8
    assert r["ladder"]["p95"] < r["none"]["p95"]


def test_ladder_holds_up_across_start_dates():
    from tariffhedge import robust
    rows = robust.run(SNAP, first="2026-08-27", last="2026-10-31")
    shares = [r["capped_share"] for r in rows]
    assert len(rows) >= 60
    assert sum(s >= 0.9 for s in shares) / len(shares) > 0.8
