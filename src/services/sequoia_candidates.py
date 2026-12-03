"""Import Sequoia-X candidates and evaluate them against stored daily bars."""

from __future__ import annotations

import csv
import io
import math
import re
from datetime import date, datetime, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from data_provider.base import normalize_stock_code
from src.core.backtest_engine import BacktestEngine, EvaluationConfig
from src.services.market_monitor_schedule import CalendarAdapter, ExchangeCalendarAdapter
from src.storage import SequoiaCandidate, StockDaily

MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_ROWS = 2000
HORIZONS = (1, 3, 5)
MARKET_TIMEZONE = ZoneInfo("Asia/Shanghai")

HEADERS = {
    "run_date": ("run_date", "date", "trade_date", "日期"),
    "code": ("symbol", "code", "ts_code", "代码", "股票代码"),
    "name": ("name", "stock_name", "名称", "股票名称"),
    "market": ("market", "市场"),
    "strategy": ("strategy", "signal", "策略", "策略名"),
    "score": ("score", "rank_score", "strength", "评分"),
    "reason": ("reason", "detail", "理由", "说明", "备注"),
    "source": ("source", "来源"),
}


def parse_candidates(data: bytes, *, today: date) -> list[dict]:
    try:
        content = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            content = data.decode("gb18030")
        except UnicodeDecodeError as error:
            raise ValueError("CSV 编码无法识别，请使用 UTF-8 或 GB18030。") from error

    reader = csv.reader(io.StringIO(content, newline=""), strict=True)
    try:
        headings = [item.strip().casefold() for item in next(reader, [])]
        if len(set(headings)) != len(headings) or any(not heading for heading in headings):
            raise ValueError("CSV 表头包含重复或空列。")
        fields = {
            name: next((alias for alias in aliases if alias in headings), "")
            for name, aliases in HEADERS.items()
        }
        if not all(fields[name] for name in ("run_date", "code", "strategy")):
            raise ValueError("CSV 必须包含日期、股票代码和策略三列。")

        candidates = []
        for values in reader:
            if not any(value.strip() for value in values):
                continue
            if len(candidates) >= MAX_ROWS:
                raise ValueError(f"CSV 最多导入 {MAX_ROWS} 条候选。")
            try:
                if len(values) != len(headings):
                    raise ValueError("列数与表头不一致")
                raw = dict(zip(headings, values))
                candidate = {name: raw.get(column, "").strip() for name, column in fields.items()}
                candidates.append(_validate_candidate(candidate, today))
            except ValueError as error:
                raise ValueError(f"CSV 第 {reader.line_num} 行：{error}。") from error
    except csv.Error as error:
        raise ValueError(f"CSV 第 {reader.line_num} 行格式无效。") from error
    if not candidates:
        raise ValueError("CSV 没有可导入的候选。")
    return candidates


def _validate_candidate(raw: dict[str, str], today: date) -> dict:
    if re.fullmatch(r"(?:[0-9]{4}-[0-9]{2}-[0-9]{2}|[0-9]{8})", raw["run_date"]) is None:
        raise ValueError("日期应为 YYYY-MM-DD 或 YYYYMMDD")
    date_text = raw["run_date"]
    if len(date_text) == 8:
        date_text = f"{date_text[:4]}-{date_text[4:6]}-{date_text[6:]}"
    try:
        run_date = date.fromisoformat(date_text)
    except ValueError as error:
        raise ValueError("日期无效") from error
    if run_date > today:
        raise ValueError("候选日期不能晚于今天")
    if raw["market"].casefold().replace(" ", "") not in {"", "cn", "a股"}:
        raise ValueError("目前只支持 A 股候选")
    code = normalize_stock_code(raw["code"])
    if re.fullmatch(r"[0-9]{1,6}", code) is None:
        raise ValueError("股票代码无效")
    code = code.zfill(6)
    if not raw["strategy"]:
        raise ValueError("策略不能为空")
    for name, label, limit in (
        ("strategy", "策略", 80), ("name", "名称", 80), ("source", "来源", 80), ("reason", "理由", 1000),
    ):
        if len(raw[name]) > limit:
            raise ValueError(f"{label}最多 {limit} 个字符")
    try:
        score = float(raw["score"]) if raw["score"] else None
    except ValueError as error:
        raise ValueError("评分应为有限数值") from error
    if score is not None and not math.isfinite(score):
        raise ValueError("评分应为有限数值")
    return {
        "run_date": run_date, "code": code, "strategy": raw["strategy"],
        "name": raw["name"] or code, "score": score, "reason": raw["reason"],
        "source": raw["source"] or "sequoia_x_csv", "ignored": False,
    }


def save_candidates(db: Session, candidates: list[dict]) -> int:
    statement = insert(SequoiaCandidate).on_conflict_do_nothing(index_elements=["run_date", "code", "strategy"])
    # Chunk within SQLite's portable bound on parameters, with one commit per file.
    inserted = 0
    for offset in range(0, len(candidates), 100):
        result = db.execute(statement.values(candidates[offset:offset + 100]))
        inserted += result.rowcount
    db.commit()
    return inserted


@lru_cache(maxsize=1)
def _calendar() -> CalendarAdapter:
    return ExchangeCalendarAdapter()


def candidate_review(db: Session, candidate: SequoiaCandidate, *, now: datetime) -> dict:
    try:
        calendar = _calendar()
        anchor = calendar.session_for_date("cn", candidate.run_date) or calendar.previous_session("cn", candidate.run_date)
        sessions = []
        for offset in range(1, 41):
            session = calendar.session_for_date("cn", candidate.run_date + timedelta(days=offset))
            if session:
                sessions.append(session)
            if len(sessions) == HORIZONS[-1]:
                break
    except (ImportError, ValueError, KeyError):
        anchor, sessions = None, []

    completed = [session.session_date for session in sessions if session.closes_at <= now]
    bars = {}
    if anchor and anchor.closes_at <= now:
        bars = {
            bar.date: bar for bar in db.scalars(select(StockDaily).where(
                StockDaily.code == candidate.code,
                StockDaily.date.in_([anchor.session_date, *completed]),
            ))
        }
    start = bars.get(anchor.session_date) if anchor else None
    outcomes = []
    for days in HORIZONS:
        target = sessions[days - 1].session_date if len(sessions) >= days else None
        forward = [bars[day] for day in completed[:days] if day in bars]
        reason = None
        value = None
        if anchor is None or target is None:
            reason = "calendar_unavailable"
        elif len(completed) < days:
            reason = "window_not_closed"
        elif start is None or not _valid_close(start.close):
            reason = "missing_anchor"
        elif len(forward) < days or any(not _valid_close(bar.close) for bar in forward):
            reason = "missing_daily_bars"
        elif any((bar.data_source or "") != (start.data_source or "") for bar in forward):
            reason = "mixed_daily_sources"
        else:
            result = BacktestEngine.evaluate_decision_signal(
                direction_expected="up", anchor_date=anchor.session_date, start_price=start.close,
                forward_bars=forward, config=EvaluationConfig(eval_window_days=days),
            )
            value = result.get("stock_return_pct")
            if value is None or not math.isfinite(value):
                value, reason = None, "missing_daily_bars"
        outcomes.append({"days": days, "target_date": target, "return_pct": value, "pending_reason": reason})
    return {"anchor_date": anchor.session_date if anchor else None, "outcomes": outcomes}


def _valid_close(value: float | None) -> bool:
    return value is not None and math.isfinite(value) and value > 0
