"""Write the row files the dashboard reads (one JSON file per dataset).

    python -m tariffhedge.export_dashboard data/snapshot_2026-12-02.json out/dash
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from . import backtest, run

HERE = Path(__file__).parent


def _code(*names):
    return [{"label": n, "value": (HERE / n).read_text(), "type": "code", "lang": "python"} for n in names]


def main(snapshot_path: str, out_dir: str):
    snap = json.load(open(snapshot_path))
    out = Path(out_dir); out.mkdir(parents=True, exist_ok=True)
    src = {"label": "Input", "value": f"{Path(snapshot_path).name} (Polymarket Gamma/CLOB and Kalshi Trade API, pulled {snap['pulled_at_utc']})"}
    mk = {m["key"]: m for m in snap["canada_deal"]["markets"]}

    # 1. One row per hedged month: the inputs the page's calculator uses.
    months = []
    for m in backtest.SCHEDULE:
        mkt = mk[m.market_key]
        d, yes = backtest._price_on(mkt["hist"], m.entry_date)
        months.append({
            "period": m.label, "market": f"Deal by {mkt['label']}?", "entry_date": d,
            "yes_price": yes, "result": mkt["result"], "volume_usd": mkt["volume_usd"],
            "days_in_force": m.days_tariff_in_force, "days_in_period": m.days_in_period,
            "market_end_utc": mkt["end_utc"], "resolved_onchain_utc": mkt["closed_utc"],
            "hours_to_resolution": backtest._hours(mkt["end_utc"], mkt["closed_utc"]),
            "fee_rate": snap["canada_deal"]["fee_schedule"]["rate"],
        })
    json.dump({"rows": months, "meta": [src, *_code("backtest.py")]}, open(out / "months.json", "w"), indent=1)

    # 2. Daily YES prices of each monthly deal market (long format).
    prices = [{"date": d, "market": f"Deal by {mk[k]['label']}?", "yes": p}
              for k in ["aug31", "sep30", "oct31", "nov30", "dec31"] for d, p in mk[k]["hist"]]
    json.dump({"rows": prices, "meta": [src, {"label": "Note", "value": "Daily prices-history points (mid/last), not executable asks."}]},
              open(out / "deal_prices.json", "w"), indent=1)

    # 3. Contracts that name the tariff itself.
    json.dump({"rows": backtest.direct_contracts_report(snap), "meta": [src]}, open(out / "direct.json", "w"), indent=1)

    # 4. Today's hedge from live books (the LP).
    dec = run.december_hedge(snap)
    best = dec["best_for_budget"]
    lp_rows = [{"item": "Duty at risk in December", "value": dec["duty_at_risk"], "unit": "usd"},
               {"item": "Budget", "value": dec["budget"], "unit": "usd"},
               {"item": "Polymarket NO contracts in the lowest 8 ask levels", "value": dec["book_depth"]["Polymarket NO: no US-Canada deal by Dec 31"]["contracts"], "unit": "contracts"},
               {"item": "Kalshi NO contracts on the book", "value": dec["book_depth"]["Kalshi NO: no Section 338 deal in 2026"]["contracts"], "unit": "contracts"},
               {"item": "Spent (lowest 8 ask levels)", "value": round(best["cost"] + best["fees"], 2), "unit": "usd"},
               {"item": "Pays if no deal at all", "value": round(best["payout_by_state"]["no_deal"], 2), "unit": "usd"},
               {"item": "Pays if a deal skips Section 338", "value": round(best["payout_by_state"]["other_deal"], 2), "unit": "usd"},
               {"item": "Share of December duty covered if no deal", "value": round(best["coverage_by_state"]["no_deal"], 4), "unit": "share"},
               {"item": "Guaranteed share in every bad state", "value": round(best["worst_case_coverage"], 4), "unit": "share"}]
    json.dump({"rows": lp_rows, "meta": [src, *_code("lp.py", "run.py")]}, open(out / "dec_lp.json", "w"), indent=1)

    # 5. China direct contract depth.
    china = run.china_direct(snap)
    every = china["everything_on_the_book"]
    rows = []
    for b in snap["china_rate_dec31"]["brackets"]:
        rows.append({"bracket": b["bracket"], "bid": b["bid"], "ask": b["ask"], "volume_usd": b["volume_usd"],
                     "contracts_on_book": round(sum(s for _, s in b["asks"]), 1),
                     "importer_loss_usd": china["loss_by_state"].get(b["bracket"], 0),
                     "share_covered_by_8_ask_levels": (round(every["coverage_by_state"][b["bracket"]], 4) if every["coverage_by_state"].get(b["bracket"]) is not None else None)})
    json.dump({"rows": rows, "meta": [src, {"label": "Importer", "value": "$500k a quarter of China List 3 goods; loss = extra points x $500k (research pack example)"}, *_code("run.py")]},
              open(out / "china.json", "w"), indent=1)

    # 6. S&P baseline scorecard and live funnel.
    sp = snap["sp500_baseline"]
    score = [
        {"metric": "Does traditional finance hedge it?", "sp500": "Yes (options, futures)", "tariffs": "No (insurance excludes the duty)"},
        {"metric": "Same settlement number on every venue?", "sp500": "Yes, one official close", "tariffs": "No (general vs product-list, Aug 19 vs Aug 22)"},
        {"metric": "Price gap between venues", "sp500": "1.4c, under ~2c of fees", "tariffs": "Spreads of 4c (China, Polymarket) to 73c (Section 338 deal, Kalshi)"},
        {"metric": "Contract that names the risk paid when it hit?", "sp500": "n/a", "tariffs": "No: 3 of 3 paid $0"},
        {"metric": "'No deal' contract paid while the tariff hit?", "sp500": "n/a", "tariffs": "Yes: 4 of 4 months"},
    ]
    json.dump({"rows": score, "meta": [src]}, open(out / "scorecard.json", "w"), indent=1)
    funnel = [{"date": d, "under_1": v[0], "after_fees": v[1], "after_rounding": v[2]} for d, v in sp["live_funnel"].items()]
    json.dump({"rows": funnel, "meta": [{"label": "Input", "value": "Our live S&P recorder, 10-second reads, 2,259 to 2,337 reads a day"}]},
              open(out / "sp_funnel.json", "w"), indent=1)
    print("wrote", sorted(p.name for p in out.iterdir()))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
