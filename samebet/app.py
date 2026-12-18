"""
Same Bet, Two Prices: the dashboard.  Run on a laptop with:

    pip install streamlit pandas
    streamlit run samebet/app.py

It only reads the tables in samebet/output/ (written by `python -m samebet.run`).
"""
import json, os

import pandas as pd
import streamlit as st

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "output")
st.set_page_config(page_title="Same Bet, Two Prices", layout="wide")


def load(name):
    p = os.path.join(OUT, name)
    return pd.read_csv(p) if os.path.exists(p) else pd.DataFrame()


if not os.path.exists(os.path.join(OUT, "summary.json")):
    st.error("No results yet. Run `python -m samebet.run` first.")
    st.stop()

s = json.load(open(os.path.join(OUT, "summary.json")))
h = s["headline"]
k = load("kalshi_vs_options.csv")
poly = load("polymarket.csv")
bund = load("bundles.csv")
xv = load("cross_venue.csv")

st.title("Same Bet, Two Prices")
st.caption(f"S&P 500 daily close · {', '.join(s['scope']['days'])} · {s['scope']['block_minutes']}-minute blocks · "
           f"options: {s['options']['provider']}")

tabs = st.tabs(["Check my bet", "Free money?", "Who overpays", "Polymarket", "Lead-lag", "Data notes"])

with tabs[0]:
    if k.empty:
        st.info("No Kalshi data.")
    else:
        c1, c2, c3 = st.columns(3)
        day = c1.selectbox("Day", sorted(k["day"].unique()))
        kd = k[k["day"] == day]
        strike = c2.selectbox("Contract: S&P closes at or above", sorted(kd["strike"].unique()))
        time_et = c3.selectbox("Time (New York)", sorted(kd["time_et"].unique()))
        r = kd[(kd["strike"] == strike) & (kd["time_et"] == time_et)].iloc[0]
        if pd.isna(r.get("ask")):
            st.write("No one was selling YES at that moment.")
        elif "fair" in r and not pd.isna(r["fair"]):
            pay = r["ask"] + r["fee_1"]
            diff = (pay - r["fair"]) * 100
            verdict = "overpaying" if diff > 1 else ("getting a fair price" if diff >= -1 else "getting a bargain")
            st.metric("Verdict", verdict.capitalize(), f"{diff:+.1f}¢ vs options")
            st.write(f"You'd pay **{r['ask']*100:.0f}¢ + {r['fee_1']*100:.0f}¢ fee** for a contract that pays $1 if the "
                     f"S&P 500 closes at or above **{strike:,.2f}** on {day}. Same-day S&P options price that "
                     f"payoff at **{r['fair']*100:.1f}¢**. It settled **{str(r['result']).upper()}**.")
        else:
            st.write(f"Kalshi: bid {r['bid']}, ask {r['ask']}. No options price for this moment.")
        st.line_chart(kd[kd["strike"] == strike].set_index("time_et")[[c for c in ("mid", "fair") if c in kd]])

with tabs[1]:
    f = h.get("funnel_kalshi_vs_options")
    if f:
        st.subheader("Kalshi vs options: how many gaps survive each filter")
        steps = ["checked", "mid_gap_over_1c", "executable_before_fees", "after_fees", "after_fees_and_option_size"]
        st.bar_chart(pd.Series({x: f[x] for x in steps}))
        st.caption(f"Best net result: {f['best_net_cents']}¢ per $1. Kalshi order sizes: {f['kalshi_size']}.")
    if h.get("bundles"):
        st.subheader("Kalshi range brackets: buy every bracket")
        st.json(h["bundles"])
    if h.get("cross_venue_indicative"):
        st.subheader("Kalshi vs Polymarket (price gaps, not tradable: no Polymarket bid/ask in history)")
        st.json(h["cross_venue_indicative"])

with tabs[2]:
    if "overpay_yes" in k:
        st.subheader("Average cents a YES buyer pays above the options fair value (ask + fee − fair)")
        st.bar_chart(pd.Series(h.get("kalshi_overpay_yes_cents_by_odds", {})))
        st.dataframe(k.groupby("time_et")["overpay_yes"].mean().mul(100).round(2).rename("cents").to_frame().T)
    else:
        st.info("Needs options data.")

with tabs[3]:
    if poly.empty:
        st.info("No matching Polymarket S&P close market in this window.")
    else:
        day = st.selectbox("Day ", sorted(poly["day"].unique()))
        pdd = poly[poly["day"] == day].set_index("time_et")
        st.line_chart(pdd[[c for c in ("poly_up", "kalshi_implied", "options_fair") if c in pdd]])
        st.caption("Polymarket 'Up' = close above the previous close. Kalshi and options are read at that same level.")

with tabs[4]:
    ll = s.get("leadlag")
    if ll:
        d = pd.DataFrame(ll).set_index("lag_minutes")["corr"]
        st.bar_chart(d)
        st.caption("Positive lag: options move first and Kalshi follows that many minutes later.")
    else:
        st.info("Needs options data.")

with tabs[5]:
    st.json({key: s[key] for key in ("options", "fees", "official_close", "strikes", "notes")})
