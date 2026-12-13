# Solar PPA Pricing Tool — Greek Market

A Streamlit app that prices a pay-as-produced solar Power Purchase Agreement (PPA) in Greece. It works out the lowest strike a developer can accept (the **Developer Floor**) and the highest strike an offtaker should pay (the **Offtaker Ceiling**). Both use real Greek day-ahead prices for 2023–2025, an hourly PVGIS solar profile, and a choice of negative/zero-price settlement clause. The gap between the two is the negotiation range. If the floor is above the ceiling, the app flags a **No Deal** zone.

## Pricing methodology

### Developer Floor: NPV break-even strike

The floor is the year-1 strike `S` (€/MWh) at which the developer's project NPV is zero:

```
0 = −CAPEX + Σ_{t=1..N} [ S·(1+i)^(t−1) · V·(1−d)^(t−1)  −  OPEX·(1+e)^(t−1) ] / (1+WACC)^t
```

| Symbol | Meaning |
|---|---|
| CAPEX | total upfront investment (€), at t = 0 |
| OPEX | year-1 fixed operating cost (€/yr), escalating at `e` |
| V | year-1 production (MWh) = MWp × capacity factor × 8760 |
| d | annual panel degradation |
| i | annual strike indexation |
| N | PPA tenor (years) |

NPV is linear in `S`, so the floor is solved exactly:

```
S = (CAPEX + PV(OPEX)) / Σ_t [ V·(1−d)^(t−1)·(1+i)^(t−1) / (1+WACC)^t ]
```

Fixed costs are spread over the **settled** MWh. Lower volume therefore means a higher floor. `V` is the gross P50 volume less any volume curtailed by the settlement clause (see below). **P90** uses the same formula with `V_P90 = V_P50,settled × (P90/P50 ratio)` (default 85%).

### Offtaker Ceiling: discounted capture price

```
Capture price = Σ_{h settled} price_h · gen_h / Σ_{h settled} gen_h
Ceiling       = Capture price × (1 − offtaker discount)
```

The capture price is the production-weighted average of the selected year's hourly day-ahead prices, taken over the settled hours only. It already reflects solar cannibalization (low midday prices), so no separate cannibalization adjustment is applied. The "baseload price level" input scales the whole hourly curve to a chosen average and keeps its shape.

### Negative / zero-price settlement clauses

The clause decides which hours with `DAM ≤ €0/MWh` are settled:

| Clause | Non-settled (curtailed) hours |
|---|---|
| Full Pay-as-Produced | none: every solar hour settles at the strike |
| Non-settlement when DAM ≤ €0/MWh | every hour with `DAM ≤ 0` |
| Consecutive hours ≤ €0/MWh | hours inside a run of at least `N` consecutive `DAM ≤ 0` hours (`N` = 1–12, default 3) |

```
Curtailed share = Σ_{h curtailed} gen_h / Σ_h gen_h
Settled volume  = V_P50,gross × (1 − curtailed share)
```

Curtailment affects both bounds. Fewer settled MWh **raise the Floor**. Excluding the hours at or below zero **raises the settled capture price and the Ceiling**. The app reports hours with `DAM ≤ 0`, hours with `DAM < 0`, the curtailed solar share and the curtailed MWh per year.

### Negotiation range

- **Viable:** `Floor_P50 ≤ strike ≤ Ceiling`. A warning is shown if the P90 floor is above the ceiling.
- **No Deal:** `Floor_P50 > Ceiling`.

The sensitivity analysis moves CAPEX, OPEX, WACC, capacity factor and market price level by ±30%, one at a time. It runs deterministically on the same dataset, and the results are cached.

## Data

| File | Content | Source |
|---|---|---|
| `data/gr_dam_prices_2023.csv` | 8,760 hourly Greek day-ahead prices for 2023 (UTC) | ENTSO-E Transparency Platform |
| `data/gr_dam_prices_2024.csv` | 8,784 hourly prices for 2024 (leap year) | ENTSO-E |
| `data/gr_dam_prices_2025.csv` | 8,760 hourly prices for 2025. The 15-minute MTU from Oct 2025 onward is resampled to hourly means | ENTSO-E |
| `data/gr_solar_profile.csv` | 8,760 hourly PV output per MWp for 2023 (UTC). Athens (37.98°N, 23.73°E), fixed 30° south tilt, 14% losses | PVGIS v5.3, PVGIS-SARAH3 |

Choose the market year (2023, 2024 or 2025, default 2025) in the sidebar. The single solar profile is aligned to each year on UTC (month, day, hour), so daylight-saving changes never shift the solar curve. In the 2024 leap year, Feb 29 reuses Feb 28's profile. For 2025 Q4, hourly means of 15-minute prices can hide individual sub-zero quarter-hours, so the clause is applied on an hourly basis.

The app loads the local CSV by default, so no API key is needed. Tick **Fetch live from ENTSO-E** to query the selected year live, using the same 15-minute-to-hourly resample. This needs `ENTSO_E_TOKEN` in `.env` or Streamlit secrets, and falls back to the CSV on any failure.

## Run locally

```bash
python -m venv venv
source venv/bin/activate
pip install -r requirements.txt

streamlit run app.py   # launch the app
pytest                 # run unit tests
```

## Project structure

```
pricing.py            # pricing core (no Streamlit dependency)
app.py                # Streamlit UI
data/                 # static price and solar profile CSVs
tests/test_pricing.py # financial invariant tests
```

## Limitations & scope

This is a transparent two-bound pricing model. These items are **intentionally out of scope**:

- **Post-PPA merchant tail.** CAPEX must be fully recovered within the PPA tenor, so the floor is conservative for tenors shorter than the asset's life.
- **Balancing / imbalance costs, profile/shape risk premia and Guarantees of Origin.**
- **Historical years as a proxy.** The ceiling uses the selected historical year as the expected market level, and the same curtailment share applies to every year of the tenor. The floor is a year-1 strike that escalates at the indexation rate, which implicitly assumes market prices escalate in a similar way.
- **No taxes, debt structuring or depreciation.** WACC is the single hurdle rate.
