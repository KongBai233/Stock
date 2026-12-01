# -*- coding: utf-8 -*-
"""Normalized persistence and monotonic state transitions for consensus."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import desc, func, select

from src.services.consensus_contracts import ConsensusRequest, ConsensusResult, ModelOpinion
from src.storage import (
    AnalysisEvidencePackRecord,
    ConsensusDecisionRecord,
    ConsensusRunRecord,
    DatabaseManager,
    ModelOpinionRecord,
)


_ACTIVE_STATUSES = {"created", "collecting", "judging"}
_TERMINAL_STATUSES = {"complete", "incomplete", "judge_failed", "blocked"}
_ALLOWED_TRANSITIONS = {
    "created": {"collecting", "incomplete", "judge_failed", "blocked"},
    "collecting": {"judging", "incomplete", "judge_failed", "blocked"},
    "judging": {"complete", "incomplete", "judge_failed", "blocked"},
}
_OPINION_STATUSES = {
    "succeeded",
    "failed",
    "timeout",
    "invalid_json",
    "schema_failed",
    "budget_blocked",
}
_JUDGE_STATUSES = _OPINION_STATUSES
_ERROR_CODE_PATTERN = re.compile(r"[a-z0-9][a-z0-9_.:-]{0,127}")
_ANONYMOUS_LABELS = {"A", "B", "C"}
_FORBIDDEN_USAGE_KEYS = {
    "access_token",
    "api_key",
    "api_token",
    "auth_token",
    "authorization",
    "cookie",
    "credentials",
    "messages",
    "model_credentials",
    "password",
    "prompt",
    "prompts",
    "provider_response",
    "raw_provider_response",
    "raw_response",
    "refresh_token",
    "request_headers",
    "response_headers",
    "secret",
    "secret_key",
    "session_token",
    "webhook_url",
}


class ConsensusRepository:
    """Persist only validated contracts and prevent terminal rewrites."""

    def __init__(self, db_manager: DatabaseManager | None = None) -> None:
        self.db = db_manager or DatabaseManager.get_instance()

    def create_run(
        self,
        request: ConsensusRequest,
        *,
        prompt_version: str,
    ) -> ConsensusRunRecord:
        if not isinstance(request, ConsensusRequest):
            raise TypeError("request must be a ConsensusRequest")
        safe_prompt_version = _required_identifier(prompt_version, field_name="prompt_version")
        request_key = _request_key(request, safe_prompt_version)
        now = datetime.now(timezone.utc)

        def _create(session):
            existing = session.execute(
                select(ConsensusRunRecord).where(
                    ConsensusRunRecord.request_key == request_key,
                )
            ).scalar_one_or_none()
            if existing is not None:
                return _detach(session, existing)

            evidence = _find_evidence_pack(session, request.evidence_pack_hash)
            if evidence is None:
                raise KeyError(f"evidence pack not found: {request.evidence_pack_hash}")
            if evidence.subject_market != request.subject_market:
                raise ValueError("consensus request market does not match evidence pack")
            if evidence.subject_symbol != request.subject_symbol:
                raise ValueError("consensus request symbol does not match evidence pack")

            row = ConsensusRunRecord(
                request_key=request_key,
                evidence_pack_hash=request.evidence_pack_hash,
                subject_market=request.subject_market,
                subject_symbol=request.subject_symbol,
                analysis_mode=request.analysis_mode,
                provider_ids_json=_encode_json(list(request.provider_ids)),
                judge_provider_id=request.judge_provider_id,
                trigger_event_key=request.trigger_event_key,
                prompt_version=safe_prompt_version,
                required_count=3,
                status="created",
                started_at=now,
                estimated_cost_cny_10000=0,
                actual_cost_cny_10000=None,
                created_at=now,
                updated_at=now,
            )
            session.add(row)
            return _detach(session, row)

        return self.db._run_write_transaction("create consensus run", _create)

    def transition(
        self,
        run_id: int,
        status: str,
        *,
        error_summary: str | None = None,
    ) -> ConsensusRunRecord:
        target = str(status or "").strip()
        if target not in _ACTIVE_STATUSES | _TERMINAL_STATUSES:
            raise ValueError(f"unsupported consensus status: {target}")
        safe_error = _optional_error_code(error_summary, field_name="error_summary")
        now = datetime.now(timezone.utc)

        def _transition(session):
            row = _load_run(session, run_id)
            _require_transition(row, target)
            if target == "complete":
                raise ValueError("complete transition requires a persisted consensus decision")
            row.status = target
            row.error_summary = safe_error
            row.finished_at = now if target in _TERMINAL_STATUSES else None
            if target in _TERMINAL_STATUSES:
                _set_run_cost_totals(row, _opinion_rows(session, row.id))
            row.updated_at = now
            return _detach(session, row)

        return self.db._run_write_transaction("transition consensus run", _transition)

    def record_opinion(
        self,
        run_id: int,
        *,
        provider_id: str,
        model_name: str,
        backend_name: str,
        prompt_version: str,
        status: str,
        opinion: ModelOpinion | None = None,
        anonymous_label: str | None = None,
        usage: Mapping[str, Any] | None = None,
        estimated_cost_cny_10000: int = 0,
        actual_cost_cny_10000: int | None = None,
        latency_ms: int | None = None,
        error_code: str | None = None,
    ) -> ModelOpinionRecord:
        safe_provider = _required_identifier(provider_id, field_name="provider_id", limit=128)
        safe_model = _required_identifier(model_name, field_name="model_name", limit=256)
        safe_backend = _required_identifier(backend_name, field_name="backend_name", limit=128)
        safe_prompt_version = _required_identifier(prompt_version, field_name="prompt_version")
        safe_status = str(status or "").strip()
        if safe_status not in _OPINION_STATUSES:
            raise ValueError(f"unsupported opinion status: {safe_status}")
        if safe_status == "succeeded" and not isinstance(opinion, ModelOpinion):
            raise ValueError("succeeded opinion requires a validated ModelOpinion")
        if safe_status != "succeeded" and opinion is not None:
            raise ValueError("failed opinion must not persist response content")
        if anonymous_label is not None and anonymous_label not in _ANONYMOUS_LABELS:
            raise ValueError("anonymous label must be A, B, or C")
        safe_error = _optional_error_code(error_code, field_name="error_code")
        if safe_status == "succeeded" and safe_error is not None:
            raise ValueError("succeeded opinion must not include error_code")
        if safe_status != "succeeded" and safe_error is None:
            raise ValueError("failed opinion requires error_code")
        if safe_status != "succeeded" and anonymous_label is not None:
            raise ValueError("failed opinion must not receive an anonymous label")
        estimated_cost = _nonnegative_integer(
            estimated_cost_cny_10000,
            field_name="estimated_cost_cny_10000",
        )
        actual_cost = _optional_nonnegative_integer(
            actual_cost_cny_10000,
            field_name="actual_cost_cny_10000",
        )
        latency = _optional_nonnegative_integer(latency_ms, field_name="latency_ms")
        usage_json = _encode_usage(usage)
        now = datetime.now(timezone.utc)

        def _record(session):
            run = _load_run(session, run_id)
            if run.status in _TERMINAL_STATUSES:
                raise ValueError(f"consensus run is terminal: {run.status}")
            if run.status != "collecting":
                raise ValueError("opinions may only be recorded while collecting")
            providers = _provider_ids(run)
            if safe_provider not in providers:
                raise ValueError("opinion provider is not part of the consensus request")
            existing_provider = session.execute(
                select(ModelOpinionRecord).where(
                    ModelOpinionRecord.run_id == run_id,
                    ModelOpinionRecord.provider_id == safe_provider,
                )
            ).scalar_one_or_none()
            if existing_provider is not None:
                raise ValueError(f"provider opinion already recorded: {safe_provider}")
            if anonymous_label is not None:
                existing_label = session.execute(
                    select(ModelOpinionRecord).where(
                        ModelOpinionRecord.run_id == run_id,
                        ModelOpinionRecord.anonymous_label == anonymous_label,
                    )
                ).scalar_one_or_none()
                if existing_label is not None:
                    raise ValueError(f"anonymous label already used: {anonymous_label}")

            opinion_json = None
            if opinion is not None:
                evidence = _find_evidence_pack(session, run.evidence_pack_hash)
                if evidence is None:
                    raise RuntimeError("consensus evidence pack is missing")
                opinion.validate_evidence_refs(evidence.canonical_payload)
                opinion_json = _encode_json(opinion.model_dump(mode="json"))

            row = ModelOpinionRecord(
                run_id=run_id,
                provider_id=safe_provider,
                model_name=safe_model,
                backend_name=safe_backend,
                prompt_version=safe_prompt_version,
                anonymous_label=anonymous_label,
                opinion_json=opinion_json,
                usage_json=usage_json,
                estimated_cost_cny_10000=estimated_cost,
                actual_cost_cny_10000=actual_cost,
                latency_ms=latency,
                status=safe_status,
                error_code=safe_error,
                created_at=now,
                updated_at=now,
            )
            session.add(row)
            return _detach(session, row)

        return self.db._run_write_transaction("record model opinion", _record)

    def record_decision(
        self,
        run_id: int,
        *,
        result: ConsensusResult,
        raw_result: ConsensusResult | None,
        judge_provider_id: str,
        judge_model: str,
        judge_backend: str,
        prompt_version: str,
        guardrail_state: str,
        guardrail_reasons: Sequence[str],
        usage: Mapping[str, Any] | None = None,
        estimated_cost_cny_10000: int = 0,
        actual_cost_cny_10000: int | None = None,
        latency_ms: int | None = None,
        judge_status: str = "succeeded",
        error_code: str | None = None,
    ) -> ConsensusDecisionRecord:
        if not isinstance(result, ConsensusResult):
            raise TypeError("result must be a ConsensusResult")
        if raw_result is not None and not isinstance(raw_result, ConsensusResult):
            raise TypeError("raw_result must be a ConsensusResult or None")
        if result.status not in {"complete", "blocked", "judge_failed"}:
            raise ValueError("a persisted decision must be complete, blocked, or judge_failed")
        safe_judge_provider = _required_identifier(
            judge_provider_id,
            field_name="judge_provider_id",
            limit=128,
        )
        safe_judge_model = _required_identifier(judge_model, field_name="judge_model", limit=256)
        safe_judge_backend = _required_identifier(
            judge_backend,
            field_name="judge_backend",
            limit=128,
        )
        safe_prompt_version = _required_identifier(prompt_version, field_name="prompt_version")
        safe_guardrail_state = _required_identifier(
            guardrail_state,
            field_name="guardrail_state",
            limit=32,
        )
        safe_reasons = tuple(str(item).strip() for item in guardrail_reasons)
        if any(not item for item in safe_reasons):
            raise ValueError("guardrail_reasons entries must not be blank")
        safe_judge_status = str(judge_status or "").strip()
        if safe_judge_status not in _JUDGE_STATUSES:
            raise ValueError(f"unsupported judge status: {safe_judge_status}")
        if result.status in {"complete", "blocked"} and safe_judge_status != "succeeded":
            raise ValueError("complete or blocked decision requires succeeded judge status")
        safe_error = _optional_error_code(error_code, field_name="error_code")
        if safe_judge_status == "succeeded" and safe_error is not None:
            raise ValueError("succeeded judge audit must not include error_code")
        if safe_judge_status != "succeeded" and safe_error is None:
            raise ValueError("failed judge audit requires error_code")
        if result.status == "judge_failed":
            if safe_judge_status == "succeeded":
                raise ValueError("judge_failed decision requires failed judge status")
            if raw_result is not None:
                raise ValueError("judge_failed decision must not persist a raw_result")
        estimated_cost = _nonnegative_integer(
            estimated_cost_cny_10000,
            field_name="estimated_cost_cny_10000",
        )
        actual_cost = _optional_nonnegative_integer(
            actual_cost_cny_10000,
            field_name="actual_cost_cny_10000",
        )
        latency = _optional_nonnegative_integer(latency_ms, field_name="latency_ms")
        usage_json = _encode_usage(usage)
        decision_json = _encode_json(result.model_dump(mode="json"))
        raw_decision_json = (
            _encode_json(raw_result.model_dump(mode="json"))
            if raw_result is not None
            else None
        )
        now = datetime.now(timezone.utc)

        def _record(session):
            run = _load_run(session, run_id)
            if run.status in _TERMINAL_STATUSES:
                raise ValueError(f"consensus run is terminal: {run.status}")
            if run.status != "judging":
                raise ValueError("consensus decision may only be recorded while judging")
            if result.run_id != run.id:
                raise ValueError("consensus result run_id does not match the run")
            if result.evidence_pack_hash != run.evidence_pack_hash:
                raise ValueError("consensus result evidence hash does not match the run")
            if raw_result is not None and (
                raw_result.run_id != run.id
                or raw_result.evidence_pack_hash != run.evidence_pack_hash
            ):
                raise ValueError("raw consensus result does not match the run")
            if safe_judge_provider != run.judge_provider_id:
                raise ValueError("judge provider does not match the consensus request")
            existing = session.execute(
                select(ConsensusDecisionRecord).where(
                    ConsensusDecisionRecord.run_id == run.id,
                )
            ).scalar_one_or_none()
            if existing is not None:
                raise ValueError("consensus decision already exists")

            opinions = _opinion_rows(session, run.id)
            valid_opinions = [
                item
                for item in opinions
                if item.status == "succeeded" and item.opinion_json is not None
            ]
            if result.status == "complete" and len(valid_opinions) != run.required_count:
                raise ValueError("complete consensus requires three valid opinions")
            if result.status == "complete":
                _anonymous_payload_from_rows(valid_opinions, required_count=run.required_count)

            row = ConsensusDecisionRecord(
                run_id=run.id,
                judge_provider_id=safe_judge_provider,
                judge_model=safe_judge_model,
                judge_backend=safe_judge_backend,
                prompt_version=safe_prompt_version,
                raw_decision_json=raw_decision_json,
                decision_json=decision_json,
                guardrail_state=safe_guardrail_state,
                guardrail_reasons_json=_encode_json(list(safe_reasons)),
                usage_json=usage_json,
                estimated_cost_cny_10000=estimated_cost,
                actual_cost_cny_10000=actual_cost,
                latency_ms=latency,
                judge_status=safe_judge_status,
                error_code=safe_error,
                created_at=now,
                updated_at=now,
            )
            session.add(row)

            run.status = result.status
            run.finished_at = now
            _set_run_cost_totals(
                run,
                opinions,
                extra_estimated_cost=estimated_cost,
                extra_actual_cost=actual_cost,
            )
            run.error_summary = safe_error
            run.updated_at = now
            return _detach(session, row)

        return self.db._run_write_transaction("record consensus decision", _record)

    def get_run(self, run_id: int) -> ConsensusRunRecord:
        with self.db.get_session() as session:
            return _detach(session, _load_run(session, run_id))

    def list_runs(
        self,
        *,
        subject_market: str | None = None,
        subject_symbol: str | None = None,
        status: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[tuple[ConsensusRunRecord, ...], int]:
        """Return newest consensus runs with bounded API pagination."""

        safe_page = max(1, int(page))
        safe_page_size = max(1, min(int(page_size), 100))
        conditions = []
        if subject_market:
            conditions.append(ConsensusRunRecord.subject_market == subject_market)
        if subject_symbol:
            conditions.append(ConsensusRunRecord.subject_symbol == subject_symbol)
        if status:
            conditions.append(ConsensusRunRecord.status == status)
        with self.db.get_session() as session:
            count_query = select(func.count(ConsensusRunRecord.id))
            rows_query = select(ConsensusRunRecord)
            if conditions:
                count_query = count_query.where(*conditions)
                rows_query = rows_query.where(*conditions)
            total = int(session.execute(count_query).scalar() or 0)
            rows = list(session.execute(
                rows_query
                .order_by(desc(ConsensusRunRecord.started_at), desc(ConsensusRunRecord.id))
                .offset((safe_page - 1) * safe_page_size)
                .limit(safe_page_size)
            ).scalars())
            return tuple(_detach(session, row) for row in rows), total

    def find_trigger_event_run(
        self,
        *,
        subject_market: str,
        subject_symbol: str,
        trigger_event_key: str,
    ) -> ConsensusRunRecord | None:
        """Return the newest persisted run for one material event identity."""

        with self.db.get_session() as session:
            row = session.execute(
                select(ConsensusRunRecord)
                .where(
                    ConsensusRunRecord.subject_market == subject_market,
                    ConsensusRunRecord.subject_symbol == subject_symbol,
                    ConsensusRunRecord.trigger_event_key == trigger_event_key,
                )
                .order_by(desc(ConsensusRunRecord.started_at), desc(ConsensusRunRecord.id))
                .limit(1)
            ).scalar_one_or_none()
            return _detach(session, row) if row is not None else None

    def latest_guarded_run(
        self,
        *,
        subject_market: str,
        subject_symbol: str,
    ) -> ConsensusRunRecord | None:
        """Return the latest complete or guardrail-blocked analysis for cooldown checks."""

        with self.db.get_session() as session:
            row = session.execute(
                select(ConsensusRunRecord)
                .where(
                    ConsensusRunRecord.subject_market == subject_market,
                    ConsensusRunRecord.subject_symbol == subject_symbol,
                    ConsensusRunRecord.status.in_(("complete", "blocked")),
                )
                .order_by(desc(ConsensusRunRecord.finished_at), desc(ConsensusRunRecord.id))
                .limit(1)
            ).scalar_one_or_none()
            return _detach(session, row) if row is not None else None

    def list_opinions(self, run_id: int) -> tuple[ModelOpinionRecord, ...]:
        with self.db.get_session() as session:
            _load_run(session, run_id)
            rows = _opinion_rows(session, run_id)
            return tuple(_detach(session, row) for row in rows)

    def assign_anonymous_labels(
        self,
        run_id: int,
        labels_by_provider: Mapping[str, str],
    ) -> tuple[ModelOpinionRecord, ...]:
        """Atomically attach one deterministic A/B/C label to each valid opinion."""

        safe_mapping = {
            _required_identifier(provider_id, field_name="provider_id", limit=128): str(
                label
            ).strip()
            for provider_id, label in labels_by_provider.items()
        }
        if len(safe_mapping) != 3 or set(safe_mapping.values()) != _ANONYMOUS_LABELS:
            raise ValueError("anonymous labels must map three providers to A, B, and C")
        now = datetime.now(timezone.utc)

        def _assign(session):
            run = _load_run(session, run_id)
            if run.status != "collecting":
                raise ValueError("anonymous labels may only be assigned while collecting")
            rows = _opinion_rows(session, run.id)
            valid_rows = [
                row
                for row in rows
                if row.status == "succeeded" and row.opinion_json is not None
            ]
            if len(valid_rows) != run.required_count:
                raise ValueError("anonymous labels require three valid opinions")
            if set(safe_mapping) != {row.provider_id for row in valid_rows}:
                raise ValueError("anonymous label providers must match valid opinions")
            for row in valid_rows:
                label = safe_mapping[row.provider_id]
                if row.anonymous_label not in {None, label}:
                    raise ValueError("anonymous label assignment is immutable")
                row.anonymous_label = label
                row.updated_at = now
            session.flush()
            return tuple(_detach(session, row) for row in valid_rows)

        return self.db._run_write_transaction("assign anonymous opinion labels", _assign)

    def get_decision(self, run_id: int) -> ConsensusDecisionRecord | None:
        with self.db.get_session() as session:
            _load_run(session, run_id)
            row = session.execute(
                select(ConsensusDecisionRecord).where(
                    ConsensusDecisionRecord.run_id == run_id,
                )
            ).scalar_one_or_none()
            return _detach(session, row) if row is not None else None

    def anonymous_judge_payload(self, run_id: int) -> tuple[dict[str, Any], ...]:
        """Return validated A/B/C content with every provider identity removed."""

        with self.db.get_session() as session:
            run = _load_run(session, run_id)
            if run.status not in {"judging", "complete", "blocked", "judge_failed"}:
                raise ValueError("anonymous judge payload is unavailable before judging")
            rows = [
                item
                for item in _opinion_rows(session, run_id)
                if item.status == "succeeded" and item.opinion_json is not None
            ]
            return _anonymous_payload_from_rows(rows, required_count=run.required_count)


def _request_key(request: ConsensusRequest, prompt_version: str) -> str:
    request_payload = request.model_dump(mode="json")
    request_payload["provider_ids"] = sorted(
        request.provider_ids,
        key=str.casefold,
    )
    payload = {
        "prompt_version": prompt_version,
        "request": request_payload,
    }
    return hashlib.sha256(_encode_json(payload).encode("utf-8")).hexdigest()


def _encode_json(value: Any) -> str:
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise ValueError("consensus audit values must be finite JSON") from exc


def _encode_usage(usage: Mapping[str, Any] | None) -> str:
    value = dict(usage or {})
    forbidden_path = _find_forbidden_usage_key(value)
    if forbidden_path is not None:
        raise ValueError(f"usage audit contains forbidden content at {forbidden_path}")
    encoded = _encode_json(value)
    if len(encoded.encode("utf-8")) > 4096:
        raise ValueError("usage audit exceeds 4096 UTF-8 bytes")
    return encoded


def _find_forbidden_usage_key(value: Any, path: str = "") -> str | None:
    if isinstance(value, Mapping):
        for key, child in value.items():
            key_text = str(key)
            split_camel = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", key_text)
            normalized = re.sub(r"[^a-z0-9]+", "_", split_camel.lower()).strip("_")
            child_path = f"{path}/{key_text}"
            if (
                normalized in _FORBIDDEN_USAGE_KEYS
                or normalized == "headers"
                or normalized.endswith("_headers")
                or normalized.endswith("_prompt")
                or normalized.endswith("_prompts")
            ):
                return child_path
            nested = _find_forbidden_usage_key(child, child_path)
            if nested is not None:
                return nested
        return None
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        for index, child in enumerate(value):
            nested = _find_forbidden_usage_key(child, f"{path}/{index}")
            if nested is not None:
                return nested
    return None


def _required_identifier(value: str, *, field_name: str, limit: int = 64) -> str:
    normalized = str(value or "").strip()
    if not normalized:
        raise ValueError(f"{field_name} is required")
    if len(normalized) > limit or "\n" in normalized or "\r" in normalized:
        raise ValueError(f"{field_name} is invalid")
    return normalized


def _optional_error_code(value: str | None, *, field_name: str) -> str | None:
    if value is None:
        return None
    normalized = str(value).strip().lower()
    if _ERROR_CODE_PATTERN.fullmatch(normalized) is None:
        raise ValueError(f"{field_name} must be a sanitized error code")
    return normalized


def _nonnegative_integer(value: int, *, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{field_name} must be a non-negative integer")
    return value


def _optional_nonnegative_integer(value: int | None, *, field_name: str) -> int | None:
    if value is None:
        return None
    return _nonnegative_integer(value, field_name=field_name)


def _load_run(session, run_id: int) -> ConsensusRunRecord:
    row = session.get(ConsensusRunRecord, run_id)
    if row is None:
        raise KeyError(f"consensus run not found: {run_id}")
    return row


def _find_evidence_pack(session, sha256: str) -> AnalysisEvidencePackRecord | None:
    return session.execute(
        select(AnalysisEvidencePackRecord).where(
            AnalysisEvidencePackRecord.sha256 == sha256,
        )
    ).scalar_one_or_none()


def _provider_ids(run: ConsensusRunRecord) -> tuple[str, ...]:
    value = json.loads(run.provider_ids_json)
    if not isinstance(value, list) or len(value) != run.required_count:
        raise RuntimeError("stored consensus provider identities are corrupted")
    providers = tuple(str(item) for item in value)
    if len(set(providers)) != run.required_count:
        raise RuntimeError("stored consensus provider identities are corrupted")
    return providers


def _require_transition(run: ConsensusRunRecord, target: str) -> None:
    if run.status in _TERMINAL_STATUSES:
        raise ValueError(f"consensus run is terminal: {run.status}")
    if target not in _ALLOWED_TRANSITIONS.get(run.status, set()):
        raise ValueError(f"invalid consensus transition: {run.status} -> {target}")


def _opinion_rows(session, run_id: int) -> list[ModelOpinionRecord]:
    return list(
        session.execute(
            select(ModelOpinionRecord)
            .where(ModelOpinionRecord.run_id == run_id)
            .order_by(ModelOpinionRecord.id)
        ).scalars()
    )


def _set_run_cost_totals(
    run: ConsensusRunRecord,
    opinions: Sequence[ModelOpinionRecord],
    *,
    extra_estimated_cost: int = 0,
    extra_actual_cost: int | None = 0,
) -> None:
    run.estimated_cost_cny_10000 = extra_estimated_cost + sum(
        item.estimated_cost_cny_10000 for item in opinions
    )
    actual_costs = [item.actual_cost_cny_10000 for item in opinions]
    actual_costs.append(extra_actual_cost)
    run.actual_cost_cny_10000 = (
        sum(actual_costs)
        if all(item is not None for item in actual_costs)
        else None
    )


def _anonymous_payload_from_rows(
    rows: Sequence[ModelOpinionRecord],
    *,
    required_count: int,
) -> tuple[dict[str, Any], ...]:
    if len(rows) != required_count:
        raise ValueError("anonymous judge payload requires three valid opinions")
    labels = [row.anonymous_label for row in rows]
    if set(labels) != _ANONYMOUS_LABELS:
        raise ValueError("anonymous judge payload requires unique A/B/C labels")

    payload: list[dict[str, Any]] = []
    for row in sorted(rows, key=lambda item: item.anonymous_label or ""):
        opinion = ModelOpinion.model_validate_json(row.opinion_json)
        payload.append(
            {
                "label": row.anonymous_label,
                "opinion": opinion.model_dump(mode="json"),
            }
        )
    return tuple(payload)


def _detach(session, row):
    session.flush()
    session.refresh(row)
    session.expunge(row)
    return row
