# Same Bet, Two Prices

Kalshi and Polymarket sell bets on the S&P 500's daily close. Same-day S&P options price the
exact same payoff. This tool lines all three up in 5-minute blocks and asks: is the same bet
ever sold at two prices far enough apart to lock in a profit after fees? And when it isn't,
how much does a regular buyer overpay compared with the options price?

## Scope

| Setting | Value | Where to change it |
|---|---|---|
| Underlying | Official S&P 500 daily close (4pm ET, 1pm on half days) | |
| Window | Last 5 completed trading days | `SAMEBET_DAYS` |
| Time grid | 5-minute blocks, 9:35 to the close, New York time | `config.BLOCK_MIN` |
| Strikes | 8 Kalshi strikes nearest the level Kalshi priced as a coin flip at 9:35 | `SAMEBET_STRIKES` (5 to 10) |
| Kalshi | `KXINXU` (S&P at or above K) and `KXINX` (S&P range brackets) | `config.py` |
| Polymarket | "S&P 500 (SPX) Up or Down", only if its rules settle on the official close | `config.py` |
| Options | SPXW same-day quotes (Databento), or SPY bars (Alpaca), or none | `SAMEBET_OPTIONS` |

## What it tests

1. **Options floor and ceiling.** A call spread from K to K+5 can never pay more than "closes at or
   above K", and one from K−5 to K can never pay less. So options give a guaranteed price floor and
   ceiling for every Kalshi contract, at prices we could actually trade.
2. **Guaranteed profit after fees.** Buy Kalshi YES and sell the floor spread, or buy Kalshi NO and
   buy the ceiling spread. Both pay at least zero at every possible close, so any cash left after
   fees is free money. The funnel counts how many gaps survive each filter.
3. **Kalshi range brackets.** Exactly one bracket wins, so buying YES on all of them pays $1.
4. **Kalshi vs Polymarket.** Polymarket's "Up" pays when the close beats yesterday's close.
   Kalshi YES at a lower strike plus Polymarket Down, or Polymarket Up plus Kalshi NO at a higher
   strike, pays at least $1 at every close, ties included.
5. **Overpay.** Ask + fee − options fair value: what a regular buyer pays above the options price.
6. **Lead-lag and accuracy.** Which price moves first, and which forecast scores better.

`tests/test_samebet_pricing.py` checks every payoff claim above at every close in 1-cent steps.

## Run it on a laptop

```bash
pip install -r samebet/requirements.txt streamlit
python -m samebet.run             # downloads and analyzes; resumes from samebet/raw/
streamlit run samebet/app.py      # the dashboard
```

## Output files

| File | One row per |
|---|---|
| `kalshi_vs_options.csv` | Day × 5-minute block × Kalshi strike: bid, ask, fee, options fair value, floor and ceiling, overpay, guaranteed-profit test |
| `polymarket.csv` | Day × block: Polymarket "Up" price, Kalshi's odds and the options odds at the same level |
| `cross_venue.csv` | Day × block: best Kalshi + Polymarket pair and its profit after fees |
| `bundles.csv` | Day × block: all-YES and all-NO cost on Kalshi's range brackets |
| `levels.csv` | Day × block: S&P level from options (put-call parity) and Kalshi's coin-flip level |
| `options_blocks.csv` | Day × block × option: bid, ask, sizes |
| `summary.json` | Headline numbers, funnel, lead-lag, accuracy, fees used, notes |
| `run_log.csv` | Every API call and its HTTP status |

## Limits

- Kalshi's history has prices but not order sizes, so the size filter covers the options legs only.
- Polymarket's history has a price per interval but no bid/ask, so its tests are indicative.
- Fees come from `config.py` and the Kalshi series settings. Check them against each venue's
  current fee page before quoting results.
- Five trading days is a small sample. Report rates and ranges, not an "edge".
