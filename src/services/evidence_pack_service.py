# -*- coding: utf-8 -*-
"""Canonical immutable persistence for AnalysisContextPack evidence."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
import re
from typing import Any

from sqlalchemy import select

from src.schemas.analysis_context_pack import AnalysisContextPack
from src.storage import AnalysisEvidencePackRecord, DatabaseManager
from src.utils.sanitize import redact_sensitive_mapping


_FORBIDDEN_EVIDENCE_KEYS = {
    "credentials",
    "messages",
    "model_credentials",
    "prompt",
    "prompts",
    "provider_response",
    "raw_provider_response",
    "raw_response",
    "request_headers",
    "response_headers",
    "system_prompt",
    "user_prompt",
}
_SENSITIVE_PROBE = object()


@dataclass(frozen=True)
class FrozenEvidencePack:
    record_id: int
    sha256: str
    canonical_json: str
    pack: AnalysisContextPack


class EvidencePackService:
    """Freeze one schema-valid pack and return only the persisted snapshot."""

    def __init__(self, db_manager: DatabaseManager | None = None) -> None:
        self.db = db_manager or DatabaseManager.get_instance()

    def freeze(
        self,
        pack: AnalysisContextPack,
        *,
        monitor_run_id: int | None = None,
    ) -> FrozenEvidencePack:
        if not isinstance(pack, AnalysisContextPack):
            raise TypeError("pack must be an AnalysisContextPack")
        market = str(pack.subject.market or "").strip().lower()
        symbol = str(pack.subject.code or "").strip()
        if market not in {"cn", "hk"}:
            raise ValueError("evidence subject market must be cn or hk")
        if not symbol:
            raise ValueError("evidence subject symbol is required")
        as_of = _as_utc(pack.created_at, field_name="pack.created_at")
        canonical_json, sha256 = _canonicalize(pack)
        quality_status = pack.data_quality.level or "unknown"

        def _insert(session):
            existing = session.execute(
                select(AnalysisEvidencePackRecord).where(
                    AnalysisEvidencePackRecord.sha256 == sha256,
                )
            ).scalar_one_or_none()
            if existing is not None:
                if existing.canonical_payload != canonical_json:
                    raise RuntimeError("evidence SHA-256 collision detected")
                return existing.id

            row = AnalysisEvidencePackRecord(
                sha256=sha256,
                schema_version=pack.pack_version,
                subject_market=market,
                subject_symbol=symbol,
                as_of=as_of,
                canonical_payload=canonical_json,
                quality_status=quality_status,
                source_monitor_run_id=monitor_run_id,
                created_at=datetime.now(timezone.utc),
            )
            session.add(row)
            session.flush()
            return row.id

        self.db._run_write_transaction("freeze analysis evidence pack", _insert)
        return self.get(sha256)

    def get(self, sha256: str) -> FrozenEvidencePack:
        normalized_hash = str(sha256 or "").strip().lower()
        if not re.fullmatch(r"[0-9a-f]{64}", normalized_hash):
            raise ValueError("evidence pack hash must be 64 lowercase hexadecimal characters")
        with self.db.get_session() as session:
            row = session.execute(
                select(AnalysisEvidencePackRecord).where(
                    AnalysisEvidencePackRecord.sha256 == normalized_hash,
                )
            ).scalar_one_or_none()
            if row is None:
                raise KeyError(f"evidence pack not found: {normalized_hash}")
            values = {
                "record_id": row.id,
                "sha256": row.sha256,
                "schema_version": row.schema_version,
                "subject_market": row.subject_market,
                "subject_symbol": row.subject_symbol,
                "as_of": row.as_of,
                "canonical_json": row.canonical_payload,
                "quality_status": row.quality_status,
            }

        try:
            pack = AnalysisContextPack.model_validate_json(values["canonical_json"])
        except Exception as exc:
            raise RuntimeError("stored evidence pack no longer matches its schema") from exc
        canonical_json, calculated_hash = _canonicalize(pack)
        if canonical_json != values["canonical_json"] or calculated_hash != values["sha256"]:
            raise RuntimeError("stored evidence pack canonical payload is corrupted")
        if values["schema_version"] != pack.pack_version:
            raise RuntimeError("stored evidence pack schema version is inconsistent")
        if values["subject_market"] != str(pack.subject.market or "").strip().lower():
            raise RuntimeError("stored evidence pack market is inconsistent")
        if values["subject_symbol"] != str(pack.subject.code or "").strip():
            raise RuntimeError("stored evidence pack symbol is inconsistent")
        if values["as_of"] != _as_utc(pack.created_at, field_name="pack.created_at"):
            raise RuntimeError("stored evidence pack as-of timestamp is inconsistent")
        if values["quality_status"] != (pack.data_quality.level or "unknown"):
            raise RuntimeError("stored evidence pack quality status is inconsistent")
        return FrozenEvidencePack(
            record_id=values["record_id"],
            sha256=values["sha256"],
            canonical_json=values["canonical_json"],
            pack=pack,
        )


def _canonicalize(pack: AnalysisContextPack) -> tuple[str, str]:
    _require_finite_numbers(pack.model_dump(mode="python"))
    payload = pack.model_dump(mode="json")
    forbidden_path = _find_forbidden_key(payload)
    if forbidden_path is not None:
        raise ValueError(f"forbidden evidence key at {forbidden_path}")
    try:
        canonical_json = json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise ValueError("evidence pack must contain finite JSON values") from exc
    encoded = canonical_json.encode("utf-8")
    return canonical_json, hashlib.sha256(encoded).hexdigest()


def _require_finite_numbers(value: Any) -> None:
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("evidence pack must contain finite JSON values")
        return
    if isinstance(value, Mapping):
        for child in value.values():
            _require_finite_numbers(child)
        return
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        for child in value:
            _require_finite_numbers(child)


def _find_forbidden_key(value: Any, path: str = "") -> str | None:
    if isinstance(value, Mapping):
        for key, child in value.items():
            key_text = str(key)
            child_path = f"{path}/{_escape_json_pointer(key_text)}"
            normalized_key = _normalize_key(key_text)
            if (
                _is_sensitive_key(key_text)
                or normalized_key in _FORBIDDEN_EVIDENCE_KEYS
                or normalized_key == "headers"
                or normalized_key.endswith("_headers")
                or normalized_key.endswith("_prompt")
                or normalized_key.endswith("_prompts")
            ):
                return child_path
            nested = _find_forbidden_key(child, child_path)
            if nested is not None:
                return nested
        return None
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        for index, child in enumerate(value):
            nested = _find_forbidden_key(child, f"{path}/{index}")
            if nested is not None:
                return nested
    return None


def _is_sensitive_key(key: str) -> bool:
    probe = redact_sensitive_mapping({key: _SENSITIVE_PROBE})
    return probe[key] is not _SENSITIVE_PROBE


def _normalize_key(key: str) -> str:
    split_camel = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", key)
    return re.sub(r"[^a-z0-9]+", "_", split_camel.lower()).strip("_")


def _escape_json_pointer(value: str) -> str:
    return value.replace("~", "~0").replace("/", "~1")


def _as_utc(value: datetime, *, field_name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware")
    return value.astimezone(timezone.utc)
