"""
The math: options-implied odds, fees, and the guaranteed-profit tests.

Notation. D(c) pays $1 if the S&P 500 closes at or above c (a Kalshi YES on "c or above").
A call spread from K1 to K2 (buy the K1 call, sell the K2 call), divided by its width
w = K2 - K1, pays between $0 and $1:
    CS(K1, K2) = (max(S - K1, 0) - max(S - K2, 0)) / w
Two facts drive every test:
    if K1 >= c, then CS(K1, K2) <= D(c) at every close   (the spread never pays more)
    if K2 <= c, then CS(K1, K2) >= D(c) at every close   (the spread never pays less)
A put spread gives the same payoffs: 1 - (P(K2) - P(K1)) / w equals CS(K1, K2).
So options give a guaranteed floor and ceiling for what D(c) is worth, at prices we could
actually trade (bids when we sell, asks when we buy). Same-day options, so no discounting.
"""
import math
import numpy as np

from . import config


def _num(v):
    """A usable number, or None for missing values (None or NaN)."""
    if v is None:
        return None
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(v) else v


# ---------------------------------------------------------------- fees ---------------------
def kalshi_fee(price: float, contracts: int = 1, mult: float = 1.0, precision: float | None = None) -> float:
    """Kalshi taker fee per contract for one order of `contracts`: 0.07 x mult x C x P x (1-P),
    rounded up to the account's balance precision (a cent for regular accounts), then / C."""
    if price is None or not 0 < price < 1:
        return 0.0
    step = precision or config.KALSHI_FEE_PRECISION
    total = config.KALSHI_FEE_RATE * mult * contracts * price * (1 - price)
    return math.ceil(round(total / step, 9)) * step / contracts


def poly_fee(price: float, rate: float | None = None) -> float:
    """Polymarket taker fee per share: rate x P x (1 - P), with the market's own rate."""
    if price is None or not 0 < price < 1:
        return 0.0
    return (config.POLY_FEE_RATE if rate is None else rate) * price * (1 - price)


def option_fee_per_dollar(width_native: float) -> float:
    """Fees for one 2-leg spread, per $1 of maximum payoff."""
    return 2 * config.OPT_FEE_PER_CONTRACT / (config.OPT_MULTIPLIER * width_native)


# ---------------------------------------------------------------- options chain -----------
class Chain:
    """One 5-minute snapshot of same-day options, in S&P points.

    rows: dicts with strike (S&P points), right ('C'/'P'), bid, ask, mid, bid_size, ask_size.
    scale: S&P points per option-strike point (1 for SPXW, about 10 for SPY).
    executable: True when bid/ask are real quotes, False when only a trade price is known.
    """

    def __init__(self, rows, scale=1.0, executable=True):
        self.scale, self.executable = scale, executable
        self.q = {}
        for r in rows:
            self.q[(float(r["strike"]), r["right"])] = r
        self.strikes = sorted({k for k, _ in self.q})

    def _get(self, k, right, field):
        r = self.q.get((k, right))
        v = r.get(field) if r else None
        return None if v is None or (isinstance(v, float) and math.isnan(v)) else float(v)

    def _width_native(self, k1, k2):
        return (k2 - k1) / self.scale

    # spreads, per $1 of payoff
    def _spread(self, k1, k2, side):
        """Value of CS(k1, k2) when we SELL it (side='bid') or BUY it (side='ask'), best of the
        call version and the put version. None when quotes are missing."""
        w = self._width_native(k1, k2)
        if side == "bid":
            c = (self._get(k1, "C", "bid"), self._get(k2, "C", "ask"))
            p = (self._get(k2, "P", "ask"), self._get(k1, "P", "bid"))
            vals = []
            if None not in c:
                vals.append((c[0] - c[1]) / w)
            if None not in p:
                vals.append(1 - (p[0] - p[1]) / w)
            return max(vals) if vals else None
        c = (self._get(k1, "C", "ask"), self._get(k2, "C", "bid"))
        p = (self._get(k2, "P", "bid"), self._get(k1, "P", "ask"))
        vals = []
        if None not in c:
            vals.append((c[0] - c[1]) / w)
        if None not in p:
            vals.append(1 - (p[0] - p[1]) / w)
        return min(vals) if vals else None

    SEARCH = 4   # strikes on each side of c tried when building the hedging spreads

    def bounds(self, c):
        """(floor_bid, ceiling_ask, floor_width, ceiling_width) for D(c), widths in option points.
        floor_bid:   cash we get by selling a spread that never pays more than D(c)
                     (any K1 < K2 with K1 >= c)
        ceiling_ask: cash we pay to buy a spread that never pays less than D(c)
                     (any K1 < K2 with K2 <= c)
        Each side picks, among nearby strike pairs with quotes, the best price after option fees,
        so a missing quote at the nearest strike doesn't hide a valid hedge one strike over."""
        ks = self.strikes
        above = [k for k in ks if k >= c - 1e-9][:self.SEARCH]
        below = [k for k in ks if k <= c + 1e-9][-self.SEARCH:]
        floor = ceil = None
        for i, k1 in enumerate(above):
            for k2 in above[i + 1:]:
                v = self._spread(k1, k2, "bid")
                if v is not None:
                    w = self._width_native(k1, k2)
                    if floor is None or v - option_fee_per_dollar(w) > floor[0] - option_fee_per_dollar(floor[1]):
                        floor = (v, w)
        for i, k1 in enumerate(below):
            for k2 in below[i + 1:]:
                v = self._spread(k1, k2, "ask")
                if v is not None:
                    w = self._width_native(k1, k2)
                    if ceil is None or v + option_fee_per_dollar(w) < ceil[0] + option_fee_per_dollar(ceil[1]):
                        ceil = (v, w)
        return (floor[0] if floor else None, ceil[0] if ceil else None,
                floor[1] if floor else None, ceil[1] if ceil else None)

    def digital_curve(self):
        """Fair odds of closing at or above each spread midpoint, from mid prices,
        averaged over the call and put versions and forced to fall as the strike rises."""
        ks = self.strikes
        xs, ps = [], []
        for k1, k2 in zip(ks[:-1], ks[1:]):
            w = self._width_native(k1, k2)
            vals = []
            c1, c2 = self._get(k1, "C", "mid"), self._get(k2, "C", "mid")
            p1, p2 = self._get(k1, "P", "mid"), self._get(k2, "P", "mid")
            if c1 is not None and c2 is not None:
                vals.append((c1 - c2) / w)
            if p1 is not None and p2 is not None:
                vals.append(1 - (p2 - p1) / w)
            if vals:
                xs.append((k1 + k2) / 2)
                ps.append(min(1.0, max(0.0, float(np.mean(vals)))))
        if not xs:
            return np.array([]), np.array([])
        ps = np.minimum.accumulate(np.array(ps))      # odds can only fall as the strike rises
        return np.array(xs), ps

    def fair(self, c):
        """Options-implied odds that the close is at or above c (None outside the strikes)."""
        xs, ps = self.digital_curve()
        if len(xs) < 2 or not xs[0] <= c <= xs[-1]:
            return None
        return float(np.interp(c, xs, ps))

    def forward(self):
        """Index level implied by put-call parity at the strikes nearest the money."""
        cands = []
        for k in self.strikes:
            c, p = self._get(k, "C", "mid"), self._get(k, "P", "mid")
            if c is not None and p is not None:
                cands.append((abs(c - p), k + (c - p) * self.scale))
        if not cands:
            return None
        cands.sort()
        return float(np.median([f for _, f in cands[:3]]))

    def leg_sizes_ok(self, c):
        """True when every leg of the two hedging spreads shows at least one contract."""
        ks = self.strikes
        above = [k for k in ks if k >= c - 1e-9][:2]
        below = [k for k in ks if k <= c + 1e-9][-2:]
        for k in above + below:
            for right in "CP":
                b, a = self._get(k, right, "bid_size"), self._get(k, right, "ask_size")
                if b is not None and a is not None and b >= 1 and a >= 1:
                    break
            else:
                return False
        return bool(above) and bool(below)


# ---------------------------------------------------------------- tests --------------------
def options_arbitrage(yes_bid, yes_ask, venue_fee, floor_bid, ceil_ask, floor_fee, ceil_fee):
    """Best guaranteed profit per $1 from pairing a venue's YES/NO with an options spread.
    buy YES at ask + sell the floor spread:   pays D - CS_floor >= 0 in every outcome
    buy NO at 1-bid + buy the ceiling spread: pays CS_ceil - D >= 0 in every outcome
    floor_fee / ceil_fee: option fees per $1 for that side's own spread width.
    Returns (gross_profit, net_profit, side) where profits are cash in today; None if untestable."""
    best = None
    if yes_ask is not None and floor_bid is not None:
        gross = floor_bid - yes_ask
        net = gross - venue_fee(yes_ask) - floor_fee
        best = (gross, net, "buy YES + sell spread")
    if yes_bid is not None and ceil_ask is not None:
        gross = yes_bid - ceil_ask
        net = gross - venue_fee(1 - yes_bid) - ceil_fee
        if best is None or net > best[1]:
            best = (gross, net, "buy NO + buy spread")
    return best


def cross_venue(kalshi_quotes, poly_price, poly_threshold, kfee, poly_rate=None):
    """INDICATIVE ONLY (historical data): Kalshi 'K or above' vs Polymarket 'Up' (close above
    yesterday's close c), using a single Polymarket price (its last trade) as if it could be
    bought or sold. The live scorer (live_analysis.py) uses the real bid and ask instead.
    If K <= c: Kalshi YES(K) + Polymarket Down pays at least $1 in every outcome.
    If K >  c: Polymarket Up + Kalshi NO(K) pays at least $1 in every outcome.
    Strikes within config.CROSS_GUARD_POINTS of c are skipped (c may differ slightly by source).
    kalshi_quotes: list of (K, yes_bid, yes_ask). Returns the best (net_profit, description)."""
    if poly_price is None:
        return None
    best = None
    for k, bid, ask in kalshi_quotes:
        if abs(k - poly_threshold) < config.CROSS_GUARD_POINTS:
            continue
        if k <= poly_threshold and ask is not None:
            cost = ask + kfee(ask) + (1 - poly_price) + poly_fee(1 - poly_price, poly_rate)
            cand = (1 - cost, f"Kalshi YES {k:g} + Poly Down")
        elif k > poly_threshold and bid is not None:
            cost = poly_price + poly_fee(poly_price, poly_rate) + (1 - bid) + kfee(1 - bid)
            cand = (1 - cost, f"Poly Up + Kalshi NO {k:g}")
        else:
            continue
        if best is None or cand[0] > best[0]:
            best = cand
    return best


def bundle(brackets, kfee):
    """Bundle tests on Kalshi range brackets for one close.
    brackets: list of (first, last, yes_bid, yes_ask): the first and last 2-decimal closes that
    pay YES (from kalshi.bracket), -inf/inf for the tails.
    all-YES: needs the brackets to cover every close exactly once (no 1-cent hole, no overlap);
             then exactly one wins, so it pays $1.
    NO on a set S: needs the brackets in S not to overlap; at most one of them can win, so it pays
             at least |S| - 1. Buying NO costs 1 - (YES bid), so the profit is sum(bids) - 1 - fees.
             Brackets with no bid are left out (they add cost and nothing else).
    Returns dict, or None if any two brackets overlap (the set can't be trusted)."""
    bs = sorted(brackets, key=lambda b: (b[0], b[1]))
    for (_, hi, _, _), (lo, _, _, _) in zip(bs[:-1], bs[1:]):
        if lo <= hi:
            return None                       # two brackets share a close: overlap
    covered = (bool(bs) and bs[0][0] == -math.inf and bs[-1][1] == math.inf and
               all(round(lo - hi, 2) == 0.01 for (_, hi, _, _), (lo, _, _, _) in zip(bs[:-1], bs[1:])))
    out = {"n": len(bs), "covers_every_close": covered}
    asks = [b[3] for b in bs]
    if covered and all(a is not None for a in asks):
        cost = sum(asks)
        out["yes_gross"] = 1 - cost
        out["yes_net"] = 1 - cost - sum(kfee(a) for a in asks)
    bids = [b[2] for b in bs if b[2] is not None and b[2] > 0]
    if bids:
        out["no_n"] = len(bids)
        out["no_gross"] = sum(bids) - 1
        out["no_net"] = sum(bids) - 1 - sum(kfee(1 - b) for b in bids)
    return out


def kalshi_median(quotes):
    """The close level the Kalshi 'or above' ladder treats as a coin flip (mid crosses 50%).
    quotes: list of (K, yes_bid, yes_ask)."""
    pts = []
    for k, b, a in sorted(quotes, key=lambda q: q[0]):
        if _num(b) is not None and _num(a) is not None:
            pts.append((k, (b + a) / 2))
    for (k1, p1), (k2, p2) in zip(pts[:-1], pts[1:]):
        if p1 >= 0.5 >= p2 and p1 != p2:
            return k1 + (p1 - 0.5) / (p1 - p2) * (k2 - k1)
    return None
