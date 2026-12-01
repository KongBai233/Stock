# -*- coding: utf-8 -*-
"""Read-only broker-to-ledger comparison with persisted audit snapshots."""

from __future__ import annotations

import json
import math
from datetime import datetime
from typing import Any, Dict, Mapping, Optional, Tuple

from src.portfolio.ports import BrokerAccountSnapshot
from src.repositories.portfolio_repo import PortfolioRepository
from src.services.portfolio_service import PortfolioService


RECONCILIATION_TOLERANCES = {
    "quantity": 1e-8,
    "unit_cost": 0.01,
    "cash": 0.01,
    "market_value": 0.01,
}


class PortfolioReconciliationService:
    """Compare a broker observation without mutating ledger source events or caches."""

    def __init__(
        self,
        repo: Optional[PortfolioRepository] = None,
        portfolio_service: Optional[PortfolioService] = None,
    ) -> None:
        self.repo = repo or PortfolioRepository()
        self.portfolio = portfolio_service or PortfolioService(self.repo)

    def compare(
        self,
        *,
        account_id: int,
        observation: Mapping[str, Any] | BrokerAccountSnapshot,
    ) -> Dict[str, Any]:
        account = self.repo.get_account(account_id, include_inactive=False)
        if account is None:
            raise ValueError(f"Active account not found: {account_id}")
        normalized = self._normalize_observation(observation)
        batch_id = normalized["batch_id"]
        if batch_id is not None:
            batch, _ = self.repo.get_import_batch(batch_id=batch_id)
            if batch is None:
                raise ValueError(f"Portfolio import batch not found: {batch_id}")
            if int(batch.account_id) != int(account_id):
                raise ValueError("reconciliation batch does not belong to account")

        as_of = normalized["as_of"]
        replay = self.portfolio._replay_account(
            account=account,
            as_of_date=as_of.date(),
            cost_method="avg",
            include_realtime=False,
        )
        calculated_positions = {
            self._position_key(item["market"], item["symbol"]): item
            for item in replay["public"]["positions"]
        }
        broker_positions = normalized["positions"]
        differences: list[Dict[str, Any]] = []
        unavailable_reasons: list[str] = []
        fx_stale = bool(replay["fx_stale"])

        broker_cash = normalized["cash_by_currency"]
        ledger_cash = {
            str(currency).upper(): float(amount)
            for currency, amount in replay["cash_by_currency"].items()
        }
        for currency in sorted(set(broker_cash) | set(ledger_cash)):
            broker_value = float(broker_cash.get(currency, 0.0))
            ledger_value = float(ledger_cash.get(currency, 0.0))
            if abs(broker_value - ledger_value) > RECONCILIATION_TOLERANCES["cash"]:
                differences.append(
                    self._difference(
                        kind="cash",
                        severity="blocking",
                        identity={"currency": currency},
                        broker_value=broker_value,
                        ledger_value=ledger_value,
                        tolerance=RECONCILIATION_TOLERANCES["cash"],
                    )
                )

        for key in sorted(set(broker_positions) | set(calculated_positions)):
            broker_position = broker_positions.get(key)
            ledger_position = calculated_positions.get(key)
            market, normalized_symbol = key
            if broker_position is None:
                differences.append(
                    {
                        "kind": "missing_broker_position",
                        "severity": "blocking",
                        "market": market,
                        "symbol": normalized_symbol,
                    }
                )
                continue
            if ledger_position is None:
                instrument = self.repo.get_instrument(
                    market=market,
                    symbol=broker_position["storage_symbol"],
                )
                differences.append(
                    {
                        "kind": (
                            "unknown_instrument"
                            if instrument is None
                            else "missing_ledger_position"
                        ),
                        "severity": "blocking",
                        "market": market,
                        "symbol": broker_position["storage_symbol"],
                    }
                )
                continue

            identity = {"market": market, "symbol": normalized_symbol}
            self._append_numeric_difference(
                differences,
                kind="quantity",
                severity="blocking",
                identity=identity,
                broker_value=broker_position["quantity"],
                ledger_value=float(ledger_position["quantity"]),
            )
            self._append_numeric_difference(
                differences,
                kind="unit_cost",
                severity="warning",
                identity=identity,
                broker_value=broker_position["unit_cost"],
                ledger_value=float(ledger_position["avg_cost"]),
            )
            if not bool(ledger_position.get("price_available", True)):
                differences.append(
                    {
                        "kind": "market_value_unavailable",
                        "severity": "warning",
                        **identity,
                        "reason": "ledger_price_unavailable",
                    }
                )
                if "ledger_price_unavailable" not in unavailable_reasons:
                    unavailable_reasons.append("ledger_price_unavailable")
                continue
            broker_market_value_base, stale, fx_source = self.portfolio.convert_amount(
                amount=broker_position["market_value"],
                from_currency=broker_position["currency"],
                to_currency=account.base_currency,
                as_of_date=as_of.date(),
            )
            fx_stale = fx_stale or stale
            if fx_source == "fallback_1_to_1" and "fx_rate_missing" not in unavailable_reasons:
                unavailable_reasons.append("fx_rate_missing")
            self._append_numeric_difference(
                differences,
                kind="market_value",
                severity="warning",
                identity={**identity, "fx_source": fx_source},
                broker_value=broker_market_value_base,
                ledger_value=float(ledger_position["market_value_base"]),
            )

        status = "matched"
        if any(item["severity"] == "blocking" for item in differences):
            status = "blocking"
        elif differences:
            status = "warning"

        broker_snapshot = {
            "as_of": as_of.isoformat(),
            "cash_by_currency": broker_cash,
            "positions": [
                {
                    "market": key[0],
                    "symbol": item["storage_symbol"],
                    "quantity": item["quantity"],
                    "unit_cost": item["unit_cost"],
                    "market_value": item["market_value"],
                    "currency": item["currency"],
                }
                for key, item in sorted(broker_positions.items())
            ],
        }
        calculated_snapshot = {
            "as_of": as_of.date().isoformat(),
            "base_currency": account.base_currency,
            "cash_by_currency": ledger_cash,
            "total_cash": replay["total_cash"],
            "total_market_value": replay["total_market_value"],
            "total_equity": replay["total_equity"],
            "fx_stale": fx_stale,
            "unavailable_reasons": unavailable_reasons,
            "positions": list(replay["public"]["positions"]),
        }
        row = self.repo.create_reconciliation_snapshot(
            account_id=account_id,
            batch_id=batch_id,
            as_of=as_of,
            broker_snapshot_json=self._canonical_json(broker_snapshot),
            calculated_snapshot_json=self._canonical_json(calculated_snapshot),
            differences_json=self._canonical_json(differences),
            status=status,
        )
        return self._serialize_row(row)

    def list_snapshots(self, *, account_id: int, page: int, page_size: int) -> Dict[str, Any]:
        if page < 1:
            raise ValueError("page must be >= 1")
        if page_size < 1 or page_size > 100:
            raise ValueError("page_size must be between 1 and 100")
        if self.repo.get_account(account_id, include_inactive=False) is None:
            raise ValueError(f"Active account not found: {account_id}")
        rows, total = self.repo.list_reconciliation_snapshots(
            account_id=account_id,
            page=page,
            page_size=page_size,
        )
        return {
            "items": [self._serialize_row(row) for row in rows],
            "total": total,
            "page": page,
            "page_size": page_size,
        }

    def _normalize_observation(
        self,
        observation: Mapping[str, Any] | BrokerAccountSnapshot,
    ) -> Dict[str, Any]:
        if isinstance(observation, BrokerAccountSnapshot):
            observation = {
                "as_of": observation.as_of,
                "batch_id": None,
                "cash_by_currency": observation.cash_by_currency,
                "positions": observation.positions,
            }
        if not isinstance(observation, Mapping):
            raise ValueError("observation must be an object")
        as_of = observation.get("as_of")
        if not isinstance(as_of, datetime):
            raise ValueError("observation as_of must be a datetime")
        batch_id = observation.get("batch_id")
        if batch_id is not None and (not isinstance(batch_id, int) or batch_id <= 0):
            raise ValueError("batch_id must be a positive integer")

        cash_input = observation.get("cash_by_currency") or {}
        if not isinstance(cash_input, Mapping):
            raise ValueError("cash_by_currency must be an object")
        cash_by_currency: Dict[str, float] = {}
        for currency, amount in cash_input.items():
            currency_value = self.portfolio._normalize_currency(str(currency))
            if currency_value in cash_by_currency:
                raise ValueError(
                    f"duplicate normalized cash currency: {currency_value}"
                )
            amount_value = self._finite_float(amount, field="cash amount")
            cash_by_currency[currency_value] = amount_value

        positions_input = observation.get("positions") or {}
        if not isinstance(positions_input, Mapping):
            raise ValueError("positions must be keyed by (market, symbol)")
        positions: Dict[Tuple[str, str], Dict[str, Any]] = {}
        for raw_key, raw_position in positions_input.items():
            if not isinstance(raw_key, tuple) or len(raw_key) != 2:
                raise ValueError("position key must be a (market, symbol) tuple")
            if not isinstance(raw_position, Mapping):
                raise ValueError("position value must be an object")
            market = self.portfolio._normalize_stock_desk_market(str(raw_key[0]))
            storage_symbol = self.portfolio._normalize_symbol_for_storage(str(raw_key[1]))
            key = self._position_key(market, storage_symbol)
            if not storage_symbol:
                raise ValueError("position symbol is required")
            if key in positions:
                raise ValueError(f"duplicate normalized position: {market}/{storage_symbol}")
            quantity = self._finite_float(raw_position.get("quantity"), field="quantity")
            unit_cost = self._finite_float(raw_position.get("unit_cost"), field="unit_cost")
            market_value = self._finite_float(
                raw_position.get("market_value"),
                field="market_value",
            )
            if quantity < 0 or unit_cost < 0 or market_value < 0:
                raise ValueError("position quantity, unit_cost, and market_value must be >= 0")
            positions[key] = {
                "storage_symbol": storage_symbol,
                "quantity": quantity,
                "unit_cost": unit_cost,
                "market_value": market_value,
                "currency": self.portfolio._normalize_currency(
                    str(raw_position.get("currency") or "")
                ),
            }
        return {
            "as_of": as_of,
            "batch_id": batch_id,
            "cash_by_currency": dict(sorted(cash_by_currency.items())),
            "positions": positions,
        }

    def _append_numeric_difference(
        self,
        differences: list[Dict[str, Any]],
        *,
        kind: str,
        severity: str,
        identity: Dict[str, Any],
        broker_value: float,
        ledger_value: float,
    ) -> None:
        tolerance = RECONCILIATION_TOLERANCES[kind]
        if abs(float(broker_value) - float(ledger_value)) <= tolerance:
            return
        differences.append(
            self._difference(
                kind=kind,
                severity=severity,
                identity=identity,
                broker_value=float(broker_value),
                ledger_value=float(ledger_value),
                tolerance=tolerance,
            )
        )

    @staticmethod
    def _difference(
        *,
        kind: str,
        severity: str,
        identity: Dict[str, Any],
        broker_value: float,
        ledger_value: float,
        tolerance: float,
    ) -> Dict[str, Any]:
        return {
            "kind": kind,
            "severity": severity,
            **identity,
            "broker_value": broker_value,
            "ledger_value": ledger_value,
            "delta": broker_value - ledger_value,
            "tolerance": tolerance,
        }

    @staticmethod
    def _position_key(market: str, symbol: str) -> Tuple[str, str]:
        return (
            str(market).strip().lower(),
            PortfolioService._normalize_symbol_for_position(symbol),
        )

    @staticmethod
    def _finite_float(value: Any, *, field: str) -> float:
        try:
            result = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{field} must be numeric") from exc
        if not math.isfinite(result):
            raise ValueError(f"{field} must be finite")
        return result

    @staticmethod
    def _canonical_json(value: Any) -> str:
        return json.dumps(
            value,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )

    @staticmethod
    def _serialize_row(row: Any) -> Dict[str, Any]:
        calculated = json.loads(row.calculated_snapshot_json)
        return {
            "id": int(row.id),
            "account_id": int(row.account_id),
            "batch_id": int(row.batch_id) if row.batch_id is not None else None,
            "as_of": row.as_of.isoformat(),
            "status": row.status,
            "base_currency": calculated["base_currency"],
            "fx_stale": bool(calculated.get("fx_stale")),
            "unavailable_reasons": list(calculated.get("unavailable_reasons") or []),
            "tolerances": dict(RECONCILIATION_TOLERANCES),
            "broker_snapshot": json.loads(row.broker_snapshot_json),
            "calculated_snapshot": calculated,
            "differences": json.loads(row.differences_json),
            "created_at": row.created_at.isoformat() if row.created_at else None,
        }
