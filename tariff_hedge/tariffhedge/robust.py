"""Was Aug 27 a lucky start? Rebuild the ladder on every day from Aug 22 to Nov 30.

On entry day t the duty already paid is sunk, so we insure only the duty still
to come. States are the month the deal arrives (from t's month to December, plus
"no deal in 2026"). Same convention as ladder.py: a deal in month k stops duty
from the start of month k, so a deal in the current month costs nothing more.

Contracts available on day t: every monthly "No deal by <month end>" market
that already trades on t and has not ended, priced at that day's close plus a
1c slippage, capped at 10% of the market's lifetime volume.
"""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

from .lp import Contract, cheapest_hedge, max_coverage

MONTHS = [(8, "Aug"), (9, "Sep"), (10, "Oct"), (11, "Nov"), (12, "Dec")]
MKT_MONTH = {"aug31": 8, "sep30": 9, "oct31": 10, "nov30": 11, "dec31": 12}
START = dt.date(2026, 8, 22)
YEAR_END = dt.date(2027, 1, 1)


def _days_in(m: int) -> int:
    nxt = dt.date(2026 + (m == 12), 1 if m == 12 else m + 1, 1)
    return (nxt - dt.date(2026, m, 1)).days


def duty_between(a: dt.date, b: dt.date, D: float) -> float:
    total, d = 0.0, max(a, START)
    while d < b:
        total += D / _days_in(d.month)
        d += dt.timedelta(days=1)
    return total


def price_on_or_before(hist, day: str):
    last = None
    for d, p in hist:
        if d <= day:
            last = (d, p)
        else:
            break
    return last


def states_for(t: dt.date) -> list[str]:
    return [f"deal_{name.lower()}" for m, name in MONTHS if m >= t.month] + ["no_deal_2026"]


def losses_for(t: dt.date, D: float) -> dict:
    out = {}
    for m, name in MONTHS:
        if m < t.month:
            continue
        out[f"deal_{name.lower()}"] = 0.0 if m == t.month else duty_between(t, dt.date(2026, m, 1), D)
    out["no_deal_2026"] = duty_between(t, YEAR_END, D)
    return out


def contracts_for(snap, t: dt.date, slippage=0.01, cap_share=0.10, caps=True):
    rate = snap["canada_deal"]["fee_schedule"]["rate"]
    states = states_for(t)
    out = []
    for m in snap["canada_deal"]["markets"]:
        j = MKT_MONTH[m["key"]]
        if j < t.month or m["created"] > t.isoformat():
            continue
        hit = price_on_or_before(m["hist"], t.isoformat())
        if hit is None or (t.isoformat() > m["end_utc"][:10]):
            continue
        no = min(0.99, 1 - hit[1] + slippage)
        pays = [s for s in states if s == "no_deal_2026" or MONTHS_INDEX[s] > j]
        size = cap_share * m["volume_usd"] / no if caps else 1e9
        out.append(Contract(f"No deal by {m['label']}", "Polymarket", pays, [(no, size)], fee_rate=rate))
    return out


MONTHS_INDEX = {f"deal_{n.lower()}": m for m, n in MONTHS}


def hedged_range(res, loss, premium):
    costs = [premium + loss[s] - res.payout_by_state.get(s, 0.0) for s in loss]
    return min(costs), max(costs)


def run(snap, monthly_goods=20_000, tariff=0.5, first="2026-08-22", last="2026-11-30"):
    D = monthly_goods * tariff
    rows = []
    t = dt.date.fromisoformat(first)
    while t <= dt.date.fromisoformat(last):
        states, loss = states_for(t), losses_for(t, D)
        full_c = contracts_for(snap, t, caps=False)
        if not full_c:
            t += dt.timedelta(days=1)
            continue
        full = cheapest_hedge(full_c, states, loss)
        capped = max_coverage(contracts_for(snap, t, caps=True), states, loss, budget=1e9)
        row = {"day": t.isoformat(), "markets": len(full_c), "duty_to_come_max": round(loss["no_deal_2026"]),
               "unhedged_min": 0, "unhedged_max": round(loss["no_deal_2026"])}
        if full.status.startswith("covered"):
            prem = full.cost + full.fees
            lo, hi = hedged_range(full, loss, prem)
            row.update(full_premium=round(prem), full_min=round(lo), full_max=round(hi),
                       premium_per_dollar=round(prem / loss["no_deal_2026"], 3))
        else:
            row.update(full_premium=None)
        cprem = capped.cost + capped.fees
        clo, chi = hedged_range(capped, loss, cprem)
        row.update(capped_share=round(capped.worst_case_coverage or 0, 3), capped_premium=round(cprem),
                   capped_min=round(clo), capped_max=round(chi))
        rows.append(row)
        t += dt.timedelta(days=1)
    return rows


def summarize(rows):
    full = [r for r in rows if r.get("full_premium") is not None]
    width_u = [r["unhedged_max"] - r["unhedged_min"] for r in full]
    width_h = [r["full_max"] - r["full_min"] for r in full]
    shrink = [1 - h / u for h, u in zip(width_h, width_u) if u > 0]
    return {"days_tested": len(rows), "days_full_cover_possible": len(full),
            "range_shrink_min": round(min(shrink), 3), "range_shrink_median": round(sorted(shrink)[len(shrink) // 2], 3),
            "premium_per_dollar_min": min(r["premium_per_dollar"] for r in full),
            "premium_per_dollar_max": max(r["premium_per_dollar"] for r in full),
            "capped_share_min": min(r["capped_share"] for r in rows),
            "capped_share_median": sorted(r["capped_share"] for r in rows)[len(rows) // 2]}


if __name__ == "__main__":
    snap = json.load(open(Path(__file__).resolve().parents[1] / "data" / "snapshot_2026-12-02.json"))
    rows = run(snap)
    out = Path(__file__).resolve().parents[1] / "out"
    (out / "robust.json").write_text(json.dumps({"rows": rows, "summary": summarize(rows)}, indent=1))
    print(json.dumps(summarize(rows), indent=1))
    for r in rows[::7]:
        print(r)
