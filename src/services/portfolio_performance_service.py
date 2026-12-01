# -*- coding: utf-8 -*-
"""Portfolio TWR/XIRR orchestration over immutable ledger replay."""

from __future__ import annotations

import json
from datetime import date
from typing import Any, Dict, Optional

from src.repositories.portfolio_repo import PortfolioRepository
from src.services.portfolio_performance_math import calculate_twr, calculate_xirr
from src.services.portfolio_service import PortfolioService


INTERNAL_CASH_FLOW_NOTE_MARKERS = (
    "standalone_fee_cash_out",
    "currency_conversion",
    "internal_transfer",
)


class PortfolioPerformanceService:
    def __init__(
        self,
        repo: Optional[PortfolioRepository] = None,
        portfolio_service: Optional[PortfolioService] = None,
    ) -> None:
        self.repo = repo or PortfolioRepository()
        self.portfolio = portfolio_service or PortfolioService(self.repo)

    def get_performance(
        self,
        *,
        account_id: int,
        from_date: date,
        to_date: date,
        cost_method: str = "avg",
    ) -> Dict[str, Any]:
        if from_date > to_date:
            raise ValueError("from_date must be on or before to_date")
        method = self.portfolio._normalize_cost_method(cost_method)
        account = self.repo.get_account(account_id, include_inactive=False)
        if account is None:
            raise ValueError(f"Active account not found: {account_id}")
        first_activity = self.repo.get_first_activity_date(account_id=account_id, as_of=to_date)
        if first_activity is None:
            return self._unavailable_response(
                account_id=account_id,
                base_currency=account.base_currency,
                from_date=from_date,
                to_date=to_date,
                cost_method=method,
                reason="no_portfolio_activity",
            )

        effective_from = max(from_date, first_activity)
        external_flows = self._external_flows(
            account_id=account_id,
            account_base_currency=account.base_currency,
            from_date=effective_from,
            to_date=to_date,
        )
        external_by_date: Dict[date, float] = {}
        for item in external_flows:
            item_date = date.fromisoformat(item["date"])
            external_by_date[item_date] = external_by_date.get(item_date, 0.0) + float(
                item["portfolio_amount"]
            )

        observation_dates = {effective_from, to_date}
        observation_dates.update(
            item_date for item_date in external_by_date if effective_from < item_date <= to_date
        )
        valuations: list[Dict[str, Any]] = []
        twr_inputs = []
        fx_stale = any(bool(item["fx_stale"]) for item in external_flows)
        valuation_available = True
        for on_date in sorted(observation_dates):
            replay = self.portfolio._replay_account(
                account=account,
                as_of_date=on_date,
                cost_method=method,
                include_realtime=False,
            )
            positions = replay["public"]["positions"]
            point_available = all(bool(item.get("price_available", True)) for item in positions)
            valuation_available = valuation_available and point_available
            flow_for_math = (
                0.0 if on_date == effective_from else float(external_by_date.get(on_date, 0.0))
            )
            valuation = {
                "date": on_date.isoformat(),
                "total_equity": float(replay["total_equity"]),
                "total_cash": float(replay["total_cash"]),
                "total_market_value": float(replay["total_market_value"]),
                "external_flow": flow_for_math,
                "valuation_available": point_available,
                "fx_stale": bool(replay["fx_stale"]),
            }
            valuations.append(valuation)
            twr_inputs.append((on_date, valuation["total_equity"], flow_for_math))
            fx_stale = fx_stale or bool(replay["fx_stale"])
            payload = dict(replay["payload"])
            payload["performance_input"] = {
                "external_flow": flow_for_math,
                "valuation_available": point_available,
            }
            self.repo.upsert_daily_snapshot(
                account_id=account_id,
                snapshot_date=on_date,
                cost_method=method,
                base_currency=account.base_currency,
                total_cash=float(replay["total_cash"]),
                total_market_value=float(replay["total_market_value"]),
                total_equity=float(replay["total_equity"]),
                unrealized_pnl=float(replay["unrealized_pnl"]),
                realized_pnl=float(replay["realized_pnl"]),
                fee_total=float(replay["fee_total"]),
                tax_total=float(replay["tax_total"]),
                fx_stale=bool(replay["fx_stale"]),
                payload=json.dumps(payload, ensure_ascii=False, allow_nan=False, sort_keys=True),
            )

        twr = calculate_twr(twr_inputs)
        xirr_inputs = self._xirr_inputs(
            valuations=valuations,
            external_flows=external_flows,
            effective_from=effective_from,
        )
        xirr = calculate_xirr(
            [
                (date.fromisoformat(item["date"]), float(item["amount"]))
                for item in xirr_inputs
            ]
        )
        if not valuation_available:
            twr = {
                "return_rate": None,
                "unavailable_reason": "valuation_price_unavailable",
                "period_returns": twr.get("period_returns", []),
            }
            xirr = {
                "annual_rate": None,
                "unavailable_reason": "valuation_price_unavailable",
                "iterations": 0,
            }

        return {
            "account_id": account_id,
            "from_date": from_date.isoformat(),
            "to_date": to_date.isoformat(),
            "effective_from_date": effective_from.isoformat(),
            "base_currency": account.base_currency,
            "cost_method": method,
            "fx_stale": fx_stale,
            "data_available": valuation_available,
            "twr": {"method": "time_weighted_return", **twr},
            "xirr": {"method": "xirr_bisection", **xirr},
            "inputs": {
                "valuations": valuations,
                "external_flows": external_flows,
                "xirr_cash_flows": xirr_inputs,
            },
        }

    def _external_flows(
        self,
        *,
        account_id: int,
        account_base_currency: str,
        from_date: date,
        to_date: date,
    ) -> list[Dict[str, Any]]:
        reversed_ids = self.repo.list_reversed_event_ids(account_id=account_id, as_of=to_date)
        rows: list[tuple[str, date, int, str, float, str]] = []
        for row in self.repo.list_opening_cash(account_id=account_id, as_of=to_date):
            if int(row.id) in reversed_ids["opening_cash"] or row.effective_date < from_date:
                continue
            rows.append(
                (
                    "opening_cash",
                    row.effective_date,
                    int(row.id),
                    "deposit",
                    float(row.amount),
                    row.currency,
                )
            )
        for row in self.repo.list_cash_ledger(account_id, as_of=to_date):
            if int(row.id) in reversed_ids["cash"] or row.event_date < from_date:
                continue
            note = str(row.note or "").lower()
            if any(marker in note for marker in INTERNAL_CASH_FLOW_NOTE_MARKERS):
                continue
            rows.append(
                (
                    "cash_ledger",
                    row.event_date,
                    int(row.id),
                    "deposit" if row.direction == "in" else "withdrawal",
                    float(row.amount) if row.direction == "in" else -float(row.amount),
                    row.currency,
                )
            )

        items: list[Dict[str, Any]] = []
        for source, on_date, event_id, direction, local_amount, currency in sorted(
            rows,
            key=lambda item: (item[1], item[0], item[2]),
        ):
            converted, stale, fx_source = self.portfolio.convert_amount(
                amount=local_amount,
                from_currency=currency,
                to_currency=account_base_currency,
                as_of_date=on_date,
            )
            items.append(
                {
                    "date": on_date.isoformat(),
                    "source": source,
                    "event_id": event_id,
                    "direction": direction,
                    "currency": str(currency).upper(),
                    "local_amount": local_amount,
                    "portfolio_amount": float(converted),
                    "base_currency": account_base_currency,
                    "fx_source": fx_source,
                    "fx_stale": bool(stale),
                }
            )
        return items

    @staticmethod
    def _xirr_inputs(
        *,
        valuations: list[Dict[str, Any]],
        external_flows: list[Dict[str, Any]],
        effective_from: date,
    ) -> list[Dict[str, Any]]:
        if not valuations:
            return []
        inputs = [
            {
                "date": effective_from.isoformat(),
                "amount": -float(valuations[0]["total_equity"]),
                "source": "period_opening_equity",
            }
        ]
        inputs.extend(
            {
                "date": item["date"],
                "amount": -float(item["portfolio_amount"]),
                "source": item["source"],
            }
            for item in external_flows
            if date.fromisoformat(item["date"]) > effective_from
        )
        inputs.append(
            {
                "date": valuations[-1]["date"],
                "amount": float(valuations[-1]["total_equity"]),
                "source": "period_closing_equity",
            }
        )
        return inputs

    @staticmethod
    def _unavailable_response(
        *,
        account_id: int,
        base_currency: str,
        from_date: date,
        to_date: date,
        cost_method: str,
        reason: str,
    ) -> Dict[str, Any]:
        return {
            "account_id": account_id,
            "from_date": from_date.isoformat(),
            "to_date": to_date.isoformat(),
            "effective_from_date": None,
            "base_currency": base_currency,
            "cost_method": cost_method,
            "fx_stale": False,
            "data_available": False,
            "twr": {
                "method": "time_weighted_return",
                "return_rate": None,
                "unavailable_reason": reason,
                "period_returns": [],
            },
            "xirr": {
                "method": "xirr_bisection",
                "annual_rate": None,
                "unavailable_reason": reason,
                "iterations": 0,
            },
            "inputs": {"valuations": [], "external_flows": [], "xirr_cash_flows": []},
        }
