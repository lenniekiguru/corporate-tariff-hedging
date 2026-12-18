"""Stock and currency benchmark for the tariff hedge.

Question: could a small importer get the protection of the "No US-Canada deal"
contract by trading a liquid stock, ETF or currency instead?

Driver: Polymarket "US-Canada diplomatic agreement to lower tariffs by December 31?"
(Yes price). The importer's hedge is long "No" = 1 - Yes.

Usage: python3 -I benchmark.py <raw_dir> <out_dir>
Optional extra proxies: put extra_<TICKER>.csv in raw_dir with Date + Close (or Close/Last or Adj Close) columns.
"""
import json, sys, os, glob
import numpy as np, pandas as pd

RAW, OUT = sys.argv[1], sys.argv[2]
os.makedirs(OUT, exist_ok=True)
START, END = pd.Timestamp("2026-08-24"), pd.Timestamp("2026-11-30")
BIG = 0.08  # a "big day": deal odds move 8c or more between two trading-day closes


# ---------- deal odds ----------
def load_pm(path):
    rows = json.load(open(path))
    rows = rows["data"] if isinstance(rows, dict) else rows
    s = pd.Series({pd.Timestamp(r["timestamp"], unit="s", tz="UTC"): r["price"]
                   for r in rows if r.get("resolution_seconds")})
    return s.sort_index()

pm12 = load_pm(f"{RAW}/dec31_max.json")      # 00:00 and 12:00 UTC, from Aug 24
pm1h = load_pm(f"{RAW}/dec31_1h.json")       # hourly, from Sep 18


def yes_at_evening(day):
    """Yes price at 00:00 UTC after `day` (8pm ET in Sep-Oct, 7pm ET in Nov)."""
    t = pd.Timestamp(day).tz_localize("UTC") + pd.Timedelta(days=1)
    s = pm12[:t]
    return s.iloc[-1] if len(s) else np.nan


def et_hour_utc(day, et_hour):
    """UTC timestamp of a given New York clock hour on `day` (handles the Nov 1 clock change)."""
    return pd.Timestamp(day).replace(hour=et_hour).tz_localize("America/New_York").tz_convert("UTC")


def yes_at_et(day, et_hour):
    t = et_hour_utc(day, et_hour)
    s = pm1h[:t]
    return s.iloc[-1] if len(s) and (t - s.index[-1]) <= pd.Timedelta(hours=2) else np.nan


# ---------- proxies ----------
def load_fred(name):
    df = pd.read_csv(f"{RAW}/{name}.csv")
    df.columns = ["date", "v"]
    df["date"] = pd.to_datetime(df["date"])
    df["v"] = pd.to_numeric(df["v"], errors="coerce")
    return df.dropna().set_index("date")["v"]


def load_extra(path):
    df = pd.read_csv(path)
    cols = {c.lower().strip(): c for c in df.columns}
    dcol = cols.get("date")
    ccol = next((cols[k] for k in ("adj close", "adj close**", "close/last", "close", "close*") if k in cols), None)
    s = pd.Series(pd.to_numeric(df[ccol].astype(str).str.replace("$", "").str.replace(",", ""), errors="coerce").values,
                  index=pd.to_datetime(df[dcol])).dropna().sort_index()
    return s


proxies = {}
# Canadian dollar: FRED quotes CAD per USD at noon in New York; invert so "up" = CAD stronger.
proxies["CAD"] = dict(label="Canadian dollar (vs USD)", px=1 / load_fred("DEXCAUS"), et_hour=12,
                      source="FRED DEXCAUS (noon NY buying rate)")
proxies["TRAN"] = dict(label="Dow Jones Transportation Avg (what IYT tracks)", px=load_fred("DJTA"), et_hour=16,
                       source="FRED DJTA (daily close)")
proxies["SPX"] = dict(label="S&P 500 (control)", px=load_fred("SP500"), et_hour=16, source="FRED SP500 (daily close)")
for p in sorted(glob.glob(f"{RAW}/extra_*.csv")):
    tk = os.path.basename(p)[6:-4].upper()
    proxies[tk] = dict(label=tk, px=load_extra(p), et_hour=16, source=os.path.basename(p))


def frame(px, et_hour, align):
    px = px[(px.index >= START) & (px.index <= END)]
    if align == "evening":
        yes = pd.Series([yes_at_evening(d) for d in px.index], index=px.index)
    else:
        yes = pd.Series([yes_at_et(d, et_hour) for d in px.index], index=px.index)
    df = pd.DataFrame({"px": px, "yes": yes}).dropna()
    df["r"] = np.log(df["px"]).diff()
    df["dno"] = -df["yes"].diff()            # change in the "No deal" price, in dollars per contract
    df["r_next"] = df["r"].shift(-1)
    return df.dropna(subset=["r", "dno"])


def stats(df, col="r"):
    d = df.dropna(subset=[col])
    x, y = d[col].values, d["dno"].values
    rho = np.corrcoef(x, y)[0, 1]
    beta = np.cov(x, y, ddof=1)[0, 1] / np.var(x, ddof=1)   # $ of "No" per unit log return
    n = len(d)
    t = rho * np.sqrt((n - 2) / (1 - rho ** 2))
    return dict(n=n, rho=rho, r2=rho ** 2, beta=beta, t=t)


rows, big_rows = [], []
for tk, p in proxies.items():
    ev = frame(p["px"], p["et_hour"], "evening")
    s0 = stats(ev)
    s1 = stats(ev, "r_next")
    hr = frame(p["px"], p["et_hour"], "hourly")
    sh = stats(hr) if len(hr) > 10 else dict(n=0, rho=np.nan, r2=np.nan)

    # Big days: the "No deal" price moved 8c or more.
    big = ev[ev["dno"].abs() >= BIG].copy()
    # A proxy "helps" on a big day if its fitted hedge P&L has the same sign as the No-price move.
    big["hedge_pnl"] = s0["beta"] * big["r"]
    helped = int((np.sign(big["hedge_pnl"]) == np.sign(big["dno"])).sum())
    # Typical size of the proxy's hedge P&L on big days vs the No move it is meant to offset.
    offset = (big["hedge_pnl"].abs().sum() / big["dno"].abs().sum()) if len(big) else np.nan
    # Expected direction (economics, not fitted): when a deal gets less likely ("No" up),
    # Canada-exposed assets should fall, so a short pays. Count big days where the proxy fell when No rose.
    expected = int((np.sign(big["r"]) == -np.sign(big["dno"])).sum())
    big_abs_move = big["r"].abs().mean()
    typical_abs_move = ev["r"].abs().mean()
    from math import comb
    p_dir = sum(comb(len(big), k) for k in range(expected, len(big) + 1)) / 2 ** len(big) if len(big) else np.nan
    for d, rr in big.iterrows():
        big_rows.append(dict(proxy=tk, date=d.date(), dno=rr["dno"], proxy_ret=rr["r"]))

    # Dollar test: replicate the "No" contract with the best-fit (hindsight) proxy position.
    no_gain = ev["dno"].sum()
    proxy_gain = (s0["beta"] * ev["r"]).sum()
    # Remaining variance after hedging, as a share of unhedged daily variance.
    resid = ev["dno"] - s0["beta"] * ev["r"]
    rows.append(dict(proxy=tk, label=p["label"], source=p["source"], days=s0["n"],
                     corr=s0["rho"], r2=s0["r2"], t_stat=s0["t"],
                     corr_next_day=s1["rho"], r2_next_day=s1["r2"],
                     corr_hourly_aligned=sh["rho"], r2_hourly_aligned=sh["r2"], days_hourly=sh["n"],
                     big_days=len(big), big_days_helped=helped, big_day_offset=offset,
                     big_days_expected_dir=expected, p_expected_dir=p_dir,
                     big_day_abs_move=big_abs_move, typical_abs_move=typical_abs_move,
                     no_gain_per_contract=no_gain, proxy_gain_per_contract=proxy_gain,
                     share_replicated=proxy_gain / no_gain,
                     risk_left=resid.var(ddof=1) / ev["dno"].var(ddof=1),
                     proxy_move_window=ev["px"].iloc[-1] / ev["px"].iloc[0] - 1,
                     beta=s0["beta"]))

res = pd.DataFrame(rows)

# All proxies together (multiple regression), on dates every proxy shares.
evs = {tk: frame(p["px"], p["et_hour"], "evening") for tk, p in proxies.items()}
common = sorted(set.intersection(*[set(e.index) for e in evs.values()]))
X = np.column_stack([evs[tk].loc[common, "r"].values for tk in proxies] + [np.ones(len(common))])
y = evs["SPX"].loc[common, "dno"].values
coef, *_ = np.linalg.lstsq(X, y, rcond=None)
r2_all = 1 - ((y - X @ coef) ** 2).sum() / ((y - y.mean()) ** 2).sum()
k = len(proxies)
r2_all_adj = 1 - (1 - r2_all) * (len(y) - 1) / (len(y) - k - 1)

res.to_csv(f"{OUT}/benchmark_table.csv", index=False)
pd.DataFrame(big_rows).to_csv(f"{OUT}/big_days.csv", index=False)
summary = dict(window=[str(START.date()), str(END.date())], big_day_threshold=BIG,
               combined_r2=r2_all, combined_r2_adj=r2_all_adj, combined_days=len(common),
               proxies=list(proxies))
json.dump(summary, open(f"{OUT}/summary.json", "w"), indent=1, default=float)
pd.set_option("display.width", 250)
print(res.drop(columns=["label", "source"]).round(3).to_string(index=False))
print("combined R2", round(r2_all, 3), "adj", round(r2_all_adj, 3), "days", len(common))
print(pd.DataFrame(big_rows).query("proxy=='SPX'").round(4).to_string(index=False))
