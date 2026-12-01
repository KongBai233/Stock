# -*- coding: utf-8 -*-
"""Deterministic portfolio return calculations without numerical dependencies."""

from __future__ import annotations

import math
from datetime import date
from typing import Any, Iterable, Sequence, Tuple


EPSILON = 1e-12
XIRR_MIN_RATE = -0.999999
XIRR_MAX_RATE = 10.0


def calculate_twr(
    observations: Sequence[Tuple[date, float, float]],
) -> dict[str, Any]:
    """Chain-link sub-period returns after removing end-of-period external flows."""
    if len(observations) < 2:
        return {
            "return_rate": None,
            "unavailable_reason": "at_least_two_valuations_required",
            "period_returns": [],
        }

    normalized = [
        (on_date, float(equity), float(external_flow))
        for on_date, equity, external_flow in observations
    ]
    for index, (on_date, equity, external_flow) in enumerate(normalized):
        if not isinstance(on_date, date):
            raise ValueError("observation date must be a date")
        if not math.isfinite(equity) or not math.isfinite(external_flow):
            raise ValueError("observation values must be finite")
        if index and on_date <= normalized[index - 1][0]:
            raise ValueError("observation dates must be strictly increasing")

    cumulative_factor = 1.0
    periods: list[dict[str, Any]] = []
    for previous, current in zip(normalized, normalized[1:]):
        previous_date, beginning_equity, _ = previous
        current_date, ending_equity, external_flow = current
        if abs(beginning_equity) <= EPSILON:
            return {
                "return_rate": None,
                "unavailable_reason": "zero_beginning_equity",
                "period_returns": periods,
            }
        period_return = (ending_equity - external_flow) / beginning_equity - 1.0
        periods.append(
            {
                "from_date": previous_date.isoformat(),
                "to_date": current_date.isoformat(),
                "beginning_equity": beginning_equity,
                "ending_equity": ending_equity,
                "external_flow": external_flow,
                "return_rate": period_return,
            }
        )
        cumulative_factor *= 1.0 + period_return

    return {
        "return_rate": cumulative_factor - 1.0,
        "unavailable_reason": None,
        "period_returns": periods,
    }


def _xnpv(rate: float, cash_flows: Iterable[Tuple[date, float]], base_date: date) -> float:
    denominator_base = 1.0 + rate
    if denominator_base <= 0:
        raise ValueError("rate must be greater than -1")
    return sum(
        amount / (denominator_base ** ((on_date - base_date).days / 365.0))
        for on_date, amount in cash_flows
    )


def calculate_xirr(
    cash_flows: Sequence[Tuple[date, float]],
    *,
    tolerance: float = 1e-10,
    max_iterations: int = 200,
) -> dict[str, Any]:
    """Calculate XIRR with a fixed, bounded bisection bracket."""
    if tolerance <= 0 or not math.isfinite(tolerance):
        raise ValueError("tolerance must be a positive finite value")
    if max_iterations <= 0:
        raise ValueError("max_iterations must be > 0")

    combined: dict[date, float] = {}
    for on_date, amount in cash_flows:
        if not isinstance(on_date, date):
            raise ValueError("cash flow date must be a date")
        amount_value = float(amount)
        if not math.isfinite(amount_value):
            raise ValueError("cash flow amount must be finite")
        combined[on_date] = combined.get(on_date, 0.0) + amount_value
    normalized = sorted(
        ((on_date, amount) for on_date, amount in combined.items() if abs(amount) > EPSILON),
        key=lambda item: item[0],
    )

    if not normalized or not any(amount < 0 for _, amount in normalized) or not any(
        amount > 0 for _, amount in normalized
    ):
        return {
            "annual_rate": None,
            "unavailable_reason": "cash_flows_require_both_signs",
            "iterations": 0,
        }

    base_date = normalized[0][0]
    low = XIRR_MIN_RATE
    high = XIRR_MAX_RATE
    low_value = _xnpv(low, normalized, base_date)
    high_value = _xnpv(high, normalized, base_date)
    if abs(low_value) <= tolerance:
        return {"annual_rate": low, "unavailable_reason": None, "iterations": 0}
    if abs(high_value) <= tolerance:
        return {"annual_rate": high, "unavailable_reason": None, "iterations": 0}
    if low_value * high_value > 0:
        return {
            "annual_rate": None,
            "unavailable_reason": "xirr_root_not_bracketed",
            "iterations": 0,
        }

    for iteration in range(1, max_iterations + 1):
        midpoint = (low + high) / 2.0
        midpoint_value = _xnpv(midpoint, normalized, base_date)
        if abs(midpoint_value) <= tolerance or (high - low) / 2.0 <= tolerance:
            return {
                "annual_rate": midpoint,
                "unavailable_reason": None,
                "iterations": iteration,
            }
        if low_value * midpoint_value <= 0:
            high = midpoint
            high_value = midpoint_value
        else:
            low = midpoint
            low_value = midpoint_value

    return {
        "annual_rate": None,
        "unavailable_reason": "xirr_max_iterations_exceeded",
        "iterations": max_iterations,
    }
