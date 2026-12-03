"""Optional Sequoia-X CSV intake on the screening page."""

from datetime import date, datetime
from typing import Literal

from fastapi import APIRouter, Depends, File, Query, UploadFile
from pydantic import BaseModel, ConfigDict, StrictBool
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from api.deps import get_db
from api.v1.errors import api_error
from src.services.sequoia_candidates import MARKET_TIMEZONE, MAX_FILE_BYTES, candidate_review, parse_candidates, save_candidates
from src.storage import SequoiaCandidate

router = APIRouter()


class CandidateItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    run_date: date
    code: str
    name: str
    strategy: str
    score: float | None
    reason: str
    source: str
    ignored: bool


class CandidateList(BaseModel):
    items: list[CandidateItem]
    has_more: bool


class CandidateImport(BaseModel):
    imported: int
    duplicates: int


class CandidateUpdate(BaseModel):
    ignored: StrictBool


class HorizonReview(BaseModel):
    days: int
    target_date: date | None
    return_pct: float | None
    pending_reason: str | None


class CandidateReview(BaseModel):
    anchor_date: date | None
    outcomes: list[HorizonReview]


@router.get("/candidates", response_model=CandidateList)
def list_candidates(
    status: Literal["active", "ignored"] = "active",
    offset: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=50),
    db: Session = Depends(get_db),
):
    rows = list(db.scalars(
        select(SequoiaCandidate).where(SequoiaCandidate.ignored.is_(status == "ignored"))
        .order_by(SequoiaCandidate.run_date.desc(), SequoiaCandidate.score.desc(), SequoiaCandidate.id.desc())
        .offset(offset).limit(limit + 1)
    ))
    return {"items": rows[:limit], "has_more": len(rows) > limit}


@router.post("/candidates/import", response_model=CandidateImport)
def import_candidates(file: UploadFile = File(...), db: Session = Depends(get_db)):
    if not (file.filename or "").lower().endswith(".csv"):
        raise api_error(422, "sequoia_csv_extension", "请选择 Sequoia-X 导出的 CSV 文件。")
    if file.size is not None and file.size > MAX_FILE_BYTES:
        raise api_error(413, "sequoia_csv_size", "CSV 文件不得超过 2 MB。")
    data = file.file.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        raise api_error(413, "sequoia_csv_size", "CSV 文件不得超过 2 MB。")
    try:
        rows = parse_candidates(data, today=datetime.now(MARKET_TIMEZONE).date())
    except ValueError as error:
        raise api_error(422, "sequoia_csv_invalid", str(error)) from error
    count = save_candidates(db, rows)
    return {"imported": count, "duplicates": len(rows) - count}


def _find_candidate(db: Session, candidate_id: int) -> SequoiaCandidate:
    row = db.get(SequoiaCandidate, candidate_id)
    if row is None:
        raise api_error(404, "sequoia_candidate_not_found", "候选记录不存在。")
    return row


@router.patch("/candidates/{candidate_id}", response_model=CandidateItem)
def update_candidate(candidate_id: int, body: CandidateUpdate, db: Session = Depends(get_db)):
    result = db.execute(update(SequoiaCandidate).where(SequoiaCandidate.id == candidate_id).values(ignored=body.ignored))
    if not result.rowcount:
        raise api_error(404, "sequoia_candidate_not_found", "候选记录不存在。")
    db.commit()
    return _find_candidate(db, candidate_id)


@router.get("/candidates/{candidate_id}/review", response_model=CandidateReview)
def review_candidate(candidate_id: int, db: Session = Depends(get_db)):
    row = _find_candidate(db, candidate_id)
    return candidate_review(db, row, now=datetime.now(MARKET_TIMEZONE))
