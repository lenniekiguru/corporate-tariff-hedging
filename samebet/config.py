"""
Every setting the tool uses, in one place. Change a number here and rerun.

Scope (agreed for feasibility):
  - underlying: the official S&P 500 daily close (4pm ET, 1pm on half days)
  - window: the last N_DAYS completed trading days
  - time grid: 5-minute blocks from 9:35 to the close, New York time
  - strikes: the N_STRIKES Kalshi strikes nearest the index level at the open of each day
"""
import os

# ---- scope -------------------------------------------------------------------------------
N_DAYS = int(os.environ.get("SAMEBET_DAYS", 5))      # last N completed trading days
BLOCK_MIN = 5                                          # minutes per block
N_STRIKES = int(os.environ.get("SAMEBET_STRIKES", 8))  # 5 to 10 strikes nearest the level
STRIKE_STEP = 5.0                                      # Kalshi KXINXU and SPXW strikes are 5 points apart
POOL_POINTS = 300.0   # download Kalshi strikes within this many points of yesterday's close

# ---- venues ------------------------------------------------------------------------------
KALSHI_API = "https://api.elections.kalshi.com/trade-api/v2"
KALSHI_ABOVE = "KXINXU"   # "S&P 500 at or above K at 4pm" (one digital per strike)
KALSHI_RANGE = "KXINX"    # "S&P 500 between A and B at 4pm" (brackets that cover every outcome)
KALSHI_RATE = 4.0         # requests per second (Kalshi's public limit is about 6)

POLY_GAMMA = "https://gamma-api.polymarket.com"
POLY_CLOB = "https://clob.polymarket.com"
POLY_DATA = "https://data-api.polymarket.com"     # public trade history (timestamped fills)
POLY_SLUG = "spx-up-or-down-on-{month}-{day}-{year}"   # e.g. spx-up-or-down-on-november-19-2026
# Polymarket's price history is stamped one sampling interval later than Kalshi's candles.
# Evidence (Nov 13-19): changes line up best at a lag of exactly one interval at BOTH the
# 5-minute grid (corr 0.93 vs 0.17 at zero) and the 1-minute grid (0.81 vs 0.06). A real
# reaction delay would not scale with the grid, so this is a labeling offset. We shift
# Polymarket back by one interval and also report the unshifted numbers.
POLY_SHIFT_INTERVALS = int(os.environ.get("SAMEBET_POLY_SHIFT", 1))

# ---- fees --------------------------------------------------------------------------------
# Kalshi taker fee per order: RATE x multiplier x contracts x P x (1 - P), rounded up so the
# order's cost plus fee lands on the account's balance precision. Regular (non-direct) accounts
# are kept in whole cents; direct members in $0.0001 (docs.kalshi.com, "Fee rounding").
# The multiplier is read from the series at run time; this is only the fallback.
KALSHI_FEE_RATE = 0.07
KALSHI_FEE_MULT_DEFAULT = 1.0
KALSHI_FEE_PRECISION = float(os.environ.get("SAMEBET_KALSHI_FEE_PRECISION", 0.01))
# Size used when Kalshi is hedged with options: one 5-point SPXW spread pays up to $500,
# which matches 500 Kalshi contracts.
KALSHI_HEDGE_SIZE = 500
# Polymarket taker fee per share: RATE x P x (1 - P), makers pay nothing. Each market lists its
# own rate (feeSchedule.rate); the SPX Up or Down markets list 0.05 (checked Nov 25, 2026).
# This fallback is used only when a market record has no rate.
POLY_FEE_RATE = float(os.environ.get("SAMEBET_POLY_FEE", 0.05))
# Cross-venue pairs need K <= c or K > c, where c is Polymarket's previous close (WSJ). Our c
# comes from Kalshi's settlement, so strikes this close to c are skipped in case sources differ.
CROSS_GUARD_POINTS = 0.50
# Options: commission + exchange fees per contract per leg, in dollars. A spread has 2 legs.
OPT_FEE_PER_CONTRACT = float(os.environ.get("SAMEBET_OPT_FEE", 1.00))
OPT_MULTIPLIER = 100

# ---- options data ------------------------------------------------------------------------
# "databento": SPXW 0DTE NBBO quotes (exact match with the S&P close; needs DATABENTO_API_KEY)
# "alpaca":    SPY 0DTE 5-minute bars (free, trade prices only, a proxy; needs ALPACA keys)
# "none":      skip options; compare Kalshi and Polymarket only
# "auto":      databento if its key is set, else alpaca if its keys are set, else none
OPTIONS_PROVIDER = os.environ.get("SAMEBET_OPTIONS", "auto")
DATABENTO_DATASET = "OPRA.PILLAR"
DATABENTO_SCHEMA = os.environ.get("SAMEBET_DBN_SCHEMA", "cbbo-1m")
DATABENTO_MAX_COST = float(os.environ.get("SAMEBET_DBN_MAX_COST", 10.0))  # dollars; stop above this
OPTION_STRIKE_PAD = 20.0   # also pull options this many points beyond the outer Kalshi strikes

ALPACA_DATA = "https://data.alpaca.markets"

# ---- files -------------------------------------------------------------------------------
HERE = os.path.dirname(os.path.abspath(__file__))
RAW = os.path.join(HERE, "raw")        # every API response, saved as returned (not committed)
OUT = os.path.join(HERE, "output")     # tidy results (committed)

# ---- NYSE calendar, 2026 -----------------------------------------------------------------
HOLIDAYS = {"2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25",
            "2026-06-19", "2026-07-03", "2026-09-07", "2026-11-26", "2026-12-25"}
HALF_DAYS = {"2026-11-27", "2026-12-24"}   # close at 1pm ET
