# tariffhedge

Our S&P "cheapest $1 basket" LP, pointed at tariff risk for a small importer.

**Finding (snapshot of Dec 2, 2026):** contracts that name a tariff paid $0 when the 50% Section 338 tariff on Canadian goods hit (Aug 22, 2026). Buying "No" on Polymarket's monthly "US-Canada agreement to lower tariffs by <month end>?" market paid in every month the tariff stayed. Liquidity limits how much protection a firm can buy.

## Files

| File | What it does |
|---|---|
| `tariffhedge/fees.py` | Kalshi fee (0.07 · C · P(1−P), rounded up per order) and Polymarket fee (market's own rate, takers only) |
| `tariffhedge/lp.py` | The hedge LP: cheapest basket that pays at least the loss in every state, walking each order book; or the largest guaranteed share of the loss for a budget |
| `tariffhedge/backtest.py` | Rolling monthly "no deal" hedge, Aug 22 to Nov 30, 2026, plus the "what if the deal had come" path |
| `tariffhedge/run.py` | Builds every number (backtest, budget sensitivity, December LP on live books, China direct contract) into `out/results.json` |
| `tariffhedge/export_dashboard.py` | Writes the row files the interactive dashboard reads |
| `tariffhedge/fetch.py` | Live pull from Polymarket (Gamma + CLOB) and Kalshi (Trade API v2). Run on a laptop or GitHub Actions |
| `data/snapshot_2026-12-02.json` | The data we pulled on Dec 1–2, 2026 |
| `tariffhedge/ladder.py` | The LP ladder: "No deal by month j" contracts sized so the payout matches the duty already paid whenever the deal comes, on real Aug 27 prices |
| `tariffhedge/sim.py` | Monte Carlo strategy lab: 20,000 simulated tariff seasons, odds of success per strategy |
| `tariffhedge/export_lab.py` | Row files for the strategy-lab charts |
| `tests/test_tool.py` | 9 tests, including that the LP reproduces our S&P worked example ($1.00 → $1.05 with fees) |

## Run

```
pip install numpy scipy requests pytest
python -m pytest -q tests
python -m tariffhedge.run data/snapshot_2026-12-02.json out/results.json
python -m tariffhedge.fetch --out data/snapshot_live.json   # needs internet access to the APIs
```

`fetch.py` writes a fuller live snapshot in a slightly different shape from the hand-checked Dec 2 file; `run.py` reads the Dec 2 shape.

## Caveats

- Backtest entry prices are Polymarket daily price-history points (mid or last), plus a slippage allowance, not order-book asks.
- "Fillable" uses a rule of thumb (our trade under 10% of the market's lifetime volume).
- The Polymarket deal market counts a deal lowering any US tariff on Canada; Kalshi's exact Section 338 deal market (KXUSCANADA338DEAL) held 492 contracts on Dec 2.
- US residents can't trade on Polymarket.com. Measurement and paper trading only.
- Each monthly deal market shows two UMA proposals in Gamma; whether those were disputes is unverified.

## New: robustness, Kalshi leg, and the on-chain policy

- `python -m tariffhedge.robust` rebuilds the ladder on every day Aug 22 to Nov 30 (writes `out/robust.json`).
- `contracts/src/TariffPolicy.sol` holds the ladder's "No" shares (Polymarket's ERC-1155 positions in Gnosis Conditional Tokens) and pays the importer in USDC when UMA resolves each market. Anyone can trigger a payout; money can only go to the insured.
- `cd contracts && npm install && node test.js` compiles it with solc 0.8.26 and runs 9 tests on a local chain (mocks of USDC and the CTF; no real network, no real money).
- To deploy for real you would plug in each market's conditionId and "No" token id from Polymarket's Gamma API. Not done: measurement only.
