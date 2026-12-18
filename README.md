# Corporate Tariff Hedging in Tokenized Event Markets

Code and data for the ECE 473 final paper by Lennie Kiguru and Sophie Ryan (Group 23, Princeton, Fall 2026).

**Question.** Can tokenized prediction markets (Kalshi and Polymarket) give small U.S. importers the tariff hedge that traditional finance won't, and how does that hedge compare with a frictionless benchmark (the S&P 500) and with liquid market proxies?

| Folder | Paper section | What it holds |
|---|---|---|
| `samebet/` | Hypothesis 1, S&P 500 control | Cross-venue tool for Kalshi, Polymarket and SPX options on the S&P 500 daily close: fee models, the super-replication LP, the live recorder and the scoring. Results in `samebet/output/`. |
| `tariff_hedge/` | Hypothesis 2, tariff hedge | Tariff contracts, the "no U.S.–Canada deal" backtest, the LP ladder, the 20,000-season simulation, and `TariffPolicy.sol`, a smart contract that pays the importer when UMA settles each market. |
| `liquid_proxy_benchmark/` | Hypothesis 3, liquid proxies | Regressions of daily changes in the "No deal by Dec 31" price on the Canadian dollar, Canadian equities (EWC), U.S. retail equities (XRT), the Dow Jones Transportation Average and the S&P 500. Table 1 and Figures 3 and 4 come from here. |
| `tests/` | | Tests for the S&P tool (payoffs checked at every close in 1-cent steps). |

All results come from public market data. No real trades were placed.

## Run it

```bash
pip install -r requirements.txt

# Hypothesis 1: S&P 500 control (downloads Kalshi and Polymarket history, then scores it)
python -m samebet.run
python -m pytest tests

# Hypothesis 3: liquid proxy benchmark (uses the data in liquid_proxy_benchmark/raw)
cd liquid_proxy_benchmark
python scripts/make_paper_figures.py raw out   # Table 1 and Figures 3 and 4
python scripts/benchmark.py raw out            # full statistics, robustness checks
```

**Note on Section 1 numbers.** The paper's historical S&P figures (390 five-minute windows) come from an earlier run over Nov 18–24, 2026. The committed `samebet/output/` is a later run over Nov 20–27 (354 windows), which also finds 0 profitable bracket baskets. Live results for all seven recorded days (Nov 25 to Dec 7) are in `samebet/output/live/`.

`tariff_hedge/` has its own README with run steps for the Python package and the contract tests.

## Data sources

- Kalshi public API: `KXINX`, `KXINXU`, and the tariff and U.S.–Canada deal markets.
- Polymarket Gamma API and price history (`data-api.polymarket.com/v2/prices-history`).
- Federal Reserve Economic Data (FRED): `DEXCAUS`, `DJTA`, `SP500`.
- Nasdaq.com historical prices: EWC and XRT daily closes.
- SPXW same-day options: Databento when an API key is set; the live recorder logged 15-minute-delayed Yahoo Finance quotes, used only as a sanity check.

## Fees used throughout

- Kalshi: 0.07 × contracts × P × (1 − P), rounded up to the cent per order.
- Polymarket: 0.05 × contracts × P × (1 − P) for finance markets, 0.01 for politics and economics from Nov 20, 2026.
