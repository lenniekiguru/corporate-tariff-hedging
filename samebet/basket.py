"""
The basket optimizer: across every contract on the same S&P 500 close, what is the cheapest set
you can buy that pays at least $1 however the index closes? Three answers per moment:

  cheapest_basket   minimum cost of a basket paying >= $1 at every close (contract quantities can
                    be fractions; no cash counted). Above $1 = no free money; the gap says how far.
  most_dollars      the most guaranteed dollars at the quoted prices: whole contracts, each leg
                    capped at the size shown, fees included. Zero trades is allowed. A positive
                    answer is replayed with exact per-order fee rounding before it is called
                    "verified"; a relaxed bound <= 0 proves no profitable basket exists.
  odds_range        the range of probabilities for an event that every quote allows at once:
                    q >= 0 over closes, sum 1, bid <= E_q[payoff] <= ask for each contract (after
                    fees). If no q fits, the quotes contradict each other. Same-day, so no discounting.

Payoffs are written as a constant, jumps ("+a once the close is at or above p") and option
kinks, all on the 2-decimal grid of official closes. The closes checked are the first and last
attainable cent of every piece where payoffs are flat or linear: each jump p and p - 0.01, each
option strike, and 0. Above the top breakpoint the payoff is linear, so its slope must not be
negative. (Checking only breakpoints and midpoints can miss the cent just before a jump.)
"""
import math
from dataclasses import dataclass, field

import numpy as np
from scipy.optimize import linprog, milp, LinearConstraint, Bounds

from . import config

EPS = 1e-9


def _c(x):
    return round(float(x), 2)


@dataclass
class Payoff:
    const: float = 0.0
    jumps: list = field(default_factory=list)   # (p, a): +a when close >= p
    calls: list = field(default_factory=list)   # (K, w): + w * max(S - K, 0)
    puts: list = field(default_factory=list)    # (K, w): + w * max(K - S, 0)

    def payoff(self, s):
        v = self.const
        for p, a in self.jumps:
            if s >= p - EPS:
                v += a
        for k, w in self.calls:
            v += w * max(s - k, 0.0)
        for k, w in self.puts:
            v += w * max(k - s, 0.0)
        return v

    def complement(self):
        """1 - this payoff (a NO, or Polymarket Down)."""
        return Payoff(1.0 - self.const, [(p, -a) for p, a in self.jumps],
                      [(k, -w) for k, w in self.calls], [(k, -w) for k, w in self.puts])


def const(v):
    return Payoff(const=float(v))


def digital(k, amount=1.0):
    """Pays `amount` when the close is at or above k (k on the cent grid)."""
    return Payoff(jumps=[(_c(k), float(amount))])


def range_(first, last):
    """Pays $1 when first <= close <= last (both on the cent grid; -inf / inf for tails)."""
    jumps = []
    if first != -math.inf:
        jumps.append((_c(first), 1.0))
    if last != math.inf:
        jumps.append((_c(last + 0.01), -1.0))
    return Payoff(const=1.0 if first == -math.inf else 0.0, jumps=jumps)


def poly_up(c):
    """Polymarket Up: $1 above yesterday's close c, 50c on a tie, 0 below."""
    return Payoff(jumps=[(_c(c), 0.5), (_c(c + 0.01), 0.5)])


def call(k, w=1.0):
    return Payoff(calls=[(float(k), float(w))])


def put(k, w=1.0):
    return Payoff(puts=[(float(k), float(w))])


def states(payoffs):
    """Closes to check: 0, each option strike, and each jump with the cent just before it."""
    pts = {0.0}
    for p in payoffs:
        for j, _ in p.jumps:
            pts.update({_c(j), _c(j - 0.01)})
        for k, _ in p.calls + p.puts:
            pts.add(_c(k))
    return sorted(x for x in pts if x >= 0)


def tail_slope(payoffs, weights=None):
    """Slope of the summed payoff above every breakpoint (only calls slope up there)."""
    weights = weights if weights is not None else [1.0] * len(payoffs)
    return sum(w * sum(cw for _, cw in p.calls) for p, w in zip(payoffs, weights))


# ---------------------------------------------------------------- legs and quotes -----------
@dataclass
class Leg:
    name: str
    payoff: Payoff
    price: float             # per contract, what you pay now
    cap: float | None        # contracts available at that price
    venue: str = "kalshi"
    fee_rate: float | None = None   # linear fee coefficient: fee = rate x p x (1 - p) per contract

    def fee(self):
        r = self.fee_rate if self.fee_rate is not None else (
            config.KALSHI_FEE_RATE if self.venue == "kalshi" else config.POLY_FEE_RATE)
        return r * self.price * (1 - self.price) if 0 < self.price < 1 else 0.0


@dataclass
class Quote:
    name: str
    payoff: Payoff           # what YES (or Polymarket Up) pays
    bid: float | None = None
    ask: float | None = None
    bid_size: float | None = None
    ask_size: float | None = None
    venue: str = "kalshi"
    fee_rate: float | None = None


def legs_from_quotes(quotes, size=None):
    """Buy YES at the ask; buy NO (= sell YES) at 1 - bid. Caps are the sizes shown."""
    legs = []
    for q in quotes:
        if q.ask is not None and 0 < q.ask < 1:
            legs.append(Leg(f"{q.name} YES", q.payoff, q.ask, q.ask_size if q.ask_size is not None else size,
                            q.venue, q.fee_rate))
        if q.bid is not None and 0 < q.bid < 1:
            legs.append(Leg(f"{q.name} NO", q.payoff.complement(), round(1 - q.bid, 6),
                            q.bid_size if q.bid_size is not None else size, q.venue, q.fee_rate))
    return legs


def _matrix(payoffs):
    S = states(payoffs)
    A = np.array([[p.payoff(s) for p in payoffs] for s in S])
    slope = np.array([tail_slope([p]) for p in payoffs])
    return S, A, slope


# ---------------------------------------------------------------- 1. cheapest $1 basket -----
def cheapest_basket(legs, fees=True, target=None):
    """Minimum cost of a basket paying at least `target` (default $1) at every close.
    Returns dict(cost, quantities, worst_payout) or None if no basket covers every close."""
    if not legs:
        return None
    payoffs = [l.payoff for l in legs] + ([target] if target is not None else [])
    S, A, slope = _matrix(payoffs)
    tgt = A[:, -1] if target is not None else np.ones(len(S))
    t_slope = slope[-1] if target is not None else 0.0
    A, slope = (A[:, :-1], slope[:-1]) if target is not None else (A, slope)
    cost = np.array([l.price + (l.fee() if fees else 0.0) for l in legs])
    A_ub = np.vstack([-A, -slope[None, :]])
    b_ub = np.concatenate([-tgt, [-t_slope]])
    r = linprog(cost, A_ub=A_ub, b_ub=b_ub, bounds=[(0, None)] * len(legs), method="highs")
    if r.status != 0:
        return None
    x = r.x
    return {"cost": float(r.fun), "quantities": {l.name: float(q) for l, q in zip(legs, x) if q > 1e-9},
            "worst_excess": float((A @ x - tgt).min()), "closes_checked": len(S)}


# ---------------------------------------------------------------- 2. dollars on the table ---
def kalshi_order_fee(levels, mult=1.0, precision=None):
    """Kalshi fee for one order filled at several prices: 0.07 x mult x sum(q p (1-p)),
    rounded up to the account's balance precision (a cent for regular accounts)."""
    step = precision or config.KALSHI_FEE_PRECISION
    raw = sum(config.KALSHI_FEE_RATE * mult * q * p * (1 - p) for p, q in levels)
    return math.ceil(round(raw / step, 9)) * step if raw > 0 else 0.0


def kalshi_debit(price, q, mult=1.0, precision=None):
    """Cash a Kalshi buy of q contracts at `price` takes from a balance, fee included: the fee is
    computed to $0.000001 (rounded up), then the balance change is aligned to the account's
    precision ($0.01 for regular accounts, $0.0001 for direct members). One fill per order here,
    so the per-order rebate of rounding has nothing to give back."""
    step = precision or config.KALSHI_FEE_PRECISION
    fee = math.ceil(round(config.KALSHI_FEE_RATE * mult * q * price * (1 - price) * 1e6, 6)) / 1e6
    return math.ceil(round((q * price + fee) / step, 9)) * step


def exact_fees(legs, contracts):
    """Fees as actually charged, including Kalshi's balance alignment (debit minus price paid)."""
    total = 0.0
    for l in legs:
        q = contracts.get(l.name, 0)
        if not q:
            continue
        if l.venue == "kalshi":
            total += kalshi_debit(l.price, q) - q * l.price
        else:
            total += round((l.fee_rate if l.fee_rate is not None else config.POLY_FEE_RATE)
                           * q * l.price * (1 - l.price), 5)
    return total


def most_dollars(legs):
    """Most guaranteed dollars from whole contracts within the sizes shown, after fees.
    Status:
      'verified candidate'    the basket found was replayed with fees as charged and still pays;
                              a different basket could pay more ('at_most' bounds it)
      'no verified candidate' a candidate existed with linear fees, but real fees erased it
      'no profitable basket'  proved: the relaxed bound with linear fees (Kalshi's never exceed the
                              real ones; Polymarket's may round down by up to $0.00001 per order,
                              which is added as slack) is not positive
      'solver inconclusive'   the solver didn't finish; nothing is claimed"""
    legs = [l for l in legs if l.cap is not None and l.cap >= 1]
    none = {"net_dollars": 0.0, "contracts": {}, "worst_payout": 0.0, "cost_before_fees": 0.0,
            "fees": 0.0, "verified": False, "status": "no profitable basket", "bound": 0.0}
    if not legs:
        return none
    S, A, slope = _matrix([l.payoff for l in legs])
    n = len(legs)
    unit = np.array([l.price + l.fee() for l in legs])
    # variables: z (worst payout), x_1..x_n.  maximize z - unit.x
    c = np.concatenate([[-1.0], unit])
    rows = np.hstack([np.ones((len(S), 1)), -A])              # z - A x <= 0
    srow = np.concatenate([[0.0], -slope])[None, :]           # -slope.x <= 0
    cons = LinearConstraint(np.vstack([rows, srow]), -np.inf, 0.0)
    caps = np.array([math.floor(l.cap) for l in legs], dtype=float)
    bounds = Bounds(np.concatenate([[-np.inf], np.zeros(n)]), np.concatenate([[np.inf], caps]))
    relax = milp(c, constraints=cons, bounds=bounds, integrality=np.zeros(n + 1))
    if relax.status != 0:
        return {**none, "status": "solver inconclusive", "bound": None}
    slack = 0.00001 * sum(1 for l in legs if l.venue != "kalshi")
    bound = -relax.fun + slack
    if -relax.fun <= 1e-9:
        # nothing beats zero with linear fees; at most the Polymarket rounding slack could remain
        return {**none, "bound": max(bound, 0.0), "at_most": slack}
    r = milp(c, constraints=cons, bounds=bounds, integrality=np.concatenate([[0], np.ones(n)]))
    if r.status != 0:
        return {**none, "status": "solver inconclusive", "bound": bound, "at_most": bound}
    if -r.fun <= 1e-9:
        return {**none, "status": "no verified candidate", "bound": bound, "at_most": bound}
    x = np.round(r.x[1:]).astype(int)
    contracts = {l.name: int(q) for l, q in zip(legs, x) if q > 0}
    worst = float((A @ x).min())
    before = float(sum(l.price * q for l, q in zip(legs, x)))
    fees = exact_fees(legs, contracts)
    net = worst - before - fees
    return {"net_dollars": round(net, 6), "contracts": contracts,
            "worst_payout": worst, "cost_before_fees": before, "fees": fees, "verified": net > 1e-9,
            "status": "verified candidate" if net > 1e-9 else "no verified candidate", "bound": bound,
            "at_most": bound,
            "legs": {l.name: {"price": l.price, "shown": l.cap} for l in legs if l.name in contracts}}


# ---------------------------------------------------------------- 3. odds the quotes allow --
def odds_range(quotes, event, fees=True):
    """(lowest, highest) probability of `event` (a Payoff in [0, 1]) over every set of odds that
    prices each quote between its bid and ask, widened by fees. None if no odds fit.
    Digital payoffs only: with options the closes beyond the last strike matter to the odds and
    would need extra tail states, so those are refused rather than answered wrong."""
    payoffs = [q.payoff for q in quotes] + [event]
    if any(p.calls or p.puts for p in payoffs):
        raise ValueError("odds_range handles digital payoffs only; options need tail states")
    S, A, _ = _matrix(payoffs)
    m = len(S)
    A_ub, b_ub = [], []
    for j, q in enumerate(quotes):
        f = lambda p: ((q.fee_rate if q.fee_rate is not None else
                        (config.KALSHI_FEE_RATE if q.venue == "kalshi" else config.POLY_FEE_RATE)) * p * (1 - p)
                       if fees and p is not None and 0 < p < 1 else 0.0)
        if q.ask is not None:
            A_ub.append(A[:, j]); b_ub.append(q.ask + f(q.ask))
        if q.bid is not None:
            A_ub.append(-A[:, j]); b_ub.append(-(q.bid - f(q.bid)))
    kw = dict(A_ub=np.array(A_ub) if A_ub else None, b_ub=np.array(b_ub) if b_ub else None,
              A_eq=np.ones((1, m)), b_eq=[1.0], bounds=[(0, None)] * m, method="highs")
    lo = linprog(A[:, -1], **kw)
    if lo.status != 0:
        return None
    hi = linprog(-A[:, -1], **kw)
    return float(lo.fun), float(-hi.fun)
