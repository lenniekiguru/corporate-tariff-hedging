"""Taker fees for the venues we use, in dollars.

Kalshi: ceil_to_cent(0.07 * C * P * (1 - P)) per order (fee multiplier 1 for the
trade and tariff series we checked on Dec 2, 2026).

Polymarket: rate * C * P * (1 - P), takers only. The rate comes from each market's
own feeSchedule in the Gamma API (0.01 for the "politics_fees" deal markets on
Dec 2, 2026). Some markets have fees switched off (feesEnabled = false).
"""
import math


def kalshi_fee(contracts: float, price: float, coeff: float = 0.07) -> float:
    raw = coeff * contracts * price * (1.0 - price)
    return math.ceil(round(raw * 100, 9)) / 100.0


def polymarket_fee(contracts: float, price: float, rate: float = 0.01, enabled: bool = True) -> float:
    if not enabled:
        return 0.0
    return rate * contracts * price * (1.0 - price)


def fee_per_contract(venue: str, price: float, rate: float | None = None, enabled: bool = True) -> float:
    """Per-contract fee used inside the LP (Kalshi rounding is applied after, per order)."""
    if venue.lower().startswith("kalshi"):
        return 0.07 * price * (1.0 - price)
    return polymarket_fee(1.0, price, 0.01 if rate is None else rate, enabled)
