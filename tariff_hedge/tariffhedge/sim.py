"""Monte Carlo strategy lab: how often does each tariff hedge succeed?

Model (one tariff season, T months, daily steps):
- A deal ends the tariff at a random time with monthly probability h (exponential
  arrival). Until then the importer pays duty D a month.
- Polymarket lists "deal by end of month j?" for j = 1..T. Its fair Yes price on day t
  is 1 - exp(-lam_m (end_j - t)), where lam_m is the market's hazard (bias = lam_m / lam).
- Prices are noisy: logit(price) = logit(fair) + e_t, with e_t an AR(1) shock shared by
  all months, phi = 0.4 and sigma = 0.35. That matches the deal markets' daily logit moves
  (sd 0.415, lag-1 autocorrelation of changes -0.3; spikes of 8c+ fell 12c on average
  within 3 days, in 9 of 14 cases).
- Buying "No" costs 1 - Yes + 1c plus the 0.01 taker fee. A maker order fills at
  1 - Yes - 0.5c with probability 0.7 a day, no fee.
- Capacity: at most `cap` dollars per market (10% of a typical market's lifetime volume).

Strategies:
  none     no hedge
  roll     $budget on "No deal by end of this month" at each month start
  long     one "No deal by end of month T", sized to pay T*D, bought day 0
  ladder   D contracts of each "No deal by end of month j" on day 0 (the LP's answer:
           payout matches the duty already paid whenever the deal comes)
  timed    the ladder bought in chunks on spike days in the first 10 days (Yes 8c+ above
           its 5-day mean), the rest on day 10
  maker    timed, with maker orders
"""
from __future__ import annotations

import numpy as np

STRATS = ["none", "roll", "long", "ladder", "timed", "maker"]
LABELS = {"none": "No hedge", "roll": "Monthly roll ($5k a month)", "long": "One long contract",
          "ladder": "LP ladder", "timed": "Ladder + buy on spikes", "maker": "Ladder + spikes + limit orders"}


def _expit(x):
    return 1 / (1 + np.exp(-x))


def _logit(p):
    p = np.clip(p, 1e-4, 1 - 1e-4)
    return np.log(p / (1 - p))


def simulate(n=20_000, months=5, h=0.15, bias=1.0, D=10_000, budget=5_000, cap=10_000,
             phi=0.4, sigma=0.35, slip=0.01, fee=0.01, spike=0.08, window=10, maker_fill=0.7, seed=7):
    rng = np.random.default_rng(seed)
    days = 30 * months
    lam = -np.log(1 - h) / 30
    lam_m = lam * bias
    tau = rng.exponential(1 / lam, n)                      # deal day
    ends = 30 * np.arange(1, months + 1)                   # market expiries
    # shared AR(1) noise path
    e = np.zeros((n, days + 1))
    eps = rng.normal(0, sigma, (n, days + 1))
    e[:, 0] = eps[:, 0] / np.sqrt(1 - phi ** 2)
    for t in range(1, days + 1):
        e[:, t] = phi * e[:, t - 1] + eps[:, t]

    def yes_price(j, t):
        fair = 1 - np.exp(-lam_m * np.maximum(ends[j] - t, 0.01))
        return _expit(_logit(fair) + e[:, t])

    def taker_cost(no):
        return no + slip + fee * no * (1 - no)

    duty = D * np.minimum(tau, days) / 30
    pays = {j: (tau > ends[j]).astype(float) for j in range(months)}
    res = {s: {"premium": np.zeros(n), "payout": np.zeros(n)} for s in STRATS}

    # roll: each month start, if no deal yet, spend `budget` on that month's "No"
    for j in range(months):
        t0 = 30 * j
        alive = tau > t0
        c = taker_cost(1 - yes_price(j, t0))
        stake = np.minimum(budget, cap)
        q = stake / c
        res["roll"]["premium"] += alive * stake
        res["roll"]["payout"] += alive * q * pays[j]

    # long: pay T*D if no deal by month T
    c = taker_cost(1 - yes_price(months - 1, 0))
    q = np.minimum(months * D, cap / c)
    res["long"]["premium"] += q * c
    res["long"]["payout"] += q * pays[months - 1]

    # ladder: D contracts of every month's "No" on day 0 (capped)
    for j in range(months):
        c = taker_cost(1 - yes_price(j, 0))
        q = np.minimum(D, cap / c)
        res["ladder"]["premium"] += q * c
        res["ladder"]["payout"] += q * pays[j]

    # timed and maker: buy the ladder in chunks on spike days within the window
    for strat in ("timed", "maker"):
        for j in range(months):
            target = np.full(n, float(D))
            bought = np.zeros(n); spent = np.zeros(n)
            hist = [yes_price(j, t) for t in range(window + 1)]
            for t in range(window + 1):
                y = hist[t]
                alive = tau > t
                ref = np.mean(hist[max(0, t - 5):t], axis=0) if t >= 1 else y
                signal = (y - ref >= spike) & alive
                last = (t == window) & alive
                want = np.where(last, target - bought, np.where(signal, np.minimum(target / 2, target - bought), 0))
                if strat == "maker":
                    filled = rng.random(n) < maker_fill
                    px_m = np.maximum(0.01, 1 - y - 0.005)
                    px = np.where(filled | ~last, px_m, taker_cost(1 - y))
                    want = np.where(filled | last, want, 0)
                else:
                    px = taker_cost(1 - y)
                    if t == window:
                        pass
                room = np.maximum(0, cap - spent) / px
                q = np.minimum(want, room)
                bought += q; spent += q * px
            res[strat]["premium"] += spent
            res[strat]["payout"] += bought * pays[j]

    out = {}
    base = duty
    for s in STRATS:
        net = duty + res[s]["premium"] - res[s]["payout"]
        cover = np.divide(res[s]["payout"], duty, out=np.zeros(n), where=duty > 0)
        out[s] = {
            "label": LABELS[s],
            "mean_cost": float(net.mean()), "sd_cost": float(net.std()),
            "p05": float(np.percentile(net, 5)), "p95": float(np.percentile(net, 95)),
            "worst": float(net.max()),
            "mean_premium": float(res[s]["premium"].mean()),
            "p_payout": float((res[s]["payout"] > 0).mean()),
            "p_cover_half": float((cover >= 0.5).mean()),
            "p_beats_no_hedge_when_tariff_lasts": float(((net < base) & (tau > 60)).mean() / max((tau > 60).mean(), 1e-9)),
            "variance_cut": float(1 - net.var() / base.var()) if s != "none" else 0.0,
        }
    out["_meta"] = {"n": n, "months": months, "h": h, "bias": bias, "D": D, "budget": budget, "cap": cap,
                    "phi": phi, "sigma": sigma, "p_no_deal_all_season": float((tau > days).mean())}
    return out, (duty, res, tau)


def grid(**kw):
    rows = []
    for h in [0.05, 0.10, 0.15, 0.25, 0.35]:
        for bias in [1.0, 1.5]:
            r, _ = simulate(h=h, bias=bias, **kw)
            for s in STRATS:
                rows.append({"h": h, "bias": bias, "strategy": r[s]["label"], "key": s,
                             "mean_cost": round(r[s]["mean_cost"]), "p95": round(r[s]["p95"]),
                             "variance_cut": round(r[s]["variance_cut"], 3)})
    return rows
