"""The tariff insurance ladder, priced by our LP on real prices.

States are the month a deal arrives. A business that pays duty D each month
until a deal loses L(k) = duty paid before a deal in month k. A "No deal by
end of month j" contract pays $1 in every state k > j. So a ladder of those
contracts can match the loss staircase month by month, and the LP finds the
cheapest ladder (or the most coverage the order books allow).

Real-price test: build the ladder on Aug 27, 2026, the first day the Sep 30 and
Oct 31 markets traded, with the 50% Section 338 tariff in force since Aug 22.
"""
from __future__ import annotations

from .backtest import _price_on
from .lp import Contract, cheapest_hedge, max_coverage

STATES = ["deal_aug", "deal_sep", "deal_oct", "deal_nov", "deal_dec", "no_deal_2026"]


def loss_staircase(monthly_duty: float) -> dict:
    aug = monthly_duty * 10 / 31  # Aug 22-31
    return {"deal_aug": 0.0, "deal_sep": aug, "deal_oct": aug + monthly_duty,
            "deal_nov": aug + 2 * monthly_duty, "deal_dec": aug + 3 * monthly_duty,
            "no_deal_2026": aug + 4 * monthly_duty}


def ladder_contracts(snap: dict, day: str, slippage=0.01, cap_share=0.10, caps=True):
    mk = {m["key"]: m for m in snap["canada_deal"]["markets"]}
    pays = {"aug31": STATES[1:], "sep30": STATES[2:], "oct31": STATES[3:], "dec31": STATES[5:]}
    rate = snap["canada_deal"]["fee_schedule"]["rate"]
    out, prices = [], {}
    for key, states in pays.items():
        d, yes = _price_on(mk[key]["hist"], day)
        no = min(0.99, 1 - yes + slippage)
        size = (cap_share * mk[key]["volume_usd"]) / no if caps else 1e9
        prices[key] = {"date": d, "yes": yes, "no_paid": round(no, 3), "max_contracts": round(size)}
        out.append(Contract(f"NO: no deal by {mk[key]['label']}", "Polymarket", states, [(no, size)], fee_rate=rate))
    return out, prices


def realized(result, snap, prices) -> dict:
    """Deal never came in Aug-Nov: the Aug, Sep, Oct contracts paid $1; Dec 31 is open (marked at 1 - Yes ask)."""
    dec = next(m for m in snap["canada_deal"]["markets"] if m["key"] == "dec31")
    mark = {"aug31": 1.0, "sep30": 1.0, "oct31": 1.0, "dec31": round(1 - dec["best_ask_yes"], 3)}
    value = 0.0
    for b in result.buys:
        key = {"Aug 31": "aug31", "Sep 30": "sep30", "Oct 31": "oct31", "Dec 31": "dec31"}[b["contract"].split("by ")[1]]
        value += b["contracts"] * mark[key]
    return {"paid_or_marked_value": round(value, 2), "marks": mark}


def run(snap: dict, monthly_goods=20_000, tariff=0.5, day="2026-08-27", budget=None) -> dict:
    D = monthly_goods * tariff
    loss = loss_staircase(D)
    contracts, prices = ladder_contracts(snap, day, caps=False)
    full = cheapest_hedge(contracts, STATES, loss)
    capped_c, _ = ladder_contracts(snap, day, caps=True)
    capped = max_coverage(capped_c, STATES, loss, budget=budget or 1e9)
    duty_through_nov = loss["deal_dec"]
    out = {"day": day, "monthly_duty": D, "loss_by_state": loss, "prices": prices,
           "full_cover": {"premium": round(full.cost + full.fees, 2),
                          "buys": [{"contract": b["contract"], "contracts": round(b["contracts"])} for b in full.buys],
                          "realized": realized(full, snap, prices)},
           "with_market_caps": {"premium": round(capped.cost + capped.fees, 2),
                                "guaranteed_share": round(capped.worst_case_coverage, 3),
                                "buys": [{"contract": b["contract"], "contracts": round(b["contracts"])} for b in capped.buys],
                                "realized": realized(capped, snap, prices)},
           "duty_aug22_to_nov30": round(duty_through_nov, 2)}
    for k in ("full_cover", "with_market_caps"):
        r = out[k]
        r["net_gain_so_far"] = round(r["realized"]["paid_or_marked_value"] - r["premium"], 2)
        r["share_of_duty_offset"] = round(r["net_gain_so_far"] / duty_through_nov, 3)
    return out
