"""
Pricing core for a solar pay-as-produced PPA.

The model produces two independent bounds:

* Developer Floor  - the year-1 strike price at which the developer's project
  NPV is exactly zero, given CAPEX, OPEX, WACC, degradation, indexation and
  tenor (P50 and P90 volumes).
* Offtaker Ceiling - the solar capture price (production-weighted average of
  hourly market prices) minus the offtaker's required discount.

A negative/zero-price settlement clause decides which solar hours are settled.
Non-settled (curtailed) hours reduce the volume the Floor is spread over and
are excluded from the capture price behind the Ceiling.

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
AVAILABLE_YEARS = (2023, 2024, 2025)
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


def prices_csv_path(year: int) -> Path:
    return DATA_DIR / f"gr_dam_prices_{year}.csv"


def load_prices_csv(year: int = 2025) -> pd.Series:
    """Hourly Greek day-ahead prices (€/MWh) for `year`, UTC-indexed."""
    return _load_utc_series(prices_csv_path(year), "price_eur_mwh")


def to_hourly_year(prices: pd.Series, year: int) -> pd.Series:
    """Clip to one calendar year (UTC) and resample to hourly means.

    Handles the move from 60-min to 15-min MTU (Oct 2025) transparently.
    """
    prices = prices.tz_convert("UTC")
    start = pd.Timestamp(f"{year}-01-01", tz="UTC")
    end = pd.Timestamp(f"{year + 1}-01-01", tz="UTC")
    prices = prices[(prices.index >= start) & (prices.index < end)]
    return prices.resample("h").mean().rename("price_eur_mwh")


def fetch_entsoe_prices(year: int, token: str) -> pd.Series:
    """Download a full year of GR day-ahead prices from ENTSO-E as an hourly UTC series."""
    from entsoe import EntsoePandasClient

    start = pd.Timestamp(f"{year}-01-01", tz="UTC")
    end = pd.Timestamp(f"{year + 1}-01-01", tz="UTC")
    raw = EntsoePandasClient(api_key=token).query_day_ahead_prices("GR", start=start, end=end)
    return to_hourly_year(raw, year)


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


# ─── Negative / zero-price settlement clauses ───────────────────────────────

CLAUSES = {
    "full_pap": "Full Pay-as-Produced",
    "zero_non_settlement": "Non-settlement when DAM ≤ €0/MWh",
    "consecutive_hours": "Consecutive hours ≤ €0/MWh",
}


@dataclass(frozen=True)
class Settlement:
    """Outcome of applying a settlement clause to one year of aligned hourly data."""

    zero_or_negative_hours: int     # hours with DAM <= 0
    negative_hours: int             # hours with DAM < 0
    curtailed_share: float          # share of annual solar generation not settled
    curtailed_mwh: float            # per year, on the P50 volume
    settled_volume_mwh: float       # effective P50 annual volume
    settled_capture_price: float    # generation-weighted price over settled hours


def non_settled_hours(prices: pd.Series, clause: str, min_consecutive: int = 3) -> pd.Series:
    """Boolean mask of hours that are not settled under `clause`."""
    non_positive = prices <= 0
    if clause == "full_pap":
        return pd.Series(False, index=prices.index)
    if clause == "zero_non_settlement":
        return non_positive
    if clause == "consecutive_hours":
        if min_consecutive < 1:
            raise ValueError("min_consecutive must be >= 1")
        run_id = (non_positive != non_positive.shift()).cumsum()
        run_length = non_positive.groupby(run_id).transform("sum")
        return non_positive & (run_length >= min_consecutive)
    raise ValueError(f"unknown clause {clause!r}; expected one of {list(CLAUSES)}")


def apply_settlement_clause(
    prices: pd.Series,
    profile: pd.Series,
    annual_volume_mwh: float,
    clause: str = "full_pap",
    min_consecutive: int = 3,
) -> Settlement:
    """Apply a negative/zero-price clause to aligned hourly prices and solar profile."""
    if not prices.index.equals(profile.index):
        raise ValueError("prices and profile must be aligned on the same timestamps")
    curtailed = non_settled_hours(prices.sort_index(), clause, min_consecutive).reindex(prices.index)
    generation = profile.clip(lower=0.0)
    total = generation.sum()
    if total <= 0:
        raise ValueError("generation profile has no production")
    share = float(generation[curtailed].sum() / total)
    settled = generation.where(~curtailed, 0.0)
    settled_capture = (
        float((prices * settled).sum() / settled.sum()) if settled.sum() > 0 else float("nan")
    )
    return Settlement(
        zero_or_negative_hours=int((prices <= 0).sum()),
        negative_hours=int((prices < 0).sum()),
        curtailed_share=share,
        curtailed_mwh=annual_volume_mwh * share,
        settled_volume_mwh=annual_volume_mwh * (1.0 - share),
        settled_capture_price=settled_capture,
    )


# ─── Combined evaluation ─────────────────────────────────────────────────────

def _floor_or_inf(inputs: ProjectInputs, volume_mwh: float) -> float:
    return floor_for(inputs, volume_mwh) if volume_mwh > 0 else float("inf")


def evaluate(
    inputs: ProjectInputs,
    prices: pd.Series,
    profile: pd.Series,
    offtaker_discount: float,
    clause: str = "full_pap",
    min_consecutive: int = 3,
) -> dict:
    """Compute both bounds and the negotiation range. `profile` is aligned to `prices`."""
    st = apply_settlement_clause(prices, profile, inputs.p50_volume_mwh, clause, min_consecutive)
    p50_volume = st.settled_volume_mwh
    p90_volume = p50_volume * inputs.p90_ratio
    floor_p50 = _floor_or_inf(inputs, p50_volume)
    floor_p90 = _floor_or_inf(inputs, p90_volume)
    baseload = float(prices.mean())
    ceiling = offtaker_ceiling(st.settled_capture_price, offtaker_discount)
    return {
        "baseload_price": baseload,
        "capture_price_full": capture_price(prices, profile),
        "capture_price": st.settled_capture_price,
        "capture_rate": st.settled_capture_price / baseload if baseload else float("nan"),
        "offtaker_ceiling": ceiling,
        "developer_floor_p50": floor_p50,
        "developer_floor_p90": floor_p90,
        "gross_volume_mwh": inputs.p50_volume_mwh,
        "p50_volume_mwh": p50_volume,
        "p90_volume_mwh": p90_volume,
        "zero_or_negative_hours": st.zero_or_negative_hours,
        "negative_hours": st.negative_hours,
        "curtailed_share": st.curtailed_share,
        "curtailed_mwh": st.curtailed_mwh,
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
    clause: str = "full_pap",
    min_consecutive: int = 3,
    changes: tuple[float, ...] = (-0.3, -0.2, -0.1, 0.0, 0.1, 0.2, 0.3),
) -> pd.DataFrame:
    """Deterministic one-at-a-time sensitivity on the actual dataset.

    Each parameter is moved by a relative change; returns floor, ceiling and
    range (ceiling - P50 floor) for each case. A uniform positive price scaling
    leaves the sign of every hour unchanged, so the curtailed hours are fixed
    and the settled capture price scales linearly.
    """
    base = apply_settlement_clause(prices, profile, inputs.p50_volume_mwh, clause, min_consecutive)
    rows = []
    for param, label in SENSITIVITY_PARAMS.items():
        for change in changes:
            factor = 1.0 + change
            if param == "price_level":
                capture = base.settled_capture_price * factor
                case = inputs
            else:
                capture = base.settled_capture_price
                case = replace(inputs, **{param: getattr(inputs, param) * factor})
            floor = _floor_or_inf(case, case.p50_volume_mwh * (1.0 - base.curtailed_share))
            ceiling = offtaker_ceiling(capture, offtaker_discount)
            rows.append({
                "parameter": label,
                "change_pct": round(change * 100),
                "developer_floor_p50": floor,
                "offtaker_ceiling": ceiling,
                "range_eur": ceiling - floor,
            })
    return pd.DataFrame(rows)
