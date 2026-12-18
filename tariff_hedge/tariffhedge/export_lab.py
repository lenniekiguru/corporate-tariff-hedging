"""Row files for the strategy-lab part of the dashboard.

    python -m tariffhedge.export_lab data/snapshot_2026-12-02.json out/dash
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np

from . import ladder, sim

HERE = Path(__file__).parent


def _code(*names):
    return [{"label": n, "value": (HERE / n).read_text(), "type": "code", "lang": "python"} for n in names]


def main(snapshot_path: str, out_dir: str):
    snap = json.load(open(snapshot_path))
    out = Path(out_dir)
    src = {"label": "Input", "value": f"{Path(snapshot_path).name}, pulled {snap['pulled_at_utc']}"}

    # 1. The LP ladder on real Aug 27 prices.
    lad = ladder.run(snap)
    cap = lad["with_market_caps"]
    rows = []
    for b in cap["buys"]:
        key = {"Aug 31": "aug31", "Sep 30": "sep30", "Oct 31": "oct31", "Dec 31": "dec31"}[b["contract"].split("by ")[1]]
        p = lad["prices"][key]
        rows.append({"contract": b["contract"].replace("NO: no", "No"), "price": p["no_paid"],
                     "contracts": b["contracts"], "cost": round(b["contracts"] * p["no_paid"]),
                     "status": "Paid $1" if key != "dec31" else f"Open, worth {cap['realized']['marks']['dec31']:.2f} now"})
    json.dump({"rows": rows, "meta": [src, *_code("ladder.py", "lp.py")]}, open(out / "ladder_buys.json", "w"), indent=1)

    # cost range the ladder locks in, for a deal on any day Aug 27 - Jan 1
    from datetime import date, timedelta
    q = {b["contract"].split("by ")[1]: b["contracts"] for b in cap["buys"]}
    ends = {"Aug 31": date(2026, 8, 31), "Sep 30": date(2026, 9, 30), "Oct 31": date(2026, 10, 31), "Dec 31": date(2026, 12, 31)}
    nets, unh, d = [], [], date(2026, 8, 27)
    while d <= date(2027, 1, 1):
        duty = (d - date(2026, 8, 22)).days * 10_000 / 30.4
        nets.append(duty + cap["premium"] - sum(q[k] for k, e in ends.items() if d > e)); unh.append(duty)
        d += timedelta(days=1)
    summary = [{"premium": round(cap["premium"]), "hedged_min": round(min(nets)), "hedged_max": round(max(nets)),
                "unhedged_min": round(min(unh)), "unhedged_max": round(max(unh)),
                "value_so_far": round(cap["realized"]["paid_or_marked_value"]), "net_gain_so_far": round(cap["net_gain_so_far"]),
                "share_offset_so_far": cap["share_of_duty_offset"], "guaranteed_share": cap["guaranteed_share"]}]
    json.dump({"rows": summary, "meta": [src, {"label": "Importer", "value": "$20k a month of covered Canadian goods, 50% tariff from Aug 22, 2026; deal day swept from Aug 27, 2026 to Jan 1, 2027"}, *_code("export_lab.py")]},
              open(out / "ladder_summary.json", "w"), indent=1)

    # 2. Monte Carlo strategy lab.
    meta_sim = {"label": "Model", "value": "20,000 seasons, 5 months, deal chance 15% a month, $10k duty a month, price noise calibrated to the deal markets (AR(1) on logit, phi 0.4, sigma 0.35), $10k cap per market"}
    r, (duty, res, tau) = sim.simulate()
    strat_rows = []
    for s in sim.STRATS:
        net = duty + res[s]["premium"] - res[s]["payout"]
        strat_rows.append({"strategy": sim.LABELS[s], "key": s, "mean_cost": round(r[s]["mean_cost"]),
                           "p_over_45k": round(float((net > 45_000).mean()), 3),
                           "variance_cut": round(r[s]["variance_cut"], 3),
                           "p95_cost": round(r[s]["p95"]),
                           "p_beats_no_hedge": round(r[s]["p_beats_no_hedge_when_tariff_lasts"], 3)})
    json.dump({"rows": strat_rows, "meta": [meta_sim, *_code("sim.py")]}, open(out / "sim_strategies.json", "w"), indent=1)

    curve = []
    for s in ["none", "roll", "long", "ladder", "timed"]:
        net = duty + res[s]["premium"] - res[s]["payout"]
        for x in range(20_000, 55_001, 1_000):
            curve.append({"strategy": sim.LABELS[s], "key": s, "cost": x, "p_over": round(float((net > x).mean()), 4)})
    json.dump({"rows": curve, "meta": [meta_sim, *_code("sim.py")]}, open(out / "sim_curve.json", "w"), indent=1)

    bias_rows = []
    for bias in [1.0, 1.5]:
        rb, _ = sim.simulate(bias=bias)
        for s in ["none", "roll", "ladder", "timed"]:
            bias_rows.append({"markets": "Priced fairly" if bias == 1.0 else "Overpricing deals by 50%", "strategy": sim.LABELS[s],
                              "key": s, "mean_cost": round(rb[s]["mean_cost"])})
    json.dump({"rows": bias_rows, "meta": [meta_sim, *_code("sim.py")]}, open(out / "sim_bias.json", "w"), indent=1)

    # 3. Spike buying on real prices.
    spike = []
    for m in snap["canada_deal"]["markets"]:
        p = np.array([x[1] for x in m["hist"]])
        sig = [i for i in range(5, len(p)) if p[i] - p[i - 5:i].mean() >= 0.08]
        if sig:
            spike.append({"market": f"Deal by {m['label']}?", "spike_days": len(sig),
                          "no_on_spikes": round(float(np.mean(1 - p[sig])), 3), "no_all_days": round(float(np.mean(1 - p[5:])), 3)})
    json.dump({"rows": spike, "meta": [src, {"label": "Rule", "value": "Spike day: Yes at least 8c above its 5-day average"}]}, open(out / "spike_real.json", "w"), indent=1)
    print(json.dumps({"summary": summary, "strats": strat_rows, "spike": spike, "bias": bias_rows}, indent=1))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
