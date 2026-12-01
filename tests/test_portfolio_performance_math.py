# -*- coding: utf-8 -*-
"""Deterministic tests for portfolio TWR and XIRR calculations."""

from __future__ import annotations

import unittest
from datetime import date

from src.services.portfolio_performance_math import calculate_twr, calculate_xirr


class PortfolioPerformanceMathTestCase(unittest.TestCase):
    def test_twr_without_external_flows_equals_total_equity_return(self) -> None:
        result = calculate_twr(
            [
                (date(2025, 1, 1), 100.0, 0.0),
                (date(2025, 12, 31), 110.0, 0.0),
            ]
        )

        self.assertIsNone(result["unavailable_reason"])
        self.assertAlmostEqual(result["return_rate"], 0.10, places=10)
        self.assertEqual(len(result["period_returns"]), 1)

    def test_twr_neutralizes_deposit_immediately_before_valuation(self) -> None:
        result = calculate_twr(
            [
                (date(2025, 1, 1), 100.0, 0.0),
                (date(2025, 6, 1), 200.0, 100.0),
            ]
        )

        self.assertIsNone(result["unavailable_reason"])
        self.assertAlmostEqual(result["return_rate"], 0.0, places=10)
        self.assertAlmostEqual(result["period_returns"][0]["return_rate"], 0.0, places=10)

    def test_xirr_matches_known_one_year_annualized_rate(self) -> None:
        result = calculate_xirr(
            [
                (date(2025, 1, 1), -1000.0),
                (date(2026, 1, 1), 1100.0),
            ]
        )

        self.assertIsNone(result["unavailable_reason"])
        self.assertAlmostEqual(result["annual_rate"], 0.10, places=8)
        self.assertLessEqual(result["iterations"], 200)

    def test_xirr_requires_both_cash_flow_signs(self) -> None:
        result = calculate_xirr(
            [
                (date(2025, 1, 1), -1000.0),
                (date(2026, 1, 1), -100.0),
            ]
        )

        self.assertIsNone(result["annual_rate"])
        self.assertEqual(result["unavailable_reason"], "cash_flows_require_both_signs")

    def test_xirr_reports_when_no_root_is_bracketed(self) -> None:
        result = calculate_xirr(
            [
                (date(2025, 1, 1), -100.0),
                (date(2026, 1, 1), 200.0),
                (date(2027, 1, 1), -200.0),
            ]
        )

        self.assertIsNone(result["annual_rate"])
        self.assertEqual(result["unavailable_reason"], "xirr_root_not_bracketed")


if __name__ == "__main__":
    unittest.main()
