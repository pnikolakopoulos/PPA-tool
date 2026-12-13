"""Financial invariants of the pricing core."""

import os
import sys
from dataclasses import replace

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pricing  # noqa: E402

BASE = pricing.ProjectInputs()


def floor(inputs: pricing.ProjectInputs, volume: float | None = None) -> float:
    return pricing.floor_for(inputs, inputs.p50_volume_mwh if volume is None else volume)


def test_p90_floor_above_p50_floor():
    assert floor(BASE, BASE.p90_volume_mwh) > floor(BASE, BASE.p50_volume_mwh)


def test_higher_volume_lowers_floor():
    low = replace(BASE, capacity_factor=0.16)
    high = replace(BASE, capacity_factor=0.20)
    assert floor(high) < floor(low)


def test_higher_capex_raises_floor():
    assert floor(replace(BASE, capex_eur=BASE.capex_eur * 1.2)) > floor(BASE)


def test_higher_offtaker_discount_lowers_ceiling():
    capture = 72.0
    assert pricing.offtaker_ceiling(capture, 0.15) < pricing.offtaker_ceiling(capture, 0.05)


def test_degradation_raises_floor():
    assert floor(replace(BASE, degradation=0.005)) > floor(replace(BASE, degradation=0.0))


def test_floor_is_npv_break_even():
    strike = floor(BASE)
    npv = pricing.developer_npv(
        strike,
        capex_eur=BASE.capex_eur,
        opex_eur_per_year=BASE.opex_eur_per_year,
        annual_volume_mwh=BASE.p50_volume_mwh,
        wacc=BASE.wacc,
        tenor_years=BASE.tenor_years,
        degradation=BASE.degradation,
        indexation=BASE.indexation,
        opex_escalation=BASE.opex_escalation,
    )
    assert npv == pytest.approx(0.0, abs=1e-3)


# ─── Negative / zero-price settlement clauses ────────────────────────────────

def _synthetic_market():
    """Three days of hourly data: a 4-hour sub-zero midday streak on day 1 and a
    single isolated €0 midday hour on day 2, both overlapping solar output."""
    idx = pd.date_range("2024-06-01", periods=72, freq="h", tz="UTC")
    hour = idx.hour.to_numpy()
    profile = pd.Series(np.clip(np.sin((hour - 5) / 14 * np.pi), 0, None), index=idx)
    prices = pd.Series(60.0, index=idx)
    prices.iloc[10:14] = -5.0   # day 1, 10:00–13:00 → streak of 4
    prices.iloc[24 + 12] = 0.0  # day 2, 12:00 → streak of 1
    return prices, profile


def _settle(clause, n=3):
    prices, profile = _synthetic_market()
    return pricing.apply_settlement_clause(prices, profile, BASE.p50_volume_mwh, clause, n)


def test_non_settlement_cuts_volume_and_raises_floor():
    full, zero = _settle("full_pap"), _settle("zero_non_settlement")
    assert full.curtailed_share == 0.0
    assert zero.settled_volume_mwh < full.settled_volume_mwh
    assert floor(BASE, zero.settled_volume_mwh) > floor(BASE, full.settled_volume_mwh)


def test_non_settlement_raises_capture_price_and_ceiling():
    full, zero = _settle("full_pap"), _settle("zero_non_settlement")
    assert zero.settled_capture_price > full.settled_capture_price
    assert pricing.offtaker_ceiling(zero.settled_capture_price, 0.1) > pricing.offtaker_ceiling(
        full.settled_capture_price, 0.1
    )


def test_consecutive_hours_curtails_between_full_pap_and_non_settlement():
    full = _settle("full_pap")
    streak = _settle("consecutive_hours", 3)
    zero = _settle("zero_non_settlement")
    assert full.curtailed_share < streak.curtailed_share < zero.curtailed_share


# ─── Data integrity ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("year, hours", [(2023, 8760), (2024, 8784), (2025, 8760)])
def test_yearly_price_csvs_are_complete_hourly_series(year, hours):
    prices = pricing.load_prices_csv(year)
    assert len(prices) == hours
    assert prices.isna().sum() == 0
    assert prices.index.is_unique and prices.index.is_monotonic_increasing
    assert (prices.index.to_series().diff().dropna() == pd.Timedelta("1h")).all()
    assert prices.index[0] == pd.Timestamp(f"{year}-01-01", tz="UTC")
