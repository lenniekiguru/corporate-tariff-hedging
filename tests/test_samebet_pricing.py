"""
Checks on the math in samebet/pricing.py. These use made-up option prices (from a Black-Scholes
model) only to test formulas; no test output is used anywhere in the results.

The most important test, test_payoffs_hold_for_every_close, walks the S&P close across a wide
grid in 1-cent steps and checks that every "guaranteed" position really pays at least what the
code assumes, at every close, including closes exactly on a strike.
"""
import math

import numpy as np
import pytest
from scipy.stats import norm

from samebet import pricing, timegrid, kalshi
from datetime import date, datetime, timezone


def bs_chain(spot=6700.0, vol=0.15, t_years=3 / (252 * 6.5), lo=6600, hi=6800, step=5, spread=0.10):
    rows = []
    for k in np.arange(lo, hi + step, step):
        d1 = (math.log(spot / k) + 0.5 * vol ** 2 * t_years) / (vol * math.sqrt(t_years))
        d2 = d1 - vol * math.sqrt(t_years)
        call = spot * norm.cdf(d1) - k * norm.cdf(d2)
        put = call - spot + k
        for right, px in (("C", call), ("P", put)):
            rows.append({"strike": float(k), "right": right, "bid": max(px - spread, 0.0) or None,
                         "ask": px + spread, "mid": px, "bid_size": 10, "ask_size": 10})
    return pricing.Chain(rows), spot, vol, t_years


def bs_digital(spot, k, vol, t):
    d2 = (math.log(spot / k) - 0.5 * vol ** 2 * t) / (vol * math.sqrt(t))
    return norm.cdf(d2)


def test_fair_matches_model_digital():
    chain, s, v, t = bs_chain()
    for k in (6680.0, 6700.0, 6712.5, 6730.0):
        assert abs(chain.fair(k) - bs_digital(s, k, v, t)) < 0.03


def test_bounds_bracket_fair_value():
    chain, *_ = bs_chain()
    for k in (6690.0, 6700.0, 6705.0, 6720.0):
        floor_bid, ceil_ask, wf, wc = chain.bounds(k)
        assert floor_bid <= chain.fair(k) <= ceil_ask
        assert wf >= 5.0 and wc >= 5.0


def test_forward_from_parity():
    chain, s, *_ = bs_chain()
    assert abs(chain.forward() - s) < 0.5


def test_odds_never_rise_with_strike():
    chain, *_ = bs_chain()
    xs, ps = chain.digital_curve()
    assert np.all(np.diff(ps) <= 1e-12)


def call_spread_payoff(s, k1, k2):
    return (max(s - k1, 0) - max(s - k2, 0)) / (k2 - k1)


def test_payoffs_hold_for_every_close():
    """Floor spread never pays more than D(c); ceiling spread never pays less; the
    cross-venue pairs always pay at least $1, ties included."""
    closes = np.round(np.arange(6600.00, 6800.01, 0.01), 2)
    for c in (6700.00, 6702.37, 6705.00):
        ks = list(np.arange(6600.0, 6805.0, 5.0))
        above = [k for k in ks if k >= c - 1e-9][:2]
        below = [k for k in ks if k <= c + 1e-9][-2:]
        for s in closes:
            d = 1.0 if s >= c else 0.0
            assert call_spread_payoff(s, *above) <= d + 1e-12
            assert call_spread_payoff(s, *below) >= d - 1e-12
    prev_close = 6702.37
    for k in (6700.0, 6705.0):
        for s in closes:
            up = 1.0 if s > prev_close else (0.5 if s == prev_close else 0.0)
            down = 1.0 - up
            kyes = 1.0 if s >= k else 0.0
            if k <= prev_close:
                assert kyes + down >= 1.0 - 1e-12
            else:
                assert up + (1 - kyes) >= 1.0 - 1e-12


def test_arbitrage_found_only_when_prices_allow():
    chain, *_ = bs_chain()
    fb, ca, wf, wc = chain.bounds(6700.0)
    no_fee = lambda p: 0.0
    cheap = pricing.options_arbitrage(fb - 0.05, fb - 0.03, no_fee, fb, ca, 0.0, 0.0)
    assert cheap[0] > 0 and cheap[2].startswith("buy YES")
    fair_quote = pricing.options_arbitrage(fb, ca, no_fee, fb, ca, 0.0, 0.0)
    assert fair_quote[0] <= 0


def test_kalshi_fee_rounds_up_per_order():
    assert pricing.kalshi_fee(0.50, 1) == 0.02            # 1.75 cents rounds up to 2
    assert pricing.kalshi_fee(0.01, 1) == 0.01            # any trade pays at least a cent
    assert abs(pricing.kalshi_fee(0.50, 500) - 0.0175) < 1e-9   # $8.75 is already whole cents
    assert abs(pricing.kalshi_fee(0.33, 500) - 0.01548) < 1e-9   # $7.7385 rounds up to $7.74
    assert pricing.kalshi_fee(0.0) == 0.0


def test_bundle_needs_full_coverage():
    no_fee = lambda p: 0.0
    full = [(-math.inf, 6674.99, 0.05, 0.06), (6675.00, 6699.99, 0.30, 0.32),
            (6700.00, 6724.99, 0.40, 0.42), (6725.00, math.inf, 0.20, 0.22)]
    res = pricing.bundle(full, no_fee)
    assert res["n"] == 4 and res["covers_every_close"] and abs(res["yes_gross"] - (1 - 1.02)) < 1e-9
    gap = [full[0], full[2], full[3]]
    assert "yes_net" not in pricing.bundle(gap, no_fee)


def test_kalshi_threshold_conventions():
    assert kalshi.threshold({"strike_type": "greater", "floor_strike": 6724.99}) == 6725.00
    assert kalshi.threshold({"strike_type": "greater_or_equal", "floor_strike": 6725}) == 6725.00
    assert kalshi.threshold({"strike_type": "greater", "floor_strike": 6725}) == 6725.01


def test_kalshi_median_ignores_missing_quotes():
    q = [(6690.0, 0.70, 0.72), (6695.0, float("nan"), 0.60), (6700.0, 0.48, 0.50), (6705.0, 0.30, 0.32)]
    m = pricing.kalshi_median(q)
    assert 6690 < m < 6705


def test_trading_days_skip_holidays_and_open_sessions():
    now = datetime(2026, 11, 27, 22, 0, tzinfo=timezone.utc)   # Fri after Thanksgiving, 5pm ET
    days = timegrid.last_trading_days(5, now)
    assert date(2026, 11, 26) not in days                     # Thanksgiving
    assert days[-1] == date(2026, 11, 27)                    # half day, closed at 1pm
    assert len(timegrid.blocks(date(2026, 11, 27))) == 42     # 9:35 to 13:00
    assert len(timegrid.blocks(date(2026, 11, 19))) == 78     # 9:35 to 16:00
    early = datetime(2026, 11, 19, 20, 0, tzinfo=timezone.utc)  # 3pm ET, today not closed yet
    assert timegrid.last_trading_days(1, early) == [date(2026, 11, 18)]


def test_event_tickers():
    assert kalshi.event_ticker("KXINXU", date(2026, 11, 19)) == "KXINXU-26NOV19H1600"
    assert kalshi.event_ticker("KXINX", date(2026, 11, 27)) == "KXINX-26NOV27H1300"



# ---- checks added after an outside review (Nov 25): one per confirmed finding -------

def brute_worst(brackets, side):
    """Worst payout of all-YES (side='yes') or NO-on-every-bracket over closes in 1-cent steps."""
    worst = math.inf
    for x in np.round(np.arange(6600.00, 6800.00, 0.01), 2):
        wins = [lo <= x <= hi for lo, hi, *_ in brackets]
        pay = sum(wins) if side == "yes" else sum(not w for w in wins)
        worst = min(worst, pay)
    return worst


def test_bundle_one_cent_hole_is_not_covered():
    no_fee = lambda p: 0.0
    holed = [(-math.inf, 6699.99, 0.45, 0.45), (6700.01, math.inf, 0.45, 0.45)]   # 6700.00 wins nothing
    res = pricing.bundle(holed, no_fee)
    assert not res["covers_every_close"] and "yes_net" not in res
    assert brute_worst(holed, "yes") == 0


def test_bundle_overlap_is_rejected():
    no_fee = lambda p: 0.0
    shared = [(-math.inf, 6700.00, 0.55, 0.60), (6700.00, math.inf, 0.55, 0.60)]  # both win at 6700.00
    assert pricing.bundle(shared, no_fee) is None
    dup = [(-math.inf, 6699.99, 0.5, 0.6), (6700.00, math.inf, 0.5, 0.6), (6700.00, math.inf, 0.5, 0.6)]
    assert pricing.bundle(dup, no_fee) is None


def test_no_set_profit_matches_worst_case_payout():
    no_fee = lambda p: 0.0
    bs = [(-math.inf, 6674.99, None, 0.02), (6675.00, 6699.99, 0.40, 0.45),
          (6700.00, 6724.99, 0.35, 0.40), (6725.00, 6749.99, 0.30, 0.36), (6750.00, math.inf, None, 0.02)]
    res = pricing.bundle(bs, no_fee)
    with_bid = [b for b in bs if b[2] is not None]
    cost = sum(1 - b[2] for b in with_bid)
    assert res["no_n"] == 3
    assert abs(res["no_gross"] - (brute_worst(with_bid, "no") - cost)) < 1e-9   # 0.05 = 2 - 1.95


def test_kalshi_bracket_edges_follow_the_wording():
    # real wording from KXINX-26NOV25H1600: "below 6875", "between 6875-6899.9999", "above 7574.9999"
    assert kalshi.bracket({"strike_type": "less", "cap_strike": 6875}) == (-math.inf, 6874.99)
    assert kalshi.bracket({"strike_type": "between", "floor_strike": 6875, "cap_strike": 6899.9999}) == (6875.00, 6899.99)
    assert kalshi.bracket({"strike_type": "greater", "floor_strike": 7574.9999}) == (7575.00, math.inf)
    assert kalshi.bracket({"strike_type": "greater", "floor_strike": 7575}) == (7575.01, math.inf)
    assert kalshi.bracket({"strike_type": "less_or_equal", "cap_strike": 6875}) == (-math.inf, 6875.00)


def test_kalshi_units_come_from_the_field_name():
    assert kalshi.dollars({"yes_bid": 1}, "yes_bid") == 0.01                 # old integer cents
    assert kalshi.dollars({"yes_bid_dollars": "0.0100"}, "yes_bid") == 0.01
    assert kalshi.dollars({"close_dollars": "0.99"}, "close") == 0.99


def unequal_chain(drop_6700=False):
    rows = []
    for k, c, p in ((6695.0, 8.0, 3.0), (6700.0, 5.0, 5.0), (6710.0, 1.0, 11.0)):
        if drop_6700 and k == 6700.0:
            continue
        rows += [{"strike": k, "right": "C", "bid": c - 0.1, "ask": c + 0.1, "mid": c},
                 {"strike": k, "right": "P", "bid": p - 0.1, "ask": p + 0.1, "mid": p}]
    return pricing.Chain(rows)


def test_each_side_uses_its_own_spread_width():
    fb, ca, wf, wc = unequal_chain().bounds(6700.0)
    assert wf == 10.0 and wc == 5.0
    assert pricing.option_fee_per_dollar(wc) == 2 * pricing.option_fee_per_dollar(wf)


def test_missing_nearest_strike_uses_the_next_pair():
    chain = pricing.Chain([
        {"strike": 6700.0, "right": "C", "bid": None, "ask": None, "mid": None},
        {"strike": 6705.0, "right": "C", "bid": 3.0, "ask": 3.2, "mid": 3.1},
        {"strike": 6710.0, "right": "C", "bid": 0.8, "ask": 1.0, "mid": 0.9}])
    fb, ca, wf, wc = chain.bounds(6700.0)
    assert wf == 5.0 and abs(fb - (3.0 - 1.0) / 5) < 1e-9      # the 6705/6710 spread still works


def test_kalshi_fee_precision_setting():
    assert pricing.kalshi_fee(0.01, 1) == 0.01                                # regular account: whole cents
    assert abs(pricing.kalshi_fee(0.01, 1, precision=0.0001) - 0.0007) < 1e-12  # direct member: $0.0001


def test_poly_fee_uses_the_market_rate():
    assert abs(pricing.poly_fee(0.5) - 0.0125) < 1e-12           # SPX Up or Down lists 0.05
    assert abs(pricing.poly_fee(0.5, 0.04) - 0.01) < 1e-12


def test_cross_venue_skips_strikes_at_the_previous_close():
    no_fee = lambda p: 0.0
    quotes = [(6700.00, 0.40, 0.42)]
    assert pricing.cross_venue(quotes, 0.5, 6700.00, no_fee) is None          # inside the guard band
    assert pricing.cross_venue(quotes, 0.5, 6699.00, no_fee) is not None
