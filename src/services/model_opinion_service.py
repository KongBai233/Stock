# -*- coding: utf-8 -*-
"""Concurrent provider-isolated collection of strict model opinions."""

from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, replace
from decimal import Decimal
import json
import time
from typing import Any, Mapping, Sequence

from src.config import parse_cny_decimal
from src.llm.generation_backend import (
    GenerationBackend,
    GenerationError,
    GenerationErrorCode,
    GenerationResult,
)
from src.repositories.consensus_repo import ConsensusRepository
from src.services.analysis_budget_service import (
    AnalysisBudgetError,
    AnalysisBudgetReservation,
    AnalysisBudgetService,
    BudgetExceededError,
    UnknownProviderCostError,
)
from src.services.consensus_contracts import ModelOpinion
from src.services.consensus_prompt_builder import (
    ModelOpinionPrompt,
    OpinionCallLimits,
    build_model_opinion_prompt,
)
from src.services.evidence_pack_service import EvidencePackService
from src.storage import ModelOpinionRecord


_MAX_OUTPUT_BYTES = 64 * 1024
_ALLOWED_USAGE_KEYS = frozenset(
    {
        "cache_read_input_tokens",
        "cached_tokens",
        "completion_tokens",
        "input_tokens",
        "output_tokens",
        "prompt_tokens",
        "reasoning_tokens",
        "total_tokens",
    }
)


@dataclass(frozen=True)
class OpinionProviderBinding:
    provider_id: str
    model: str
    backend: GenerationBackend


@dataclass(frozen=True)
class ModelOpinionCollection:
    run_id: int
    ready_for_judge: bool
    successful_count: int
    records: tuple[ModelOpinionRecord, ...]


@dataclass(frozen=True)
class _InvocationOutcome:
    binding: OpinionProviderBinding
    reservation: AnalysisBudgetReservation | None
    status: str
    opinion: ModelOpinion | None
    model_name: str
    backend_name: str
    usage: dict[str, int]
    actual_cny: Decimal | None
    latency_ms: int
    error_code: str | None
    external_call_started: bool


class ModelOpinionService:
    """Collect exactly three independent opinions without cross-provider context."""

    def __init__(
        self,
        *,
        consensus_repository: ConsensusRepository | None = None,
        evidence_service: EvidencePackService | None = None,
        budget_service: AnalysisBudgetService | None = None,
        limits: OpinionCallLimits | None = None,
    ) -> None:
        self.repository = consensus_repository or ConsensusRepository()
        self.evidence_service = evidence_service or EvidencePackService()
        self.budget_service = budget_service or AnalysisBudgetService()
        self.limits = limits or OpinionCallLimits()

    def collect(
        self,
        run_id: int,
        *,
        bindings: Sequence[OpinionProviderBinding],
    ) -> ModelOpinionCollection:
        run = self.repository.get_run(run_id)
        validated_bindings = _validate_bindings(bindings, run.provider_ids_json)
        frozen = self.evidence_service.get(run.evidence_pack_hash)
        opinion_prompt = build_model_opinion_prompt(
            frozen.canonical_json,
            analysis_mode=run.analysis_mode,
            limits=self.limits,
        )

        existing = self.repository.list_opinions(run.id)
        if run.status == "incomplete":
            return _collection(run.id, existing)
        if run.status not in {"created", "collecting"}:
            raise ValueError(f"consensus run cannot collect opinions from status {run.status}")
        if run.status == "created":
            self.repository.transition(run.id, "collecting")

        existing_provider_ids = {row.provider_id for row in existing}
        pending_bindings = tuple(
            binding
            for binding in validated_bindings
            if binding.provider_id not in existing_provider_ids
        )
        outcomes: dict[str, _InvocationOutcome] = {}
        admitted: list[tuple[OpinionProviderBinding, AnalysisBudgetReservation]] = []
        for binding in pending_bindings:
            try:
                reservation = self.budget_service.reserve(
                    kind="llm",
                    run_key=f"consensus:{run.id}",
                    provider=binding.provider_id,
                    purpose="opinion",
                )
            except UnknownProviderCostError:
                outcomes[binding.provider_id] = _blocked_outcome(
                    binding,
                    error_code="unknown_provider_cost",
                )
            except BudgetExceededError:
                outcomes[binding.provider_id] = _blocked_outcome(
                    binding,
                    error_code="budget_exhausted",
                )
            except AnalysisBudgetError:
                outcomes[binding.provider_id] = _blocked_outcome(
                    binding,
                    error_code="budget_reservation_failed",
                )
            else:
                admitted.append((binding, reservation))

        outcomes.update(
            self._invoke_admitted(
                run_id=run.id,
                evidence_hash=frozen.sha256,
                prompt=opinion_prompt,
                admitted=admitted,
            )
        )
        for binding in pending_bindings:
            outcome = outcomes[binding.provider_id]
            self._settle_and_record(run.id, outcome, opinion_prompt.prompt_version)

        records = self.repository.list_opinions(run.id)
        result = _collection(run.id, records)
        if not result.ready_for_judge:
            current = self.repository.get_run(run.id)
            if current.status == "collecting":
                self.repository.transition(
                    run.id,
                    "incomplete",
                    error_summary="insufficient_valid_opinions",
                )
            records = self.repository.list_opinions(run.id)
            result = _collection(run.id, records)
        return result

    def _invoke_admitted(
        self,
        *,
        run_id: int,
        evidence_hash: str,
        prompt: ModelOpinionPrompt,
        admitted: Sequence[tuple[OpinionProviderBinding, AnalysisBudgetReservation]],
    ) -> dict[str, _InvocationOutcome]:
        if not admitted:
            return {}
        executor = ThreadPoolExecutor(
            max_workers=min(3, len(admitted)),
            thread_name_prefix="stock-desk-opinion",
        )
        future_map: dict[Future[_InvocationOutcome], tuple[OpinionProviderBinding, AnalysisBudgetReservation]] = {}
        for binding, reservation in admitted:
            future = executor.submit(
                _invoke_provider,
                binding=binding,
                reservation=reservation,
                prompt=prompt,
                run_id=run_id,
                evidence_hash=evidence_hash,
                limits=self.limits,
            )
            future_map[future] = (binding, reservation)

        done, unfinished = wait(
            future_map,
            timeout=self.limits.timeout_seconds,
        )
        outcomes: dict[str, _InvocationOutcome] = {}
        for future in done:
            binding, reservation = future_map[future]
            try:
                outcome = future.result()
            except Exception:
                outcome = _failed_outcome(
                    binding,
                    reservation,
                    error_code="provider_worker_failed",
                    latency_ms=0,
                )
            outcomes[binding.provider_id] = outcome
        for future in unfinished:
            binding, reservation = future_map[future]
            future.cancel()
            outcomes[binding.provider_id] = _failed_outcome(
                binding,
                reservation,
                status="timeout",
                error_code="timeout",
                latency_ms=self.limits.timeout_seconds * 1000,
            )
        executor.shutdown(wait=False, cancel_futures=True)
        return outcomes

    def _settle_and_record(
        self,
        run_id: int,
        outcome: _InvocationOutcome,
        prompt_version: str,
    ) -> ModelOpinionRecord:
        estimated_units = 0
        actual_units: int | None = 0
        settled = outcome
        if outcome.reservation is not None:
            estimated_units = _cny_to_units(outcome.reservation.estimated_cny)
            try:
                if outcome.external_call_started:
                    finalized = self.budget_service.finalize(
                        outcome.reservation.id,
                        actual_cny=outcome.actual_cny,
                    )
                    actual_units = _cny_to_units(finalized.actual_cny)
                else:
                    self.budget_service.cancel(outcome.reservation.id)
                    actual_units = 0
            except (AnalysisBudgetError, KeyError, ValueError):
                actual_units = None
                settled = replace(
                    outcome,
                    status="failed",
                    opinion=None,
                    error_code="budget_settlement_failed",
                )

        return self.repository.record_opinion(
            run_id,
            provider_id=settled.binding.provider_id,
            model_name=settled.model_name,
            backend_name=settled.backend_name,
            prompt_version=prompt_version,
            status=settled.status,
            opinion=settled.opinion,
            anonymous_label=None,
            usage=settled.usage,
            estimated_cost_cny_10000=estimated_units,
            actual_cost_cny_10000=actual_units,
            latency_ms=settled.latency_ms,
            error_code=settled.error_code,
        )


def _invoke_provider(
    *,
    binding: OpinionProviderBinding,
    reservation: AnalysisBudgetReservation,
    prompt: ModelOpinionPrompt,
    run_id: int,
    evidence_hash: str,
    limits: OpinionCallLimits,
) -> _InvocationOutcome:
    started = time.monotonic()
    try:
        result = binding.backend.generate(
            prompt.prompt,
            {
                "model": binding.model,
                "temperature": 0,
                "max_output_tokens": limits.max_output_tokens,
                "timeout": limits.timeout_seconds,
            },
            system_prompt=prompt.system_prompt,
            stream=False,
            audit_context={
                "run_id": run_id,
                "evidence_pack_hash": evidence_hash,
                "prompt_version": prompt.prompt_version,
                "purpose": "consensus_opinion",
            },
        )
    except GenerationError as exc:
        latency_ms = _elapsed_ms(started)
        status = _generation_error_status(exc.error_code)
        external_started = exc.details.get("external_call_started") is not False
        return _failed_outcome(
            binding,
            reservation,
            status=status,
            error_code=exc.error_code.value,
            latency_ms=latency_ms,
            external_call_started=external_started,
        )
    except Exception:
        return _failed_outcome(
            binding,
            reservation,
            error_code="provider_error",
            latency_ms=_elapsed_ms(started),
        )

    latency_ms = _elapsed_ms(started)
    if not isinstance(result, GenerationResult):
        return _failed_outcome(
            binding,
            reservation,
            error_code="invalid_backend_result",
            latency_ms=latency_ms,
        )
    usage = _sanitize_usage(result.usage)
    actual_cny = _extract_actual_cny(result.usage)
    model_name = _safe_identifier(result.model, fallback=binding.model, limit=256)
    backend_name = _safe_identifier(
        result.backend,
        fallback=str(binding.backend.backend_id),
        limit=128,
    )
    text = result.text
    if not isinstance(text, str) or len(text.encode("utf-8")) > _MAX_OUTPUT_BYTES:
        return _failed_outcome(
            binding,
            reservation,
            status="schema_failed",
            error_code="output_too_large",
            latency_ms=latency_ms,
            usage=usage,
            actual_cny=actual_cny,
            model_name=model_name,
            backend_name=backend_name,
        )
    try:
        json.loads(text, parse_constant=_reject_nonfinite_json_constant)
    except (json.JSONDecodeError, ValueError):
        return _failed_outcome(
            binding,
            reservation,
            status="invalid_json",
            error_code="invalid_json",
            latency_ms=latency_ms,
            usage=usage,
            actual_cny=actual_cny,
            model_name=model_name,
            backend_name=backend_name,
        )
    try:
        opinion = ModelOpinion.model_validate_json(text)
        opinion.validate_evidence_refs(prompt.canonical_evidence_json)
        if opinion.horizon != prompt.horizon:
            raise ValueError("opinion horizon does not match requested horizon")
    except (TypeError, ValueError):
        return _failed_outcome(
            binding,
            reservation,
            status="schema_failed",
            error_code="schema_validation_failed",
            latency_ms=latency_ms,
            usage=usage,
            actual_cny=actual_cny,
            model_name=model_name,
            backend_name=backend_name,
        )
    return _InvocationOutcome(
        binding=binding,
        reservation=reservation,
        status="succeeded",
        opinion=opinion,
        model_name=model_name,
        backend_name=backend_name,
        usage=usage,
        actual_cny=actual_cny,
        latency_ms=latency_ms,
        error_code=None,
        external_call_started=True,
    )


def _validate_bindings(
    bindings: Sequence[OpinionProviderBinding],
    provider_ids_json: str,
) -> tuple[OpinionProviderBinding, OpinionProviderBinding, OpinionProviderBinding]:
    candidates = tuple(bindings)
    if len(candidates) != 3 or any(
        not isinstance(item, OpinionProviderBinding) for item in candidates
    ):
        raise ValueError("exactly three opinion provider bindings are required")
    provider_ids = tuple(item.provider_id for item in candidates)
    if len({item.casefold() for item in provider_ids}) != 3:
        raise ValueError("opinion provider binding IDs must be distinct")
    requested = tuple(json.loads(provider_ids_json))
    if set(provider_ids) != set(requested):
        raise ValueError("opinion provider bindings must match the consensus request")
    for binding in candidates:
        _required_identifier(binding.provider_id, field_name="provider_id", limit=128)
        _required_identifier(binding.model, field_name="model", limit=256)
        backend_id = getattr(binding.backend, "backend_id", "")
        _required_identifier(backend_id, field_name="backend_id", limit=128)
        capabilities = getattr(binding.backend, "capabilities", None)
        if capabilities is None or not capabilities.supports_json:
            raise ValueError("opinion provider backend must support JSON output")
    return candidates  # type: ignore[return-value]


def _blocked_outcome(
    binding: OpinionProviderBinding,
    *,
    error_code: str,
) -> _InvocationOutcome:
    return _InvocationOutcome(
        binding=binding,
        reservation=None,
        status="budget_blocked",
        opinion=None,
        model_name=binding.model,
        backend_name=str(binding.backend.backend_id),
        usage={},
        actual_cny=None,
        latency_ms=0,
        error_code=error_code,
        external_call_started=False,
    )


def _failed_outcome(
    binding: OpinionProviderBinding,
    reservation: AnalysisBudgetReservation,
    *,
    status: str = "failed",
    error_code: str,
    latency_ms: int,
    external_call_started: bool = True,
    usage: Mapping[str, int] | None = None,
    actual_cny: Decimal | None = None,
    model_name: str | None = None,
    backend_name: str | None = None,
) -> _InvocationOutcome:
    return _InvocationOutcome(
        binding=binding,
        reservation=reservation,
        status=status,
        opinion=None,
        model_name=model_name or binding.model,
        backend_name=backend_name or str(binding.backend.backend_id),
        usage=dict(usage or {}),
        actual_cny=actual_cny,
        latency_ms=max(0, int(latency_ms)),
        error_code=error_code,
        external_call_started=external_call_started,
    )


def _collection(
    run_id: int,
    records: Sequence[ModelOpinionRecord],
) -> ModelOpinionCollection:
    frozen_records = tuple(records)
    successful_count = sum(row.status == "succeeded" for row in frozen_records)
    return ModelOpinionCollection(
        run_id=run_id,
        ready_for_judge=len(frozen_records) == 3 and successful_count == 3,
        successful_count=successful_count,
        records=frozen_records,
    )


def _generation_error_status(error_code: GenerationErrorCode) -> str:
    if error_code == GenerationErrorCode.TIMEOUT:
        return "timeout"
    if error_code == GenerationErrorCode.INVALID_JSON:
        return "invalid_json"
    if error_code == GenerationErrorCode.SCHEMA_VALIDATION_FAILED:
        return "schema_failed"
    return "failed"


def _sanitize_usage(value: Any) -> dict[str, int]:
    if not isinstance(value, Mapping):
        return {}
    sanitized: dict[str, int] = {}
    for key in _ALLOWED_USAGE_KEYS:
        item = value.get(key)
        if isinstance(item, bool) or not isinstance(item, int) or item < 0:
            continue
        sanitized[key] = item
    return sanitized


def _extract_actual_cny(value: Any) -> Decimal | None:
    if not isinstance(value, Mapping):
        return None
    for key in ("actual_cost_cny", "cost_cny"):
        if key not in value:
            continue
        try:
            return parse_cny_decimal(
                value[key],
                "0",
                field_name="provider actual cost",
            )
        except ValueError:
            return None
    return None


def _cny_to_units(value: Decimal | None) -> int | None:
    if value is None:
        return None
    return int(value * Decimal("10000"))


def _safe_identifier(value: Any, *, fallback: str, limit: int) -> str:
    candidate = str(value or "").strip()
    if not candidate or len(candidate) > limit or "\n" in candidate or "\r" in candidate:
        return fallback
    return candidate


def _required_identifier(value: Any, *, field_name: str, limit: int) -> str:
    candidate = str(value or "").strip()
    if (
        not candidate
        or candidate != value
        or len(candidate) > limit
        or "\n" in candidate
        or "\r" in candidate
    ):
        raise ValueError(f"{field_name} has an invalid identifier")
    return candidate


def _elapsed_ms(started: float) -> int:
    return max(0, int((time.monotonic() - started) * 1000))


def _reject_nonfinite_json_constant(value: str) -> None:
    raise ValueError(f"non-finite JSON constant is not allowed: {value}")
