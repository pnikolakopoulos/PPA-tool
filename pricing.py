"""
Pricing core for a solar pay-as-produced PPA.

The model produces two independent bounds:

* Developer Floor  - the year-1 strike price at which the developer's project
  NPV is exactly zero, given CAPEX, OPEX, WACC, degradation, indexation and
  tenor (P50 and P90 volumes).
* Offtaker Ceiling - the solar capture price (production-weighted average of
  hourly market prices) minus the offtaker's required discount.

A deal is viable when Floor <= Ceiling; the gap between them is the
negotiation range.

This module has no Streamlit dependency so it can be tested in isolation.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np
import pandas as pd

HOURS_PER_YEAR = 8760
DATA_DIR = Path(__file__).parent / "data"
PRICES_CSV = DATA_DIR / "gr_dam_prices_2024.csv"
SOLAR_CSV = DATA_DIR / "gr_solar_profile.csv"


# ─── Inputs ──────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class ProjectInputs:
    """Developer-side project assumptions. Rates are decimals (0.07 = 7%)."""

    capacity_mw: float = 50.0
    capacity_factor: float = 0.18          # P50 net capacity factor
    capex_eur: float = 27_500_000.0        # total upfront investment (year 0)
    opex_eur_per_year: float = 600_000.0   # year-1 fixed OPEX
    wacc: float = 0.07
    tenor_years: int = 10
    degradation: float = 0.005             # annual output loss
    indexation: float = 0.02               # annual strike escalation
    opex_escalation: float = 0.02          # annual OPEX inflation
    p90_ratio: float = 0.85                # P90 volume / P50 volume

    @property
    def p50_volume_mwh(self) -> float:
        return self.capacity_mw * self.capacity_factor * HOURS_PER_YEAR

    @property
    def p90_volume_mwh(self) -> float:
        return self.p50_volume_mwh * self.p90_ratio


# ─── Developer Floor ─────────────────────────────────────────────────────────

def developer_npv(
    strike: float,
    capex_eur: float,
    opex_eur_per_year: float,
    annual_volume_mwh: float,
    wacc: float,
    tenor_years: int,
    degradation: float = 0.0,
    indexation: float = 0.0,
    opex_escalation: float = 0.0,
) -> float:
    """NPV to the developer of selling all output at a year-1 `strike` (€/MWh).

    Year t = 1..N cash flow:
        strike·(1+i)^(t-1) · V·(1-d)^(t-1)  -  OPEX·(1+e)^(t-1)
    discounted at (1+WACC)^t, minus CAPEX at t = 0.
    """
    t = np.arange(1, tenor_years + 1)
    discount = (1.0 + wacc) ** t
    volume = annual_volume_mwh * (1.0 - degradation) ** (t - 1)
    revenue = strike * (1.0 + indexation) ** (t - 1) * volume
    opex = opex_eur_per_year * (1.0 + opex_escalation) ** (t - 1)
    return float(-capex_eur + np.sum((revenue - opex) / discount))


def developer_floor(
    capex_eur: float,
    opex_eur_per_year: float,
    annual_volume_mwh: float,
    wacc: float,
    tenor_years: int,
    degradation: float = 0.0,
    indexation: float = 0.0,
    opex_escalation: float = 0.0,
) -> float:
    """Break-even year-1 strike (€/MWh) where developer NPV = 0.

    NPV is linear in the strike, so the root is solved in closed form:
        S = (CAPEX + PV(OPEX)) / PV(indexed, degraded MWh)
    """
    if annual_volume_mwh <= 0:
        raise ValueError("annual_volume_mwh must be positive")
    if tenor_years < 1:
        raise ValueError("tenor_years must be >= 1")

    t = np.arange(1, tenor_years + 1)
    discount = (1.0 + wacc) ** t
    pv_opex = np.sum(opex_eur_per_year * (1.0 + opex_escalation) ** (t - 1) / discount)
    pv_mwh = np.sum(
        annual_volume_mwh
        * (1.0 - degradation) ** (t - 1)
        * (1.0 + indexation) ** (t - 1)
        / discount
    )
    return float((capex_eur + pv_opex) / pv_mwh)


def floor_for(inputs: ProjectInputs, volume_mwh: float) -> float:
    return developer_floor(
        capex_eur=inputs.capex_eur,
        opex_eur_per_year=inputs.opex_eur_per_year,
        annual_volume_mwh=volume_mwh,
        wacc=inputs.wacc,
        tenor_years=inputs.tenor_years,
        degradation=inputs.degradation,
        indexation=inputs.indexation,
        opex_escalation=inputs.opex_escalation,
    )


# ─── Offtaker Ceiling ────────────────────────────────────────────────────────

def capture_price(prices: pd.Series, generation: pd.Series) -> float:
    """Production-weighted average price (€/MWh). Both series must share an index."""
    if not prices.index.equals(generation.index):
        raise ValueError("prices and generation must be aligned on the same timestamps")
    weights = generation.clip(lower=0.0)
    total = weights.sum()
    if total <= 0:
        raise ValueError("generation profile has no production")
    return float((prices * weights).sum() / total)


def offtaker_ceiling(capture_price_eur: float, offtaker_discount: float) -> float:
    """Maximum strike the offtaker accepts: capture price less its required discount."""
    return capture_price_eur * (1.0 - offtaker_discount)


# ─── Data loading & alignment ────────────────────────────────────────────────

def _load_utc_series(path: Path, column: str) -> pd.Series:
    df = pd.read_csv(path, index_col="timestamp_utc")
    df.index = pd.to_datetime(df.index, utc=True)
    return df[column].sort_index()


def load_prices_csv(path: Path = PRICES_CSV) -> pd.Series:
    """Hourly day-ahead prices (€/MWh), UTC-indexed."""
    return _load_utc_series(path, "price_eur_mwh")


def load_solar_profile(path: Path = SOLAR_CSV) -> pd.Series:
    """Hourly PV output per MWp (MW/MWp), UTC-indexed, one representative year."""
    return _load_utc_series(path, "output_mw_per_mwp")


def align_profile_to_prices(profile: pd.Series, price_index: pd.DatetimeIndex) -> pd.Series:
    """Map a representative-year solar profile onto the price timestamps.

    Matching is on UTC (month, day, hour), so DST never shifts the solar curve.
    If the price year is a leap year and the profile is not, Feb 29 reuses Feb 28.
    """
    if price_index.tz is None:
        raise ValueError("price_index must be timezone-aware")
    idx = price_index.tz_convert("UTC")
    lookup = pd.Series(
        profile.values,
        index=pd.MultiIndex.from_arrays(
            [profile.index.month, profile.index.day, profile.index.hour]
        ),
    )
    lookup = lookup[~lookup.index.duplicated()]

    profile_has_feb29 = bool(((profile.index.month == 2) & (profile.index.day == 29)).any())
    if profile_has_feb29:
        day = idx.day
    else:
        day = np.where((idx.month == 2) & (idx.day == 29), 28, idx.day)
    keys = pd.MultiIndex.from_arrays([idx.month, day, idx.hour])
    aligned = lookup.reindex(keys)
    if aligned.isna().any():
        raise ValueError(f"{int(aligned.isna().sum())} price hours have no solar profile value")
    return pd.Series(aligned.values, index=price_index, name=profile.name)


def scale_to_baseload(prices: pd.Series, target_baseload: float) -> pd.Series:
    """Scale the hourly curve so its mean equals `target_baseload`, preserving its shape."""
    mean = prices.mean()
    if mean == 0:
        return prices.copy()
    return prices * (target_baseload / mean)


# ─── Combined evaluation ─────────────────────────────────────────────────────

def evaluate(
    inputs: ProjectInputs,
    prices: pd.Series,
    profile: pd.Series,
    offtaker_discount: float,
) -> dict:
    """Compute both bounds and the negotiation range. `profile` is aligned to `prices`."""
    floor_p50 = floor_for(inputs, inputs.p50_volume_mwh)
    floor_p90 = floor_for(inputs, inputs.p90_volume_mwh)
    capture = capture_price(prices, profile)
    baseload = float(prices.mean())
    ceiling = offtaker_ceiling(capture, offtaker_discount)
    return {
        "baseload_price": baseload,
        "capture_price": capture,
        "capture_rate": capture / baseload if baseload else float("nan"),
        "offtaker_ceiling": ceiling,
        "developer_floor_p50": floor_p50,
        "developer_floor_p90": floor_p90,
        "p50_volume_mwh": inputs.p50_volume_mwh,
        "p90_volume_mwh": inputs.p90_volume_mwh,
        "range_p50_eur": ceiling - floor_p50,
        "range_p90_eur": ceiling - floor_p90,
        "deal_p50": floor_p50 <= ceiling,
        "deal_p90": floor_p90 <= ceiling,
    }


# ─── Sensitivity ─────────────────────────────────────────────────────────────

SENSITIVITY_PARAMS = {
    "capex_eur": "CAPEX",
    "opex_eur_per_year": "OPEX",
    "wacc": "WACC",
    "capacity_factor": "Capacity factor (P50)",
    "price_level": "Market price level",
}


def sensitivity(
    inputs: ProjectInputs,
    prices: pd.Series,
    profile: pd.Series,
    offtaker_discount: float,
    changes: tuple[float, ...] = (-0.3, -0.2, -0.1, 0.0, 0.1, 0.2, 0.3),
) -> pd.DataFrame:
    """Deterministic one-at-a-time sensitivity on the actual dataset.

    Each parameter is moved by a relative change; returns floor, ceiling and
    range (ceiling - P50 floor) for each case.
    """
    base_capture = capture_price(prices, profile)
    rows = []
    for param, label in SENSITIVITY_PARAMS.items():
        for change in changes:
            factor = 1.0 + change
            if param == "price_level":
                # Capture price is linear in a uniform price scaling.
                capture = base_capture * factor
                case = inputs
            else:
                capture = base_capture
                case = replace(inputs, **{param: getattr(inputs, param) * factor})
            floor = floor_for(case, case.p50_volume_mwh)
            ceiling = offtaker_ceiling(capture, offtaker_discount)
            rows.append({
                "parameter": label,
                "change_pct": round(change * 100),
                "developer_floor_p50": floor,
                "offtaker_ceiling": ceiling,
                "range_eur": ceiling - floor,
            })
    return pd.DataFrame(rows)
