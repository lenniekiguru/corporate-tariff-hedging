import sys, pandas as pd, matplotlib
matplotlib.use("Agg"); import matplotlib.pyplot as plt
from scipy import stats as st
OUT = sys.argv[1]
r = pd.read_csv(f"{OUT}/benchmark_table.csv").set_index("proxy")
plt.rcParams.update({"font.family": "serif", "font.serif": ["Liberation Serif"], "mathtext.fontset": "stix"})
rows = [("CAD", "Canadian dollar", "FRED (DEXCAUS)"), ("EWC", "Canadian equities (EWC)", "Nasdaq"),
        ("XRT", "U.S. retail equities (XRT)", "Nasdaq"), ("TRAN", "Dow Jones Transportation Average", "FRED (DJTA)"),
        ("SPX", "S&P 500 (control)", "FRED (SP500)")]
hdr = ["Instrument", "Days", "Correlation", "$R^2$", "Large-move days,\nexpected direction", "$p$-value"]
xs = [0.00, 0.46, 0.60, 0.70, 0.89, 0.99]; al = ["left", "right", "right", "right", "right", "right"]
fig = plt.figure(figsize=(6.5, 2.05)); ax = fig.add_axes([0.01, 0, 0.98, 1]); ax.axis("off")
y = 0.93; ax.plot([0, 1], [y, y], color="k", lw=1.0)
for x, h, a in zip(xs, hdr, al): ax.text(x, y - 0.035, h, ha=a, va="top", fontsize=9)
y2 = 0.72; ax.plot([0, 1], [y2, y2], color="k", lw=0.5)
yy = y2 - 0.035
for k, name, src in rows:
    t, n = r.loc[k, "t_stat"], int(r.loc[k, "days"])
    p = 2 * st.t.sf(abs(t), n - 2)
    c = r.loc[k, "corr"]
    vals = [name, f"{n}", ("\u2212" if c < 0 else "") + f"{abs(c):.2f}", f"{r.loc[k,'r2']:.3f}",
            f"{int(r.loc[k,'big_days_expected_dir'])} of {int(r.loc[k,'big_days'])}", f"{p:.2f}"]
    for x, v, a in zip(xs, vals, al): ax.text(x, yy, v, ha=a, va="top", fontsize=9)
    yy -= 0.105
ax.plot([0, 1], [yy + 0.02, yy + 0.02], color="k", lw=1.0)
fig.savefig(f"{OUT}/table1_proxy_benchmark.png", dpi=300)
print("ok")
