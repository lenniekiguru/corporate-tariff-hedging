"""
Checks on samebet/basket.py, the "cheapest basket that pays at least $1 at every close" optimizer.
Made-up quotes only test the math; nothing here is used as data in any result.
Several cases come from an outside review (Nov 25).
"""
import math

import numpy as np
import pytest

from samebet import basket as B


def test_poly_up_payoff_matches_the_tie_rule():
    up = B.poly_up(6700.00)
    assert [up.payoff(x) for x in (6699.99, 6700.00, 6700.01)] == [0.0, 0.5, 1.0]
    # same thing as half of "at or above c" plus half of "at or above c + 0.01"
    a, b = B.digital(6700.00), B.digital(6700.01)
    for x in np.round(np.arange(6699.90, 6700.11, 0.01), 2):
        assert up.payoff(x) == 0.5 * a.payoff(x) + 0.5 * b.payoff(x)


def test_states_catch_the_cent_before_a_jump():
    # G(S) = 2.50 - 2 (S - 100)^+ + 2 * 1{S >= 101}: fine at 100, 100.50 and 101, fails at 100.99
    legs = [B.Leg("cash", B.const(2.50), 0, None), B.Leg("short call", B.call(100.0, -2.0), 0, None),
            B.Leg("digital", B.digital(101.0, 2.0), 0, None)]
    states = B.states([l.payoff for l in legs])
    assert 100.99 in states
    g = lambda x: sum(l.payoff.payoff(x) for l in legs)
    worst = min(states, key=g)
    assert worst == 100.99 and abs(g(worst) - 0.52) < 1e-9


def test_states_check_the_upper_tail_slope():
    # $1 - (S - 8000)^+ is fine up to 8000 but negative later: the tail slope must catch it
    legs = [B.const(1.0), B.call(8000.0, -1.0)]
    assert B.tail_slope(legs) == -1.0


def test_three_leg_basket_from_the_review():
    # range 7275-7299.99 YES 0.06 + "7275 or above" NO 0.98 + "7300 or above" YES 0.04 = $1.08
    legs = [B.Leg("range YES", B.range_(7275.00, 7299.99), 0.06, 10),
            B.Leg("7275+ NO", B.digital(7275.00).complement(), 0.98, 10),
            B.Leg("7300+ YES", B.digital(7300.00), 0.04, 10)]
    res = B.cheapest_basket(legs, fees=False)
    assert abs(res["cost"] - 1.08) < 1e-9
    assert all(abs(q - 1) < 1e-9 for q in res["quantities"].values())


def test_two_state_odds_are_a_range_not_a_point():
    yes, no = B.digital(6700.00), B.digital(6700.00).complement()
    quotes = [B.Quote("YES", yes, bid=0.45, ask=0.55), B.Quote("NO", no, bid=0.45, ask=0.55)]
    legs = B.legs_from_quotes(quotes, size=10)
    assert abs(B.cheapest_basket(legs, fees=False)["cost"] - 1.10) < 1e-9
    lo, hi = B.odds_range(quotes, B.digital(6700.00), fees=False)
    assert abs(lo - 0.45) < 1e-9 and abs(hi - 0.55) < 1e-9


def test_crossed_quotes_make_odds_infeasible_and_money_appear():
    # "6700 or above" YES at 0.40 ask while the 6700-and-up range bracket bids 0.50: same payoff
    above = B.digital(6700.00)
    rng = B.range_(6700.00, math.inf)
    quotes = [B.Quote("thr", above, bid=0.38, ask=0.40, bid_size=5, ask_size=5),
              B.Quote("rng", rng, bid=0.50, ask=0.53, bid_size=7, ask_size=7)]
    assert B.odds_range(quotes, above, fees=False) is None             # no single set of odds fits
    legs = B.legs_from_quotes(quotes)
    best = B.most_dollars(legs)
    # buy thr YES at 0.40, buy rng NO at 0.50: pays exactly $1 everywhere, 5 contracts available
    assert best["contracts"] == {"thr YES": 5, "rng NO": 5}
    assert abs(best["worst_payout"] - 5.0) < 1e-9
    gross = 5 * (1 - 0.40 - 0.50)
    assert abs(best["cost_before_fees"] - 5 * 0.90) < 1e-9
    assert best["verified"] == (best["net_dollars"] > 0)
    assert best["net_dollars"] < gross                                   # fees taken


def test_no_trade_when_nothing_pays():
    above = B.digital(6700.00)
    quotes = [B.Quote("thr", above, bid=0.48, ask=0.50, bid_size=5, ask_size=5),
              B.Quote("rng", B.range_(6700.00, math.inf), bid=0.47, ask=0.51, bid_size=5, ask_size=5)]
    best = B.most_dollars(B.legs_from_quotes(quotes))
    assert best["net_dollars"] == 0 and best["contracts"] == {} and best["status"] == "no profitable basket"


def test_exact_kalshi_fee_rounding_per_order():
    # 10 contracts at 0.20 and 10 at 0.40 in one order: 0.07*(10*.2*.8 + 10*.4*.6) = 0.28 exactly
    assert abs(B.kalshi_order_fee([(0.20, 10), (0.40, 10)]) - 0.28) < 1e-12
    assert B.kalshi_order_fee([(0.50, 1)]) == 0.02                      # 1.75 cents rounds up


def test_live_runner_reads_a_fast_file(monkeypatch, tmp_path):
    import gzip, json
    from samebet import basket_live as BL
    monkeypatch.setattr(BL, "LIVE", str(tmp_path))
    monkeypatch.setattr(BL, "OUT", str(tmp_path / "out"))
    monkeypatch.setattr(BL, "previous_close", lambda day: 6690.0)
    day = "2026-11-25"
    def poly(phase, req, bid, ask):
        bt = int(__import__("pandas").Timestamp(req).timestamp() * 1000)
        return {"kind": "poly", "phase": phase, "req": req, "recv": req, "book_time": str(bt), "fee_rate": 0.05,
                "bids": [[str(bid), "10"]], "asks": [[str(ask), "10"]]}
    rows = [
        {"kind": "meta", "ticker": "KXINXU-26NOV25H1600-T6699.9999", "series": "KXINXU", "strike_type": "greater",
         "floor_strike": 6699.9999, "cap_strike": None},
        {"kind": "meta", "ticker": "KXINX-26NOV25H1600-B1", "series": "KXINX", "strike_type": "less",
         "floor_strike": None, "cap_strike": 6700},
        {"kind": "meta", "ticker": "KXINX-26NOV25H1600-T2", "series": "KXINX", "strike_type": "greater",
         "floor_strike": 6699.9999, "cap_strike": None},
    ]
    for i, (req, rng_bid) in enumerate((("2026-11-25T15:00:00.000+00:00", 0.45), ("2026-11-25T15:00:10.000+00:00", 0.52),
                                        ("2026-11-25T15:00:20.000+00:00", 0.52), ("2026-11-25T13:00:00.000+00:00", 0.52))):
        rows += [poly("before", req, 0.60, 0.62),
                 {"kind": "kalshi", "series": "KXINXU", "req": req, "recv": req, "n": 1,
                  "changes": [["KXINXU-26NOV25H1600-T6699.9999", 0.40, 0.42, 5.0, 5.0]]},
                 {"kind": "kalshi", "series": "KXINX", "req": req, "recv": req, "n": 2,
                  "changes": [["KXINX-26NOV25H1600-B1", 0.50, 0.60, 9.0, 9.0],
                              ["KXINX-26NOV25H1600-T2", rng_bid, 0.55, 3.0, 9.0]]},
                 poly("after", req, 0.60, 0.62)]
    (tmp_path / day).mkdir()
    with gzip.open(tmp_path / day / "fast.jsonl.gz", "wt") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")
    out = BL.analyze(day)
    assert out["reads"] == 3                                     # the 8:00 ET read is before the open
    k = out["kalshi"]
    # the top bracket pays exactly what "6700 or above" pays, so YES on one + NO on the other covers $1:
    # read 1: 0.42 + (1 - 0.45) = 0.97 (3 contracts shown; 3c each is less than the fees)
    # reads 2-3: 0.42 + (1 - 0.52) = 0.90 (10c each beats the fees)
    assert k["cheapest_ever_before_fees"] == 0.90 and k["reads_under_1_before_fees"] == 3
    assert k["status_counts"] == {"verified candidate": 2, "no profitable basket": 1}
    assert k["best_verified_dollars"] == round(3 * 0.10 - 0.06 - 0.06, 4)   # each leg's fee rounds up to 6c
    assert k["reads_where_quotes_contradict"] == 2              # after fees, read 1's quotes still fit one set of odds


def _write_fast(tmp_path, day, rows):
    import gzip, json
    (tmp_path / day).mkdir(exist_ok=True)
    with gzip.open(tmp_path / day / "fast.jsonl.gz", "wt") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")


def test_failed_or_missing_kalshi_quotes_are_never_reused(monkeypatch, tmp_path):
    from samebet import basket_live as BL
    monkeypatch.setattr(BL, "LIVE", str(tmp_path))
    meta = [{"kind": "meta", "ticker": "A", "series": "KXINXU", "strike_type": "greater", "floor_strike": 6699.9999},
            {"kind": "meta", "ticker": "R", "series": "KXINX", "strike_type": "greater", "floor_strike": 6699.9999}]
    k = lambda cyc, series, ok=True, changes=(), removed=(): {"kind": "kalshi", "series": series, "cycle": cyc, "ok": ok,
                                                             "req": f"t{cyc}", "changes": list(changes), "removed": list(removed)}
    rows = meta + [
        k(1, "KXINXU", changes=[["A", 0.38, 0.40, 5, 5]]), k(1, "KXINX", changes=[["R", 0.45, 0.50, 5, 5]]),
        k(2, "KXINXU", ok=False), k(2, "KXINX", changes=[["R", 0.50, 0.55, 5, 5]]),    # A's list failed
        k(3, "KXINXU", removed=["A"]), k(3, "KXINX"),                                     # A no longer listed
    ]
    _write_fast(tmp_path, "2026-11-25", rows)
    got = [(t, sorted(top)) for t, top, *_ in BL.cycles("2026-11-25")]
    assert got == [("t1", ["A", "R"]), ("t2", ["R"]), ("t3", ["R"])]


def test_recorder_marks_failed_and_removed_lists(monkeypatch, tmp_path):
    from samebet import recorder
    import gzip, json
    monkeypatch.setattr(recorder, "LIVE", str(tmp_path))
    monkeypatch.setattr(recorder, "poly_top", lambda d, phase: None)
    answers = iter([
        {"above": ([{"ticker": "A"}, {"ticker": "B"}], {"status": 200}), "ranges": ([], {"status": 200})},
        {"above": ([], {"status": 503}), "ranges": ([], {"status": 200})},
        {"above": ([{"ticker": "B"}], {"status": 200}), "ranges": ([], {"status": 200})},
    ])
    monkeypatch.setattr(recorder, "kalshi_lists", lambda d: next(answers))
    st = recorder.FastState()
    d = __import__("datetime").date(2026, 11, 25)
    for _ in range(3):
        recorder.fast_cycle(d, st)
    with gzip.open(tmp_path / "2026-11-25" / "fast.jsonl.gz", "rt") as f:
        rows = [json.loads(l) for l in f if '"KXINXU"' in l and '"kind": "kalshi"' in l]
    assert [r["cycle"] for r in rows] == [1, 2, 3]
    assert rows[1]["ok"] is False and "changes" not in rows[1]
    assert rows[2]["removed"] == ["A"] and rows[2]["ok"] is True


def test_higher_odds_mean_strictly_higher_not_poly_payoff():
    from samebet import basket_live as BL
    c = 6700.00
    tie_only = [B.Quote("at or above c", B.digital(c), bid=1.0, ask=1.0),
                B.Quote("at or above c+0.01", B.digital(c + 0.01), bid=0.0, ask=0.0)]   # all odds on a tie
    assert B.odds_range(tie_only, B.poly_up(c), fees=False) == (0.5, 0.5)
    assert B.odds_range(tie_only, BL.higher_event(c), fees=False) == (0.0, 0.0)


def test_cash_replay_catches_a_break_even_basket():
    # complementary one-contract legs at 0.479 and 0.480: linear fees leave +0.006, but each buy
    # debits $0.50 after the fee and the balance is aligned to the cent, so it's $1.00 for $1.00
    legs = [B.Leg("YES", B.digital(6700.00), 0.479, 1), B.Leg("NO", B.digital(6700.00).complement(), 0.480, 1)]
    res = B.most_dollars(legs)
    assert res["status"] == "no verified candidate" and res["net_dollars"] <= 0
    assert B.kalshi_debit(0.479, 1) == 0.50 and B.kalshi_debit(0.480, 1) == 0.50
    assert abs(B.kalshi_debit(0.479, 1, precision=0.0001) - 0.4965) < 1e-12   # direct member


def test_odds_range_refuses_options():
    with pytest.raises(ValueError):
        B.odds_range([B.Quote("call", B.call(100.0), bid=1.0, ask=1.2)], B.digital(100.0))


@pytest.mark.parametrize("marked", [True, False])
def test_no_quote_carries_over_between_recorder_runs(monkeypatch, tmp_path, marked):
    # morning run: cycle 65 lists only A; afternoon run restarts at cycle 1 and lists only B
    from samebet import basket_live as BL
    monkeypatch.setattr(BL, "LIVE", str(tmp_path))
    meta = [{"kind": "meta", "ticker": t, "series": "KXINXU", "strike_type": "greater", "floor_strike": k}
            for t, k in (("A", 6699.9999), ("B", 6704.9999))]
    def k(run, cyc, changes, full):
        r = {"kind": "kalshi", "series": "KXINXU", "cycle": cyc, "ok": True, "req": f"{run}-{cyc}",
             "changes": changes, "removed": []}
        if marked:                       # new files carry a run id and a 'full' flag
            r.update({"run": run, "full": full})
        return r
    rows = meta + [k("am", 64, [["A", 0.38, 0.40, 5, 5]], True), k("am", 65, [], False),
                   k("pm", 1, [["B", 0.30, 0.32, 5, 5]], True)]
    _write_fast(tmp_path, "2026-11-25", rows)
    got = [sorted(top) for _, top, *_ in BL.cycles("2026-11-25")]
    assert got == [["A"], ["A"], ["B"]]
