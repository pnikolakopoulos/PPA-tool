# Solar PPA Pricing Tool — Greek Market

A Streamlit app that prices a pay-as-produced solar Power Purchase Agreement (PPA) in Greece. It works out the lowest strike a developer can accept (the **Developer Floor**) and the highest strike an offtaker should pay (the **Offtaker Ceiling**). Both use real 2024 Greek day-ahead prices and an hourly PVGIS solar profile. The gap between the two is the negotiation range. If the floor is above the ceiling, the app flags a **No Deal** zone.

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

Fixed costs are spread over the MWh produced. Lower volume therefore means a higher floor. **P90** uses the same formula with `V_P90 = V_P50 × (P90/P50 ratio)` (default 85%).

### Offtaker Ceiling: discounted capture price

```
Capture price = Σ_h price_h · gen_h / Σ_h gen_h
Ceiling       = Capture price × (1 − offtaker discount)
```

The capture price is the production-weighted average of 2024 hourly day-ahead prices. It already reflects solar cannibalization (low midday prices), so no separate cannibalization adjustment is applied. The "baseload price level" input scales the whole hourly curve to a chosen average and keeps its shape.

### Negotiation range

- **Viable:** `Floor_P50 ≤ strike ≤ Ceiling`. A warning is shown if the P90 floor is above the ceiling.
- **No Deal:** `Floor_P50 > Ceiling`.

The sensitivity analysis moves CAPEX, OPEX, WACC, capacity factor and market price level by ±30%, one at a time. It runs deterministically on the same dataset, and the results are cached.

## Data

| File | Content | Source |
|---|---|---|
| `data/gr_dam_prices_2024.csv` | 8,784 hourly Greek day-ahead prices for 2024 (UTC) | ENTSO-E Transparency Platform |
| `data/gr_solar_profile.csv` | 8,760 hourly PV output per MWp for 2023 (UTC). Athens (37.98°N, 23.73°E), fixed 30° south tilt, 14% losses | PVGIS v5.3, PVGIS-SARAH3 |

Both series are aligned on UTC (month, day, hour), so daylight-saving changes never shift the solar curve. In the 2024 leap year, Feb 29 reuses Feb 28's profile.

If `ENTSO_E_TOKEN` is set (in `.env` or Streamlit secrets), the app fetches prices live. Otherwise, or if the fetch fails, it falls back to the local CSV. No API key is needed to run it.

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

- **Negative-price and curtailment clauses.** All output settles at the strike, including in hours with negative prices.
- **Post-PPA merchant tail.** CAPEX must be fully recovered within the PPA tenor, so the floor is conservative for tenors shorter than the asset's life.
- **Balancing / imbalance costs, profile/shape risk premia and Guarantees of Origin.**
- **Single historical year.** The ceiling uses 2024 prices as the expected market level. The floor is a year-1 strike that escalates at the indexation rate, which implicitly assumes market prices escalate in a similar way.
- **No taxes, debt structuring or depreciation.** WACC is the single hurdle rate.
