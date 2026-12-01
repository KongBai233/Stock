# -*- coding: utf-8 -*-
"""Strict, provider-neutral contracts for Stock Desk model consensus."""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Mapping, Sequence
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from src.schemas.analysis_context_pack import AnalysisContextPack


_SHA256_PATTERN = re.compile(r"[0-9a-f]{64}")
_INVALID_POINTER_ESCAPE = re.compile(r"~(?:[^01]|$)")


class _StrictConsensusModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        strict=True,
        str_strip_whitespace=True,
    )

    def model_copy(
        self,
        *,
        update: Mapping[str, Any] | None = None,
        deep: bool = False,
    ) -> Self:
        """Keep validation intact when callers derive a changed contract."""

        values = self.model_dump(mode="python")
        if deep:
            values = copy.deepcopy(values)
        if update:
            values.update(update)
        return self.__class__.model_validate(values)


def _validate_hash(value: str) -> str:
    if _SHA256_PATTERN.fullmatch(value) is None:
        raise ValueError("evidence_pack_hash must be 64 lowercase hexadecimal characters")
    return value


def _require_nonblank_tuple(value: tuple[str, ...], *, field_name: str) -> tuple[str, ...]:
    if any(not item.strip() for item in value):
        raise ValueError(f"{field_name} entries must not be blank")
    return value


class ConsensusRequest(_StrictConsensusModel):
    evidence_pack_hash: str
    subject_market: Literal["cn", "hk"]
    subject_symbol: str = Field(min_length=1, max_length=32)
    analysis_mode: Literal["light", "close_deep", "event"]
    provider_ids: tuple[str, str, str]
    judge_provider_id: str = Field(min_length=1, max_length=128)
    trigger_event_key: str | None = Field(default=None, min_length=1, max_length=256)

    @field_validator("evidence_pack_hash")
    @classmethod
    def _hash_must_be_canonical(cls, value: str) -> str:
        return _validate_hash(value)

    @field_validator("provider_ids")
    @classmethod
    def _providers_must_be_distinct(
        cls,
        value: tuple[str, str, str],
    ) -> tuple[str, str, str]:
        _require_nonblank_tuple(value, field_name="provider_ids")
        if any(len(item) > 128 for item in value):
            raise ValueError("provider_ids entries must be at most 128 characters")
        if len({item.casefold() for item in value}) != 3:
            raise ValueError("the three opinion provider IDs must be distinct")
        return value

    @model_validator(mode="after")
    def _judge_must_be_independent(self) -> Self:
        provider_keys = {item.casefold() for item in self.provider_ids}
        if self.judge_provider_id.casefold() in provider_keys:
            raise ValueError("judge provider ID must be distinct from opinion providers")
        return self


class ModelOpinion(_StrictConsensusModel):
    stance: Literal["bullish", "neutral", "bearish", "avoid"]
    confidence: float = Field(ge=0, le=1, allow_inf_nan=False)
    horizon: Literal["intraday", "swing", "medium_term"]
    thesis: tuple[str, ...] = Field(min_length=1)
    evidence_refs: tuple[str, ...] = Field(min_length=1)
    risks: tuple[str, ...]
    invalidation_conditions: tuple[str, ...]
    next_checks: tuple[str, ...]

    @field_validator(
        "thesis",
        "evidence_refs",
        "risks",
        "invalidation_conditions",
        "next_checks",
    )
    @classmethod
    def _tuple_entries_must_not_be_blank(
        cls,
        value: tuple[str, ...],
        info,
    ) -> tuple[str, ...]:
        return _require_nonblank_tuple(value, field_name=info.field_name)

    @field_validator("evidence_refs")
    @classmethod
    def _evidence_refs_must_be_json_pointers(
        cls,
        value: tuple[str, ...],
    ) -> tuple[str, ...]:
        for pointer in value:
            if not pointer.startswith("/") or _INVALID_POINTER_ESCAPE.search(pointer):
                raise ValueError("evidence_refs entries must be JSON Pointer paths")
        return value

    def validate_evidence_refs(
        self,
        evidence: AnalysisContextPack | Mapping[str, Any] | str,
    ) -> Self:
        """Reject an opinion unless every cited JSON Pointer resolves."""

        if isinstance(evidence, AnalysisContextPack):
            document: Any = evidence.model_dump(mode="json")
        elif isinstance(evidence, str):
            try:
                document = json.loads(evidence)
            except json.JSONDecodeError as exc:
                raise ValueError("frozen evidence must be valid JSON") from exc
        elif isinstance(evidence, Mapping):
            document = evidence
        else:
            raise TypeError("evidence must be an AnalysisContextPack, mapping, or JSON text")

        for pointer in self.evidence_refs:
            try:
                _resolve_json_pointer(document, pointer)
            except (KeyError, IndexError, TypeError, ValueError) as exc:
                raise ValueError(f"evidence reference does not resolve: {pointer}") from exc
        return self


class ConsensusResult(_StrictConsensusModel):
    run_id: int = Field(gt=0)
    status: Literal["complete", "incomplete", "judge_failed", "blocked"]
    direction: Literal["bullish", "neutral", "bearish", "avoid"] | None
    confidence: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    agreement: tuple[str, ...]
    dissent: tuple[str, ...]
    strongest_dissent: str | None
    invalidation_conditions: tuple[str, ...]
    next_checks: tuple[str, ...]
    evidence_pack_hash: str

    @field_validator("evidence_pack_hash")
    @classmethod
    def _hash_must_be_canonical(cls, value: str) -> str:
        return _validate_hash(value)

    @field_validator(
        "agreement",
        "dissent",
        "invalidation_conditions",
        "next_checks",
    )
    @classmethod
    def _tuple_entries_must_not_be_blank(
        cls,
        value: tuple[str, ...],
        info,
    ) -> tuple[str, ...]:
        return _require_nonblank_tuple(value, field_name=info.field_name)

    @field_validator("strongest_dissent")
    @classmethod
    def _strongest_dissent_must_not_be_blank(cls, value: str | None) -> str | None:
        if value is not None and not value:
            raise ValueError("strongest_dissent must not be blank")
        return value

    @model_validator(mode="after")
    def _terminal_fields_must_match_status(self) -> Self:
        if self.status == "complete":
            if self.direction is None or self.confidence is None:
                raise ValueError("complete result requires direction and confidence")
        elif self.direction is not None or self.confidence is not None:
            raise ValueError("non-complete result must not expose direction or confidence")
        return self


def _resolve_json_pointer(document: Any, pointer: str) -> Any:
    current = document
    for raw_token in pointer.split("/")[1:]:
        token = raw_token.replace("~1", "/").replace("~0", "~")
        if isinstance(current, Mapping):
            if token not in current:
                raise KeyError(token)
            current = current[token]
            continue
        if isinstance(current, Sequence) and not isinstance(
            current,
            (str, bytes, bytearray),
        ):
            if not token.isdigit():
                raise ValueError(token)
            current = current[int(token)]
            continue
        raise TypeError("JSON Pointer traversed a scalar value")
    return current
