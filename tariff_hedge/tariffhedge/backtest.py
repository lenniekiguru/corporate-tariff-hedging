"""Backtest: insure the deal, not the tariff.

A small importer of Canadian goods covered by the 50% Section 338 tariff (in force
from 12:01 AM Aug 22, 2026) buys "No" on Polymarket's monthly "US-Canada agreement
to lower tariffs by <month end>?" market at the start of each month. "No" pays $1
for every month the tariff survives without a deal; if a deal is announced, the
hedge loses what it cost, but the tariff bill falls.

Entry prices are Polymarket daily price-history points (mid/last), plus a slippage
allowance to approximate the ask, plus the taker fee from the market's feeSchedule.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
from datetime import date

from .fees import polymarket_fee

TARIFF_START = date(2026, 8, 22)


@dataclass
class Month:
    label: str
    market_key: str
    entry_date: str
    days_tariff_in_force: int
    days_in_period: int


SCHEDULE = [
    Month("Aug 22-31", "aug31", "2026-08-19", 10, 31),   # market opened Aug 18; buy before the tariff starts
    Month("September", "sep30", "2026-09-01", 30, 30),
    Month("October",   "oct31", "2026-10-01", 31, 31),
    Month("November",  "nov30", "2026-11-02", 30, 30),   # first price point in November
]


def _price_on(hist: list, day: str) -> tuple[str, float]:
    for d, p in hist:
        if d >= day:
            return d, p
    raise ValueError(f"no price on or after {day}")


def run(snapshot: dict, monthly_goods: float = 20_000, tariff_rate: float = 0.50,
        monthly_budget: float | None = 10_000, cover_share: float | None = None,
        slippage: float = 0.01, max_share_of_volume: float = 0.10) -> dict:
    """monthly_budget: dollars put on "No" each month (capital comes back at settlement).
    cover_share: alternatively, size the hedge so its gain offsets this share of the month's duty.
    max_share_of_volume: flag a month as unfillable if the trade needs more than this share of
    the market's lifetime volume (a rough liquidity check, not a model of the book)."""
    mk = {m["key"]: m for m in snapshot["canada_deal"]["markets"]}
    fee_rate = snapshot["canada_deal"]["fee_schedule"]["rate"]
    rows, tot_duty, tot_gain, tot_gain_fillable = [], 0.0, 0.0, 0.0
    for m in SCHEDULE:
        mkt = mk[m.market_key]
        d, yes = _price_on(mkt["hist"], m.entry_date)
        no_price = min(0.99, 1 - yes + slippage)
        fee = polymarket_fee(1, no_price, fee_rate)
        unit = no_price + fee
        duty = monthly_goods * tariff_rate * m.days_tariff_in_force / m.days_in_period
        if cover_share is not None:
            n = cover_share * duty / (1 - unit)
            outlay = n * unit
        else:
            outlay = monthly_budget
            n = outlay / unit
        paid = 1.0 if mkt["result"] == "No" else 0.0
        payout = n * paid
        gain = payout - outlay
        volume_needed = outlay  # dollars traded
        fillable = volume_needed <= max_share_of_volume * mkt["volume_usd"]
        rows.append({
            "period": m.label, "market": f"Deal by {mkt['label']}?", "entry_date": d,
            "yes_price": yes, "no_price_paid": round(no_price, 4), "fee_per_contract": round(fee, 5),
            "contracts": round(n), "outlay": round(outlay, 2), "result": mkt["result"],
            "payout": round(payout, 2), "gain": round(gain, 2), "extra_duty": round(duty, 2),
            "share_of_duty_offset": round(gain / duty, 3) if duty else None,
            "market_lifetime_volume": mkt["volume_usd"],
            "share_of_lifetime_volume": round(volume_needed / mkt["volume_usd"], 3),
            "fillable": fillable,
            "hours_end_to_onchain_resolution": _hours(mkt.get("end_utc"), mkt.get("closed_utc")),
        })
        tot_duty += duty; tot_gain += gain
        if fillable:
            tot_gain_fillable += gain
    # The other path: what if the deal had come in a given month instead?
    counterfactual = []
    for i, r in enumerate(rows):
        months_left = len(rows) - i - 1
        duty_avoided = sum(x["extra_duty"] for x in rows[i + 1:])
        counterfactual.append({
            "deal_announced_in": r["period"], "hedge_loses": r["outlay"],
            "later_duty_avoided": round(duty_avoided, 2), "months_of_relief": months_left,
        })
    return {
        "assumptions": {"monthly_goods": monthly_goods, "tariff_rate": tariff_rate, "monthly_budget": monthly_budget,
                        "cover_share": cover_share, "slippage": slippage, "fee_rate": fee_rate,
                        "max_share_of_volume": max_share_of_volume, "tariff_start": str(TARIFF_START)},
        "rows": rows,
        "totals": {"extra_duty": round(tot_duty, 2), "hedge_gain": round(tot_gain, 2),
                   "hedge_gain_fillable_months": round(tot_gain_fillable, 2),
                   "share_offset_all": round(tot_gain / tot_duty, 3),
                   "share_offset_fillable": round(tot_gain_fillable / tot_duty, 3)},
        "if_deal_had_happened": counterfactual,
    }


def _hours(a: str | None, b: str | None):
    if not a or not b:
        return None
    from datetime import datetime
    f = lambda s: datetime.fromisoformat(s.replace("Z", "+00:00"))
    return round((f(b) - f(a)).total_seconds() / 3600, 1)


def direct_contracts_report(snapshot: dict) -> list[dict]:
    """What the contracts that name the tariff itself would have paid an importer."""
    return [
        {"contract": snapshot["kalshi_338_takes_effect"]["title"], "venue": "Kalshi",
         "paid": 0.0, "why": snapshot["kalshi_338_takes_effect"]["what_happened"]},
        {"contract": "Tariff increase on Canada in effect by Dec 31, 2026?", "venue": "Polymarket",
         "paid": 0.0, "why": snapshot["polymarket_canada_increase"]["what_happened"]},
        {"contract": "U.S. tariff rate on China on Dec 31, 2026 (15-25% or higher)", "venue": "Polymarket",
         "paid": 0.0, "why": "Settles Dec 31, 2026 on the general rate; the Nov 25 proposal cannot take effect before Feb 2027, and product-list duties are excluded."},
    ]
