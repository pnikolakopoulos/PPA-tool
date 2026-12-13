"""Streamlit UI for the Greek solar PPA pricing tool. All maths lives in pricing.py."""

import os
from dataclasses import asdict

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

import pricing

st.set_page_config(page_title="PPA Pricing Tool", page_icon="⚡", layout="wide")
st.title("⚡ Solar PPA Pricing — Greek Market")
st.caption("Pay-as-produced PPA · Developer Floor vs. Offtaker Ceiling")


# ─── Data ────────────────────────────────────────────────────────────────────

def _entsoe_token() -> str | None:
    try:
        return st.secrets["ENTSO_E_TOKEN"]
    except Exception:
        try:
            from dotenv import load_dotenv
            load_dotenv()
        except ImportError:
            pass
        return os.environ.get("ENTSO_E_TOKEN")


def _fetch_entsoe(token: str) -> pd.Series | None:
    """Live 2024 GR day-ahead prices (UTC, hourly), or None on any failure."""
    try:
        from entsoe import EntsoePandasClient

        start, end = pd.Timestamp("2024-01-01", tz="UTC"), pd.Timestamp("2025-01-01", tz="UTC")
        prices = EntsoePandasClient(api_key=token).query_day_ahead_prices("GR", start=start, end=end)
        prices = prices.tz_convert("UTC")
        prices = prices[(prices.index >= start) & (prices.index < end)].resample("1h").mean().dropna()
        return prices.rename("price_eur_mwh") if len(prices) >= 8700 else None
    except Exception:
        return None


@st.cache_data(show_spinner="Loading 2024 Greek day-ahead prices…")
def load_market_data() -> tuple[pd.Series, pd.Series, str]:
    """Prices (live ENTSO-E if a token is set, else local CSV) plus the aligned solar profile."""
    token = _entsoe_token()
    prices = _fetch_entsoe(token) if token else None
    if prices is not None:
        source = "ENTSO-E API (live)"
    else:
        prices = pricing.load_prices_csv()
        source = "Local CSV (ENTSO-E 2024 snapshot)" + (" — live fetch failed" if token else "")
    profile = pricing.align_profile_to_prices(pricing.load_solar_profile(), prices.index)
    return prices, profile, source


@st.cache_data
def run_sensitivity(
    inputs_dict: dict, prices: pd.Series, profile: pd.Series, discount: float
) -> pd.DataFrame:
    """Cached so it runs once per distinct input set, not on every rerun."""
    return pricing.sensitivity(pricing.ProjectInputs(**inputs_dict), prices, profile, discount)


raw_prices, profile, price_source = load_market_data()
real_baseload = float(raw_prices.mean())


# ─── Sidebar inputs ──────────────────────────────────────────────────────────

sb = st.sidebar
sb.header("Project")
capacity_mw = sb.number_input("Installed capacity (MWp)", 1.0, 500.0, 50.0, step=1.0)
capacity_factor = sb.slider("Capacity factor P50 (%)", 10.0, 30.0, 18.0, step=0.5)
p90_ratio = sb.slider("P90 / P50 volume (%)", 70, 100, 85)
tenor = sb.slider("PPA tenor (years)", 5, 20, 10)
degradation = sb.slider("Panel degradation (%/year)", 0.0, 2.0, 0.5, step=0.1)

sb.header("Developer economics")
capex_m = sb.number_input("Total CAPEX (€ million)", 1.0, 500.0, 27.5, step=0.5)
opex_k = sb.number_input("Annual OPEX, year 1 (€ thousand)", 0.0, 20_000.0, 600.0, step=10.0)
wacc = sb.slider("WACC (%)", 3.0, 15.0, 7.0, step=0.25)
indexation = sb.slider("Strike indexation (%/year)", 0.0, 5.0, 2.0, step=0.25)
opex_escalation = sb.slider("OPEX escalation (%/year)", 0.0, 5.0, 2.0, step=0.25)

sb.header("Offtaker / market")
baseload = sb.number_input(
    "Baseload price level (€/MWh)", 20.0, 300.0, round(real_baseload, 2), step=1.0,
    help="Scales the 2024 hourly curve to this average, keeping its hourly shape.",
)
offtaker_discount = sb.slider("Offtaker discount to capture price (%)", 0.0, 30.0, 10.0, step=0.5)

inputs = pricing.ProjectInputs(
    capacity_mw=capacity_mw,
    capacity_factor=capacity_factor / 100,
    capex_eur=capex_m * 1e6,
    opex_eur_per_year=opex_k * 1e3,
    wacc=wacc / 100,
    tenor_years=tenor,
    degradation=degradation / 100,
    indexation=indexation / 100,
    opex_escalation=opex_escalation / 100,
    p90_ratio=p90_ratio / 100,
)
discount = offtaker_discount / 100
prices = pricing.scale_to_baseload(raw_prices, baseload)
res = pricing.evaluate(inputs, prices, profile, discount)


# ─── Results ─────────────────────────────────────────────────────────────────

st.subheader("Negotiation range (year-1 strike, €/MWh)")
c1, c2, c3, c4 = st.columns(4)
c1.metric("Developer Floor — P50", f"€{res['developer_floor_p50']:.2f}")
c2.metric("Developer Floor — P90", f"€{res['developer_floor_p90']:.2f}")
c3.metric("Offtaker Ceiling", f"€{res['offtaker_ceiling']:.2f}")
c4.metric("Range (Ceiling − P50 Floor)", f"€{res['range_p50_eur']:.2f}")

if not res["deal_p50"]:
    st.error(
        f"🚫 **No Deal zone** — the P50 Developer Floor (€{res['developer_floor_p50']:.2f}) "
        f"exceeds the Offtaker Ceiling (€{res['offtaker_ceiling']:.2f})."
    )
elif not res["deal_p90"]:
    st.warning(
        f"⚠️ Viable at P50 (€{res['developer_floor_p50']:.2f} – €{res['offtaker_ceiling']:.2f}), "
        f"but the P90 Floor (€{res['developer_floor_p90']:.2f}) exceeds the Ceiling."
    )
else:
    st.success(
        f"✅ Viable range: €{res['developer_floor_p50']:.2f} (P50 floor) – "
        f"€{res['offtaker_ceiling']:.2f} (ceiling). P90 floor €{res['developer_floor_p90']:.2f}."
    )

fig_range = go.Figure()
for name, value, color in [
    ("Floor P50", res["developer_floor_p50"], "#10b981"),
    ("Floor P90", res["developer_floor_p90"], "#f59e0b"),
    ("Ceiling", res["offtaker_ceiling"], "#3b82f6"),
    ("Capture price", res["capture_price"], "#94a3b8"),
]:
    fig_range.add_vline(x=value, line_color=color, line_width=3,
                        annotation_text=f"{name}<br>€{value:.1f}", annotation_position="top")
lo, hi = sorted([res["developer_floor_p50"], res["offtaker_ceiling"]])
fig_range.add_vrect(x0=lo, x1=hi, fillcolor="#10b981" if res["deal_p50"] else "#ef4444",
                    opacity=0.15, line_width=0)
values = [res["developer_floor_p50"], res["developer_floor_p90"],
          res["offtaker_ceiling"], res["capture_price"]]
fig_range.update_layout(
    height=180, xaxis_title="€/MWh", yaxis_visible=False, margin=dict(t=60, b=40),
    xaxis_range=[min(values) * 0.85, max(values) * 1.1],
)
st.plotly_chart(fig_range, width="stretch")

col_a, col_b = st.columns(2)
summary = pd.DataFrame({
    "Item": [
        "Baseload price", "Solar capture price", "Capture rate",
        "Offtaker discount", "Offtaker Ceiling",
        "P50 volume (year 1)", "P90 volume (year 1)",
        "Developer Floor P50", "Developer Floor P90",
    ],
    "Value": [
        f"€{res['baseload_price']:.2f}/MWh", f"€{res['capture_price']:.2f}/MWh",
        f"{res['capture_rate']:.1%}", f"{offtaker_discount:.1f}%",
        f"€{res['offtaker_ceiling']:.2f}/MWh",
        f"{res['p50_volume_mwh']:,.0f} MWh", f"{res['p90_volume_mwh']:,.0f} MWh",
        f"€{res['developer_floor_p50']:.2f}/MWh", f"€{res['developer_floor_p90']:.2f}/MWh",
    ],
})
col_a.dataframe(summary, hide_index=True, width="stretch")

monthly = pd.DataFrame({"price": prices, "gen": profile}).tz_convert("Europe/Athens")
monthly = monthly.assign(w=monthly.price * monthly.gen).groupby(monthly.index.month)
monthly_df = pd.DataFrame({
    "Baseload": monthly.price.mean(),
    "Capture": monthly.w.sum() / monthly.gen.sum(),
})
fig_m = go.Figure()
fig_m.add_bar(x=monthly_df.index, y=monthly_df["Baseload"], name="Baseload", marker_color="#94a3b8")
fig_m.add_bar(x=monthly_df.index, y=monthly_df["Capture"], name="Solar capture", marker_color="#f59e0b")
fig_m.update_layout(height=300, barmode="group", xaxis_title="Month", yaxis_title="€/MWh",
                    margin=dict(t=20), xaxis=dict(tickmode="linear"))
col_b.plotly_chart(fig_m, width="stretch")

st.caption(
    f"Prices: {price_source}, {len(prices):,} hourly points. "
    "Solar profile: PVGIS-SARAH3 hourly PV output, Athens, fixed 30° south (static CSV)."
)

st.download_button(
    "⬇️ Download results (CSV)",
    data=summary.to_csv(index=False).encode(),
    file_name="ppa_results.csv",
    mime="text/csv",
)


# ─── Sensitivity ─────────────────────────────────────────────────────────────

st.subheader("Sensitivity — negotiation range (Ceiling − P50 Floor)")
sens = run_sensitivity(asdict(inputs), prices, profile, discount)

s1, s2 = st.columns(2)
fig_line = go.Figure()
for param, grp in sens.groupby("parameter", sort=False):
    fig_line.add_scatter(x=grp.change_pct, y=grp.range_eur, mode="lines+markers", name=param)
fig_line.add_hline(y=0, line_dash="dash", line_color="#ef4444",
                   annotation_text="No Deal below", annotation_position="bottom right")
fig_line.update_layout(height=400, xaxis_title="Parameter change (%)",
                       yaxis_title="Range (€/MWh)", margin=dict(t=20))
s1.plotly_chart(fig_line, width="stretch")

base = res["range_p50_eur"]
lo_hi = sens[sens.change_pct.abs() == sens.change_pct.abs().max()]
tornado = (
    lo_hi.pivot(index="parameter", columns="change_pct", values="range_eur") - base
)
tornado.columns = ["low", "high"]
tornado = tornado.reindex(
    (tornado.high - tornado.low).abs().sort_values().index
)
max_chg = int(sens.change_pct.max())
fig_t = go.Figure()
fig_t.add_bar(y=tornado.index, x=tornado.low, orientation="h",
              name=f"−{max_chg}%", marker_color="#ef4444")
fig_t.add_bar(y=tornado.index, x=tornado.high, orientation="h",
              name=f"+{max_chg}%", marker_color="#3b82f6")
fig_t.update_layout(height=400, barmode="overlay",
                    xaxis_title="Δ range vs. base (€/MWh)", margin=dict(t=20))
s2.plotly_chart(fig_t, width="stretch")
