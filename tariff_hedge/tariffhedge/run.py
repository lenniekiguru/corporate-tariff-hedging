"""Build every number the dashboard and slides use, from one snapshot file.

    python -m tariffhedge.run data/snapshot_2026-12-02.json out/results.json
"""
from __future__ import annotations

import json
import sys

from . import backtest
from .lp import Contract, cheapest_hedge, max_coverage


def december_hedge(snap: dict, monthly_goods=20_000, tariff_rate=0.50, budget=10_000) -> dict:
    """Live books on Dec 2: protect December for the Canadian-goods importer.

    States of the world by Dec 31:
      no_deal     - no US-Canada tariff deal at all (Section 338 stays)
      338_cut     - a deal that cuts Section 338 (importer's bill falls)
      other_deal  - a deal that lowers some other tariff, Section 338 stays
    """
    duty = monthly_goods * tariff_rate
    loss = {"no_deal": duty, "338_cut": 0.0, "other_deal": duty}
    states = list(loss)
    dec = next(m for m in snap["canada_deal"]["markets"] if m["key"] == "dec31")
    k = snap["kalshi_338_deal"]
    contracts = [
        Contract("Polymarket NO: no US-Canada deal by Dec 31", "Polymarket", ["no_deal"],
                 [tuple(l) for l in dec["no_asks"]], fee_rate=snap["canada_deal"]["fee_schedule"]["rate"]),
        Contract("Kalshi NO: no Section 338 deal in 2026", "Kalshi", ["no_deal", "other_deal"],
                 [(k["no_ask"], k["no_ask_size"])]),
    ]
    full = cheapest_hedge(contracts, states, loss)
    best = max_coverage(contracts, states, loss, budget)
    depth = {c.name: {"contracts": round(sum(s for _, s in c.levels), 1),
                      "cost_all": round(sum(p * s for p, s in c.levels), 2)} for c in contracts}
    return {"duty_at_risk": duty, "loss_by_state": loss, "budget": budget, "book_depth": depth,
            "full_cover": full.__dict__, "best_for_budget": best.__dict__}


def china_direct(snap: dict, quarterly_goods=500_000) -> dict:
    """The research pack's stylized China importer, priced on the Dec 31 bracket market."""
    br = {b["bracket"]: b for b in snap["china_rate_dec31"]["brackets"]}
    loss = {"5-15%": 0.0, "15-25%": 0.075 * quarterly_goods, "25-35%": 0.175 * quarterly_goods, "35%+": 0.275 * quarterly_goods}
    states = list(loss)
    contracts = [Contract(f"Polymarket YES: China rate {b}", "Polymarket", [b], [tuple(l) for l in br[b]["asks"]],
                          fees_enabled=False) for b in ["15-25%", "25-35%", "35%+"]]
    full = cheapest_hedge(contracts, states, loss)
    big = max_coverage(contracts, states, loss, budget=1e9)
    return {"loss_by_state": loss, "full_cover": full.__dict__, "everything_on_the_book": big.__dict__}


def dec31_buy_and_hold(snap: dict, entry_date="2026-08-25", slippage=0.01) -> dict:
    """One longer-dated alternative to rolling: buy NO on 'deal by Dec 31' once, hold."""
    dec = next(m for m in snap["canada_deal"]["markets"] if m["key"] == "dec31")
    d, yes = backtest._price_on(dec["hist"], entry_date)
    paid = 1 - yes + slippage
    now = 1 - dec["best_ask_yes"]  # what a NO holder could sell for today (1 - YES ask)
    return {"entry_date": d, "no_price_paid": round(paid, 3), "no_bid_now": round(now, 3),
            "mark_to_market_gain_per_dollar": round(now / paid - 1, 3),
            "pays_if_no_deal_by_dec31": round(1 / paid - 1, 3), "status": "open until Dec 31, 2026"}


def main(snapshot_path: str, out_path: str):
    snap = json.load(open(snapshot_path))
    base = backtest.run(snap)
    sens = []
    for budget in [2_500, 5_000, 10_000, 20_000, 40_000]:
        r = backtest.run(snap, monthly_budget=budget)
        sens.append({"monthly_budget": budget, **r["totals"]})
    full = backtest.run(snap, monthly_budget=None, cover_share=1.0)
    results = {
        "snapshot": snapshot_path, "pulled_at_utc": snap["pulled_at_utc"],
        "backtest": base,
        "budget_sensitivity": sens,
        "full_cover_attempt": full,
        "direct_contracts": backtest.direct_contracts_report(snap),
        "dec31_buy_and_hold": dec31_buy_and_hold(snap),
        "december_hedge": december_hedge(snap),
        "china_direct": china_direct(snap),
        "sp500_baseline": snap["sp500_baseline"],
        "canada_deal_hist": {m["key"]: m["hist"] for m in snap["canada_deal"]["markets"]},
    }
    json.dump(results, open(out_path, "w"), indent=1, default=str)
    return results


if __name__ == "__main__":
    r = main(sys.argv[1], sys.argv[2])
    t = r["backtest"]["totals"]
    print(json.dumps(t, indent=1))
