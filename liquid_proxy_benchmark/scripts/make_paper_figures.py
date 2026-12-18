"""Hypothesis 3 (liquid proxy benchmark): Table 1 and Figures 3 and 4 in one script.

Question: could a small importer get the protection of the "No U.S.-Canada deal" contract
by shorting a liquid stock, ETF or currency instead?

Driver: Polymarket "US-Canada diplomatic agreement to lower tariffs by December 31?" (Yes price).
The importer's hedge is long "No" = 1 - Yes, sampled at 00:00 UTC (evening after the U.S. close).

Inputs in <raw_dir>:
  dec31_max.json                      Polymarket price history for the Dec 31 market (interval=max)
  DEXCAUS.csv, DJTA.csv, SP500.csv    FRED downloads
  extra_EWC.csv, extra_XRT.csv        Nasdaq.com historical prices (Date, Close/Last)

Outputs in <out_dir>:
  benchmark_table.csv                 the numbers behind Table 1
  table1_proxy_benchmark.png          Table 1
  figure3_proxy_scatter.png/.pdf      Figure 3
  figure4_deal_odds_and_proxies.png/.pdf   Figure 4

Usage: python make_paper_figures.py <raw_dir> <out_dir>
"""
import json, os, sys
from math import comb
import numpy as np, pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
from matplotlib.lines import Line2D
from scipy import stats as st

RAW, OUT = sys.argv[1], sys.argv[2]
os.makedirs(OUT, exist_ok=True)
START, END = pd.Timestamp("2026-08-24"), pd.Timestamp("2026-11-30")
BIG = 0.08  # a "large-move day": the No price moves 8 cents or more between two trading-day closes

# ======================= data =======================
rows = json.load(open(f"{RAW}/dec31_max.json"))
rows = rows["data"] if isinstance(rows, dict) else rows
pm = pd.Series({pd.Timestamp(r["timestamp"], unit="s", tz="UTC"): r["price"]
                for r in rows if r.get("resolution_seconds")}).sort_index()


def yes_at_evening(day):
    """Yes price at 00:00 UTC after `day` (8pm ET in Sep-Oct, 7pm ET in Nov)."""
    s = pm[:pd.Timestamp(day).tz_localize("UTC") + pd.Timedelta(days=1)]
    return s.iloc[-1] if len(s) else np.nan


def load_fred(name):
    df = pd.read_csv(f"{RAW}/{name}.csv")
    df.columns = ["date", "v"]
    return pd.Series(pd.to_numeric(df["v"], errors="coerce").values, index=pd.to_datetime(df["date"])).dropna()


def load_nasdaq(path):
    df = pd.read_csv(path)
    cols = {c.lower().strip(): c for c in df.columns}
    close = next(cols[k] for k in ("adj close", "close/last", "close") if k in cols)
    px = pd.to_numeric(df[close].astype(str).str.replace("$", "").str.replace(",", ""), errors="coerce")
    return pd.Series(px.values, index=pd.to_datetime(df[cols["date"]])).dropna().sort_index()


# Canadian dollar: FRED quotes CAD per USD at noon in New York; inverted so "up" = stronger CAD.
proxies = {
    "CAD": 1 / load_fred("DEXCAUS"),
    "EWC": load_nasdaq(f"{RAW}/extra_EWC.csv"),
    "XRT": load_nasdaq(f"{RAW}/extra_XRT.csv"),
    "TRAN": load_fred("DJTA"),
    "SPX": load_fred("SP500"),
}
order = ["CAD", "EWC", "XRT", "TRAN", "SPX"]


def frame(px):
    """Daily proxy log return next to the daily change in the No price, on the proxy's trading days."""
    px = px[(px.index >= START) & (px.index <= END)]
    yes = pd.Series([yes_at_evening(d) for d in px.index], index=px.index)
    df = pd.DataFrame({"px": px, "yes": yes}).dropna()
    df["r"] = np.log(df["px"]).diff()
    df["dno"] = -df["yes"].diff()
    return df.dropna()


# ======================= statistics =======================
frames, results = {}, []
for k in order:
    ev = frame(proxies[k])
    frames[k] = ev
    x, y = ev["r"].values, ev["dno"].values
    n = len(ev)
    rho = np.corrcoef(x, y)[0, 1]
    t = rho * np.sqrt((n - 2) / (1 - rho ** 2))
    big = ev[ev["dno"].abs() >= BIG]
    # Expected direction: when a deal gets less likely (No up), the proxy should fall, so a short pays.
    expected = int((np.sign(big["r"]) == -np.sign(big["dno"])).sum())
    results.append(dict(proxy=k, days=n, corr=rho, r2=rho ** 2, p_value=2 * st.t.sf(abs(t), n - 2),
                        big_days=len(big), big_days_expected_dir=expected,
                        p_expected_dir=sum(comb(len(big), j) for j in range(expected, len(big) + 1)) / 2 ** len(big)))
res = pd.DataFrame(results).set_index("proxy")
res.to_csv(f"{OUT}/benchmark_table.csv")
print(res.round(3).to_string())

# ======================= style =======================
plt.rcParams.update({
    "font.family": "serif", "font.serif": ["Liberation Serif", "TeX Gyre Termes", "Times New Roman"],
    "mathtext.fontset": "stix", "font.size": 9, "axes.labelsize": 9, "xtick.labelsize": 8, "ytick.labelsize": 8,
    "axes.linewidth": 0.6, "xtick.major.width": 0.6, "ytick.major.width": 0.6,
    "xtick.major.size": 3, "ytick.major.size": 3, "xtick.direction": "out", "ytick.direction": "out",
    "axes.spines.top": False, "axes.spines.right": False, "savefig.dpi": 300,
})
BLACK, MID, LIGHT, BAND = "#111111", "#7a7a7a", "#b8b8b8", "#ececec"
names = {"CAD": "Canadian dollar", "EWC": "Canadian equities (EWC)", "XRT": "U.S. retail equities (XRT)",
         "TRAN": "Dow Jones Transports", "SPX": "S&P 500"}
letters = "abcdefgh"

# ======================= Table 1 =======================
labels = {"CAD": "Canadian dollar", "EWC": "Canadian equities (EWC)", "XRT": "U.S. retail equities (XRT)",
          "TRAN": "Dow Jones Transportation Average", "SPX": "S&P 500 (control)"}
hdr = ["Instrument", "Days", "Correlation", "$R^2$", "Large-move days,\nexpected direction", "$p$-value"]
xs = [0.00, 0.46, 0.60, 0.70, 0.89, 0.99]
al = ["left", "right", "right", "right", "right", "right"]
fig = plt.figure(figsize=(6.5, 2.05))
ax = fig.add_axes([0.01, 0, 0.98, 1])
ax.axis("off")
ax.plot([0, 1], [0.93, 0.93], color="k", lw=1.0)
for x, h, a in zip(xs, hdr, al):
    ax.text(x, 0.895, h, ha=a, va="top", fontsize=9)
ax.plot([0, 1], [0.72, 0.72], color="k", lw=0.5)
yy = 0.685
for k in order:
    c = res.loc[k, "corr"]
    vals = [labels[k], f"{int(res.loc[k, 'days'])}", ("\u2212" if c < 0 else "") + f"{abs(c):.2f}",
            f"{res.loc[k, 'r2']:.3f}", f"{int(res.loc[k, 'big_days_expected_dir'])} of {int(res.loc[k, 'big_days'])}",
            f"{res.loc[k, 'p_value']:.2f}"]
    for x, v, a in zip(xs, vals, al):
        ax.text(x, yy, v, ha=a, va="top", fontsize=9)
    yy -= 0.105
ax.plot([0, 1], [yy + 0.02, yy + 0.02], color="k", lw=1.0)
fig.savefig(f"{OUT}/table1_proxy_benchmark.png", dpi=300)
plt.close(fig)

# ======================= Figure 3: scatter =======================
n = len(order)
ncols = 3 if n > 3 else n
nrows = int(np.ceil(n / ncols))
fig, axes = plt.subplots(nrows, ncols, figsize=(6.5, 2.3 * nrows + 0.2), sharey=True, squeeze=False)
flat = axes.ravel()
for i, (ax, k) in enumerate(zip(flat, order)):
    ev = frames[k]
    x, y = ev["r"].values * 100, ev["dno"].values * 100        # % return, cents
    big = np.abs(y) >= BIG * 100
    ax.axhline(0, color=LIGHT, lw=0.6, zorder=0)
    ax.axvline(0, color=LIGHT, lw=0.6, zorder=0)
    ax.scatter(x[~big], y[~big], s=9, color=MID, linewidths=0, zorder=2)
    ax.scatter(x[big], y[big], s=13, facecolors="white", edgecolors=BLACK, linewidths=0.7, zorder=3)
    b, a = np.polyfit(x, y, 1)
    xs_fit = np.linspace(x.min(), x.max(), 50)
    ax.plot(xs_fit, a + b * xs_fit, color=BLACK, lw=0.9, zorder=4)
    ax.text(0.04, 0.97, f"$R^2$ = {res.loc[k, 'r2']:.3f}\n$n$ = {int(res.loc[k, 'days'])}",
            transform=ax.transAxes, va="top", ha="left", fontsize=8)
    ax.set_title(f"({letters[i]}) {names[k]}", fontsize=9, loc="left", pad=4)
    ax.set_xlabel("Daily return (%)")
    lim = np.abs(x).max() * 1.1
    ax.set_xlim(-lim, lim)
    ax.yaxis.set_tick_params(labelleft=True)
for row in axes:
    row[0].set_ylabel("Change in \u201cNo deal\u201d price (\u00a2)")
for ax in flat[n:]:
    ax.axis("off")
    handles = [Line2D([], [], ls="", marker="o", ms=3.5, color=MID, mec=MID),
               Line2D([], [], ls="", marker="o", ms=4, mfc="white", mec=BLACK, mew=0.7),
               Line2D([], [], color=BLACK, lw=0.9)]
    ax.legend(handles, ["Ordinary trading day", "\u201cNo deal\u201d price moved 8\u00a2 or more", "OLS fit"],
              loc="center", frameon=False, fontsize=8, handletextpad=0.6)
fig.tight_layout(w_pad=1.0, h_pad=1.2)
fig.savefig(f"{OUT}/figure3_proxy_scatter.png")
fig.savefig(f"{OUT}/figure3_proxy_scatter.pdf")
plt.close(fig)

# ======================= Figure 4: time series =======================
ref = frames["SPX"]
no_px = (1 - ref["yes"]) * 100
bigd = ref.index[ref["dno"].abs() >= BIG]
fig, axes = plt.subplots(1 + n, 1, figsize=(6.5, (1.25 if n <= 3 else 1.05) * (1 + n) + 0.35), sharex=True)


def shade(ax):
    for d in bigd:
        ax.axvspan(d - pd.Timedelta(hours=14), d + pd.Timedelta(hours=14), color=BAND, lw=0, zorder=0)


shade(axes[0])
axes[0].plot(no_px.index, no_px.values, color=BLACK, lw=1.1)
axes[0].set_ylabel("Price (\u00a2)")
axes[0].set_title("(a) Polymarket \u201cNo U.S.\u2013Canada deal by Dec 31\u201d (price)", fontsize=9, loc="left", pad=3)
for i, (ax, k) in enumerate(zip(axes[1:], order), start=1):
    shade(ax)
    px = proxies[k][(proxies[k].index >= START) & (proxies[k].index <= END)]
    ax.plot(px.index, px / px.iloc[0] * 100, color=BLACK, lw=0.9)
    ax.set_ylabel("Index")
    lab = ("Dow Jones Transportation Average" if k == "TRAN" else names[k]) + \
          (" (U.S. dollars per Canadian dollar)" if k == "CAD" else "")
    ax.set_title(f"({letters[i]}) {lab}, Aug 24 = 100", fontsize=9, loc="left", pad=3)
axes[-1].xaxis.set_major_locator(mdates.MonthLocator())
axes[-1].xaxis.set_major_formatter(mdates.DateFormatter("%b %Y"))
for ax in axes:
    ax.margins(x=0.01)
fig.tight_layout(h_pad=0.6)
fig.savefig(f"{OUT}/figure4_deal_odds_and_proxies.png")
fig.savefig(f"{OUT}/figure4_deal_odds_and_proxies.pdf")
plt.close(fig)
print("saved Table 1, Figure 3 and Figure 4 to", OUT)
