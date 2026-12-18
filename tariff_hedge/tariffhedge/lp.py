"""The hedge linear program.

Same idea as our S&P "cheapest $1 basket" LP, with the $1 swapped for what the
business loses in each state of the world:

    minimise   sum_j (ask_j + fee_j) * x_j
    subject to sum_j A[s, j] * x_j >= L[s]   for every state s
               0 <= x_j <= size_j             (only what the book shows)

Each price level of each order book is its own column, so the LP walks the book.
When the book is too thin to cover L in every state, `max_coverage` instead finds
the basket that covers the largest guaranteed share of the loss for a given budget:

    maximise   t
    subject to sum_j A[s, j] * x_j >= t * L[s]   for states with L[s] > 0
               sum_j cost_j * x_j <= budget
               0 <= x_j <= size_j,  0 <= t <= 1
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from scipy.optimize import linprog

from .fees import fee_per_contract, kalshi_fee


@dataclass
class Contract:
    name: str            # e.g. "Polymarket NO: no US-Canada deal by Dec 31"
    venue: str           # "Polymarket" or "Kalshi"
    pays_in: list[str]   # states where this contract pays $1
    levels: list[tuple[float, float]]  # (ask price, size) from the order book
    fee_rate: float | None = None
    fees_enabled: bool = True


@dataclass
class HedgeResult:
    status: str
    cost: float
    fees: float
    buys: list[dict] = field(default_factory=list)
    payout_by_state: dict = field(default_factory=dict)
    coverage_by_state: dict = field(default_factory=dict)
    worst_case_coverage: float | None = None


def _columns(contracts: list[Contract], states: list[str]):
    cols = []
    for c in contracts:
        for price, size in c.levels:
            fee = fee_per_contract(c.venue, price, c.fee_rate, c.fees_enabled)
            cols.append({"contract": c, "price": price, "size": size, "unit_cost": price + fee, "fee": fee})
    A = np.array([[1.0 if s in col["contract"].pays_in else 0.0 for col in cols] for s in states])
    return cols, A


def _summarise(cols, A, x, states, loss, status) -> HedgeResult:
    buys, cost, fees = {}, 0.0, 0.0
    for col, q in zip(cols, x):
        if q < 1e-6:
            continue
        key = col["contract"].name
        b = buys.setdefault(key, {"contract": key, "venue": col["contract"].venue, "contracts": 0.0, "cost": 0.0, "levels": []})
        b["contracts"] += q
        b["cost"] += q * col["price"]
        b["levels"].append((col["price"], round(q, 2)))
        cost += q * col["price"]
        fees += q * col["fee"]
    # Kalshi rounds the fee up to the cent on every order: add the rounding back.
    for b in buys.values():
        if b["venue"].lower().startswith("kalshi"):
            exact = sum(0.07 * q * p * (1 - p) for p, q in b["levels"])
            rounded = sum(kalshi_fee(q, p) for p, q in b["levels"])
            fees += rounded - exact
    payout = {s: float(A[i] @ x) for i, s in enumerate(states)}
    cov = {s: (payout[s] / loss[s] if loss[s] > 0 else None) for s in states}
    worst = min([v for v in cov.values() if v is not None], default=None)
    return HedgeResult(status, round(cost, 2), round(fees, 2), list(buys.values()), payout, cov, worst)


def cheapest_hedge(contracts: list[Contract], states: list[str], loss: dict[str, float]) -> HedgeResult:
    cols, A = _columns(contracts, states)
    c = np.array([col["unit_cost"] for col in cols])
    L = np.array([loss[s] for s in states])
    res = linprog(c, A_ub=-A, b_ub=-L, bounds=[(0, col["size"]) for col in cols], method="highs")
    if res.status != 0:
        return HedgeResult("infeasible: the books are too thin to cover the loss in every state", 0, 0)
    return _summarise(cols, A, res.x, states, loss, "covered in every state")


def max_coverage(contracts: list[Contract], states: list[str], loss: dict[str, float], budget: float) -> HedgeResult:
    cols, A = _columns(contracts, states)
    n = len(cols)
    # variables: x_1..x_n, t ; maximise t  ->  minimise -t
    c = np.zeros(n + 1); c[-1] = -1.0
    rows, rhs = [], []
    for i, s in enumerate(states):
        if loss[s] > 0:
            rows.append(np.concatenate([-A[i], [loss[s]]])); rhs.append(0.0)
    rows.append(np.concatenate([[col["unit_cost"] for col in cols], [0.0]])); rhs.append(budget)
    bounds = [(0, col["size"]) for col in cols] + [(0, 1)]
    res = linprog(c, A_ub=np.array(rows), b_ub=np.array(rhs), bounds=bounds, method="highs")
    t_star = float(res.x[-1])
    # Second stage: the cheapest basket that still reaches that coverage.
    cost = np.concatenate([[col["unit_cost"] for col in cols], [0.0]])
    bounds2 = [(0, col["size"]) for col in cols] + [(max(0.0, t_star - 1e-9), 1)]
    res2 = linprog(cost, A_ub=np.array(rows), b_ub=np.array(rhs), bounds=bounds2, method="highs")
    x = res2.x if res2.status == 0 else res.x
    out = _summarise(cols, A, x[:-1], states, loss, "max guaranteed coverage for the budget")
    out.worst_case_coverage = t_star
    return out
