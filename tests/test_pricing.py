"""Financial invariants of the pricing core."""

import os
import sys
from dataclasses import replace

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
