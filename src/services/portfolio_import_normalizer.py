# -*- coding: utf-8 -*-
"""Pure broker statement decoding and staging-row normalization."""

from __future__ import annotations

import hashlib
import io
import zipfile
from dataclasses import dataclass
from datetime import date
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from data_provider.base import canonical_stock_code


VALID_IMPORT_CURRENCIES = {"CNY", "HKD"}
VALID_IMPORT_MARKETS = {"cn", "hk"}
VALID_IMPORT_HK_CHANNELS = {"hk_connect", "direct_hk"}
IMPORT_EVENT_TYPE_ALIASES = {
    "trade": "trade",
    "交易": "trade",
    "证券交易": "trade",
    "cash": "cash",
    "资金": "cash",
    "资金流水": "cash",
    "corporate_action": "corporate_action",
    "公司行动": "corporate_action",
    "权益": "corporate_action",
    "fee": "fee",
    "费用": "fee",
    "tax": "fee",
    "税费": "fee",
}
IMPORT_KNOWN_COLUMNS = {
    "事件类型",
    "event_type",
    "发生日期",
    "成交日期",
    "成交时间",
    "日期",
    "trade_date",
    "证券代码",
    "股票代码",
    "代码",
    "symbol",
    "市场",
    "market",
    "业务名称",
    "买卖方向",
    "买卖标志",
    "交易方向",
    "操作",
    "side",
    "成交数量",
    "数量",
    "成交股数",
    "quantity",
    "成交均价",
    "成交价格",
    "价格",
    "成交价",
    "均价",
    "price",
    "手续费",
    "佣金",
    "交易费",
    "规费",
    "过户费",
    "fee",
    "印花税",
    "税费",
    "其他税费",
    "tax",
    "成交编号",
    "成交序号",
    "合同编号",
    "委托编号",
    "流水号",
    "trade_uid",
    "币种",
    "货币",
    "currency",
    "资金方向",
    "direction",
    "发生金额",
    "金额",
    "amount",
    "公司行动类型",
    "action_type",
    "每股分红",
    "cash_dividend_per_share",
    "拆分比例",
    "split_ratio",
    "港股通道",
    "hk_channel",
    "费用语义",
    "fee_semantics",
    "来源证据",
    "source_evidence",
    "备注",
    "note",
}


@dataclass(frozen=True)
class CsvParserSpec:
    """Column aliases for one broker's trade export."""

    broker: str
    aliases: Tuple[str, ...]
    display_name: str
    column_hints: Dict[str, Tuple[str, ...]]


DEFAULT_PARSER_SPECS: Tuple[CsvParserSpec, ...] = (
    CsvParserSpec(
        broker="huatai",
        aliases=(),
        display_name="华泰",
        column_hints={
            "trade_date": ("成交日期", "成交时间", "发生日期", "日期"),
            "symbol": ("证券代码", "股票代码", "代码"),
            "side": ("买卖标志", "买卖方向", "操作"),
            "quantity": ("成交数量", "数量", "成交股数"),
            "price": ("成交均价", "成交价格", "价格", "成交价", "均价"),
            "trade_uid": ("成交编号", "成交序号", "流水号"),
        },
    ),
    CsvParserSpec(
        broker="citic",
        aliases=("zhongxin",),
        display_name="中信",
        column_hints={
            "trade_date": ("发生日期", "成交日期", "日期"),
            "symbol": ("证券代码", "股票代码", "代码"),
            "side": ("买卖方向", "买卖标志", "业务名称"),
            "quantity": ("成交数量", "数量", "成交股数"),
            "price": ("成交价格", "成交均价", "价格", "成交价"),
            "trade_uid": ("合同编号", "成交编号", "委托编号"),
        },
    ),
    CsvParserSpec(
        broker="cmb",
        aliases=("zhaoshang", "cmbchina"),
        display_name="招商",
        column_hints={
            "trade_date": ("日期", "成交日期", "发生日期"),
            "symbol": ("证券代码", "股票代码", "代码"),
            "side": ("交易方向", "买卖方向", "买卖标志"),
            "quantity": ("成交股数", "成交数量", "数量"),
            "price": ("成交价", "成交价格", "成交均价", "均价"),
            "trade_uid": ("流水号", "成交编号", "成交序号"),
        },
    ),
)


def read_statement_frames(content: bytes) -> Optional[List[Tuple[str, pd.DataFrame]]]:
    if content.startswith(b"PK\x03\x04") and zipfile.is_zipfile(io.BytesIO(content)):
        try:
            sheets = pd.read_excel(
                io.BytesIO(content),
                sheet_name=None,
                dtype=str,
                keep_default_na=False,
            )
        except Exception:
            return None
        return [
            (str(sheet_name), frame.rename(columns=lambda value: str(value).strip()))
            for sheet_name, frame in sheets.items()
        ]

    if b"\x00" in content:
        return None
    decoded: Optional[str] = None
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            decoded = content.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if decoded is None or "\n" not in decoded:
        return None
    has_known_delimiter = any(delimiter in decoded for delimiter in (",", "\t", ";"))
    try:
        frame = pd.read_csv(
            io.StringIO(decoded),
            sep=None if has_known_delimiter else ",",
            engine="python" if has_known_delimiter else "c",
            dtype=str,
            keep_default_na=False,
        )
    except Exception:
        return None
    frame = frame.rename(columns=lambda value: str(value).strip())
    return [("csv", frame)]


def normalize_staging_row(
    *,
    row: Any,
    parser_spec: CsvParserSpec,
    broker: str,
    account_market: str,
    account_currency: str,
    source_line_number: int,
    source_sheet: str,
) -> Dict[str, Any]:
    source_columns = [str(column).strip() for column in row.index]
    parser_columns = {
        column
        for aliases in parser_spec.column_hints.values()
        for column in aliases
    }
    supported_columns = IMPORT_KNOWN_COLUMNS | parser_columns
    unsupported_columns = sorted(
        column
        for column in source_columns
        if column and column not in supported_columns and not column.startswith("Unnamed:")
    )
    if unsupported_columns:
        return review_staging_row(
            source_line_number=source_line_number,
            source_sheet=source_sheet,
            source_columns=source_columns,
            error=f"unsupported_columns:{','.join(unsupported_columns)}",
        )

    raw_event_type = pick(row, "事件类型", "event_type")
    event_kind = (
        "trade"
        if raw_event_type is None
        else IMPORT_EVENT_TYPE_ALIASES.get(str(raw_event_type).strip().lower())
    )
    if event_kind is None:
        return review_staging_row(
            source_line_number=source_line_number,
            source_sheet=source_sheet,
            source_columns=source_columns,
            error=f"unsupported_event_type:{str(raw_event_type).strip()}",
        )

    try:
        if event_kind == "trade":
            event_type, normalized, dedup_key = _normalize_staging_trade(
                row=row,
                parser_spec=parser_spec,
                broker=broker,
                account_market=account_market,
                account_currency=account_currency,
                source_line_number=source_line_number,
                source_sheet=source_sheet,
            )
        elif event_kind == "cash":
            event_type, normalized, dedup_key = _normalize_staging_cash(
                row=row,
                broker=broker,
                account_currency=account_currency,
                source_line_number=source_line_number,
                source_sheet=source_sheet,
            )
        elif event_kind == "corporate_action":
            event_type, normalized, dedup_key = _normalize_staging_corporate_action(
                row=row,
                broker=broker,
                account_market=account_market,
                account_currency=account_currency,
                source_line_number=source_line_number,
                source_sheet=source_sheet,
            )
        else:
            event_type, normalized, dedup_key = _normalize_staging_fee(
                row=row,
                broker=broker,
                account_currency=account_currency,
                source_line_number=source_line_number,
                source_sheet=source_sheet,
            )
    except ValueError as exc:
        return review_staging_row(
            source_line_number=source_line_number,
            source_sheet=source_sheet,
            source_columns=source_columns,
            error=str(exc),
        )

    return {
        "source_line_number": source_line_number,
        "event_type": event_type,
        "normalized": normalized,
        "dedup_key": dedup_key,
        "validation_status": "accepted",
        "validation_error": None,
    }


def review_staging_row(
    *,
    source_line_number: int,
    source_sheet: str,
    source_columns: List[str],
    error: str,
) -> Dict[str, Any]:
    return {
        "source_line_number": source_line_number,
        "event_type": None,
        "normalized": {
            "source_sheet": source_sheet,
            "source_columns": source_columns,
        },
        "dedup_key": None,
        "validation_status": "needs_review",
        "validation_error": error,
    }


def _normalize_staging_trade(
    *,
    row: Any,
    parser_spec: CsvParserSpec,
    broker: str,
    account_market: str,
    account_currency: str,
    source_line_number: int,
    source_sheet: str,
) -> Tuple[str, Dict[str, Any], str]:
    normalized = normalize_trade_row(row=row, parser_spec=parser_spec)
    if normalized is None:
        raise ValueError("invalid_trade_fields")
    if float(normalized.get("fee", 0.0)) < 0 or float(normalized.get("tax", 0.0)) < 0:
        raise ValueError("unsupported_fee_semantics:negative_trade_charge")
    market = str(pick(row, "市场", "market") or account_market).strip().lower()
    if market not in VALID_IMPORT_MARKETS:
        raise ValueError(f"unsupported_market:{market}")
    currency = str(
        pick(row, "币种", "货币", "currency")
        or ("HKD" if market == "hk" else account_currency)
    ).strip().upper()
    if currency not in VALID_IMPORT_CURRENCIES:
        raise ValueError(f"unsupported_currency:{currency}")
    _validate_staging_hk_channel(row=row, market=market)

    trade_timestamp = pick(row, "成交时间")
    normalized.update(
        {
            "trade_date": normalized["trade_date"].isoformat(),
            "market": market,
            "currency": currency,
            "broker": broker,
            "trade_timestamp": (str(trade_timestamp).strip() if trade_timestamp else None),
            "note": f"import:{broker}; source={source_sheet}:{source_line_number}",
        }
    )
    normalized["dedup_hash"] = build_dedup_hash(normalized)
    return "trade", normalized, normalized["dedup_hash"]


def _normalize_staging_cash(
    *,
    row: Any,
    broker: str,
    account_currency: str,
    source_line_number: int,
    source_sheet: str,
) -> Tuple[str, Dict[str, Any], Optional[str]]:
    event_date = parse_date(pick(row, "发生日期", "日期", "event_date"))
    if event_date is None:
        raise ValueError("invalid_cash_date")
    direction_raw = str(pick(row, "资金方向", "direction") or "").strip().lower()
    direction = {
        "in": "in",
        "入": "in",
        "转入": "in",
        "银证转入": "in",
        "deposit": "in",
        "out": "out",
        "出": "out",
        "转出": "out",
        "银证转出": "out",
        "withdrawal": "out",
    }.get(direction_raw)
    if direction is None:
        raise ValueError(f"unsupported_cash_direction:{direction_raw}")
    amount = parse_float(pick(row, "发生金额", "金额", "amount"))
    if amount is None or amount <= 0:
        raise ValueError("invalid_cash_amount")
    currency = str(pick(row, "币种", "货币", "currency") or account_currency).strip().upper()
    if currency not in VALID_IMPORT_CURRENCIES:
        raise ValueError(f"unsupported_currency:{currency}")
    evidence = pick(row, "来源证据", "source_evidence", "备注", "note")
    note = f"import:{broker}; source={source_sheet}:{source_line_number}"
    if evidence:
        note += f"; evidence={str(evidence).strip()}"
    return (
        "cash",
        {
            "event_date": event_date.isoformat(),
            "direction": direction,
            "amount": float(amount),
            "currency": currency,
            "note": note,
        },
        None,
    )


def _normalize_staging_corporate_action(
    *,
    row: Any,
    broker: str,
    account_market: str,
    account_currency: str,
    source_line_number: int,
    source_sheet: str,
) -> Tuple[str, Dict[str, Any], Optional[str]]:
    effective_date = parse_date(pick(row, "发生日期", "日期", "effective_date"))
    symbol = canonical_stock_code(
        str(pick(row, "证券代码", "股票代码", "代码", "symbol") or "").strip()
    )
    if effective_date is None or not symbol:
        raise ValueError("invalid_corporate_action_identity")
    market = str(pick(row, "市场", "market") or account_market).strip().lower()
    if market not in VALID_IMPORT_MARKETS:
        raise ValueError(f"unsupported_market:{market}")
    currency = str(
        pick(row, "币种", "货币", "currency")
        or ("HKD" if market == "hk" else account_currency)
    ).strip().upper()
    if currency not in VALID_IMPORT_CURRENCIES:
        raise ValueError(f"unsupported_currency:{currency}")
    _validate_staging_hk_channel(row=row, market=market)
    raw_action = str(pick(row, "公司行动类型", "action_type") or "").strip().lower()
    action_type = {
        "cash_dividend": "cash_dividend",
        "现金分红": "cash_dividend",
        "分红": "cash_dividend",
        "split_adjustment": "split_adjustment",
        "拆分": "split_adjustment",
        "送转": "split_adjustment",
    }.get(raw_action)
    if action_type is None:
        raise ValueError(f"unsupported_corporate_action:{raw_action}")
    cash_dividend = parse_float(pick(row, "每股分红", "cash_dividend_per_share"))
    split_ratio = parse_float(pick(row, "拆分比例", "split_ratio"))
    if action_type == "cash_dividend" and (cash_dividend is None or cash_dividend < 0):
        raise ValueError("invalid_cash_dividend")
    if action_type == "split_adjustment" and (split_ratio is None or split_ratio <= 0):
        raise ValueError("invalid_split_ratio")
    evidence = pick(row, "来源证据", "source_evidence", "备注", "note")
    note = f"import:{broker}; source={source_sheet}:{source_line_number}"
    if evidence:
        note += f"; evidence={str(evidence).strip()}"
    return (
        "corporate_action",
        {
            "symbol": symbol,
            "market": market,
            "currency": currency,
            "effective_date": effective_date.isoformat(),
            "action_type": action_type,
            "cash_dividend_per_share": cash_dividend,
            "split_ratio": split_ratio,
            "note": note,
        },
        None,
    )


def _normalize_staging_fee(
    *,
    row: Any,
    broker: str,
    account_currency: str,
    source_line_number: int,
    source_sheet: str,
) -> Tuple[str, Dict[str, Any], Optional[str]]:
    semantics = str(pick(row, "费用语义", "fee_semantics") or "").strip().lower()
    if semantics not in {"cash_out", "fee_cash_out", "tax_cash_out", "现金支出"}:
        raise ValueError(f"unsupported_fee_semantics:{semantics}")
    evidence = str(pick(row, "来源证据", "source_evidence", "备注", "note") or "").strip()
    if not evidence:
        raise ValueError("missing_fee_source_evidence")
    event_date = parse_date(pick(row, "发生日期", "日期", "event_date"))
    amount = parse_float(pick(row, "发生金额", "金额", "amount"))
    if event_date is None or amount is None or amount <= 0:
        raise ValueError("invalid_fee_cash_out")
    currency = str(pick(row, "币种", "货币", "currency") or account_currency).strip().upper()
    if currency not in VALID_IMPORT_CURRENCIES:
        raise ValueError(f"unsupported_currency:{currency}")
    return (
        "cash",
        {
            "event_date": event_date.isoformat(),
            "direction": "out",
            "amount": float(amount),
            "currency": currency,
            "note": (
                f"import:{broker}; standalone_fee_cash_out; "
                f"source={source_sheet}:{source_line_number}; evidence={evidence}"
            ),
        },
        None,
    )


def _validate_staging_hk_channel(*, row: Any, market: str) -> None:
    if market != "hk":
        return
    channel = str(pick(row, "港股通道", "hk_channel") or "unknown").strip().lower()
    if channel not in VALID_IMPORT_HK_CHANNELS:
        raise ValueError(f"unsupported_hk_channel:{channel}")


def normalize_trade_row(*, row: Any, parser_spec: CsvParserSpec) -> Optional[Dict[str, Any]]:
    broker_hints = parser_spec.column_hints
    trade_date_obj = parse_date(
        pick(
            row,
            *(broker_hints.get("trade_date") or ()),
            "成交日期",
            "发生日期",
            "日期",
            "成交时间",
        )
    )
    if trade_date_obj is None:
        return None
    symbol = canonical_stock_code(
        str(
            pick(
                row,
                *(broker_hints.get("symbol") or ()),
                "证券代码",
                "股票代码",
                "代码",
            )
            or ""
        ).strip()
    )
    if not symbol:
        return None
    side = normalize_side(
        pick(
            row,
            *(broker_hints.get("side") or ()),
            "买卖标志",
            "买卖方向",
            "交易方向",
            "业务名称",
            "操作",
        )
    )
    if side is None:
        return None
    quantity = parse_float(
        pick(row, *(broker_hints.get("quantity") or ()), "成交数量", "数量", "成交股数")
    )
    price = parse_float(
        pick(
            row,
            *(broker_hints.get("price") or ()),
            "成交均价",
            "成交价格",
            "价格",
            "成交价",
            "均价",
        )
    )
    if quantity is None or quantity <= 0 or price is None or price <= 0:
        return None
    fee = sum(
        value
        for value in (parse_float(pick(row, column)) for column in ("手续费", "佣金", "交易费", "规费", "过户费"))
        if value is not None
    )
    tax = sum(
        value
        for value in (parse_float(pick(row, column)) for column in ("印花税", "税费", "其他税费"))
        if value is not None
    )
    trade_uid = pick(
        row,
        *(broker_hints.get("trade_uid") or ()),
        "成交编号",
        "成交序号",
        "合同编号",
        "委托编号",
        "流水号",
    )
    currency = pick(row, "币种", "货币")
    return {
        "trade_date": trade_date_obj,
        "symbol": symbol,
        "side": side,
        "quantity": float(quantity),
        "price": float(price),
        "fee": float(fee),
        "tax": float(tax),
        "trade_uid": (str(trade_uid).strip() if trade_uid is not None else None) or None,
        "currency": (str(currency).strip().upper() if currency is not None else None) or None,
    }


def pick(row: Any, *candidates: str) -> Any:
    for name in candidates:
        if name in row.index:
            value = row.get(name)
            if value is not None and str(value).strip() != "" and str(value).strip().lower() != "nan":
                return value
    return None


def parse_float(value: Any) -> Optional[float]:
    if value is None:
        return None
    text = str(value).strip().replace(",", "")
    if not text or text.lower() == "nan":
        return None
    try:
        return float(text)
    except ValueError:
        return None


def parse_date(value: Any) -> Optional[date]:
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.lower() == "nan":
        return None
    parsed = pd.to_datetime(text, errors="coerce")
    if pd.isna(parsed):
        return None
    return parsed.date()


def normalize_side(value: Any) -> Optional[str]:
    text = str(value or "").strip().lower()
    if not text:
        return None
    compact = text.replace(" ", "")
    if compact in {"buy", "b", "买", "买入", "证券买入", "普通买入"}:
        return "buy"
    if compact in {"sell", "s", "卖", "卖出", "证券卖出", "普通卖出"}:
        return "sell"
    if "买入" in compact or compact.startswith("买"):
        return "buy"
    if "卖出" in compact or compact.startswith("卖"):
        return "sell"
    return None


def build_dedup_hash(record: Dict[str, Any]) -> str:
    payload = "|".join(
        [
            str(record.get("broker") or "").strip().lower(),
            str(record.get("trade_uid") or "").strip(),
            str(record.get("trade_date") or ""),
            str(record.get("trade_timestamp") or ""),
            str(record.get("symbol") or ""),
            str(record.get("market") or "").strip().lower(),
            str(record.get("side") or ""),
            f"{float(record.get('quantity', 0.0)):.8f}",
            f"{float(record.get('price', 0.0)):.8f}",
            f"{float(record.get('fee', 0.0)):.8f}",
            f"{float(record.get('tax', 0.0)):.8f}",
            str(record.get("currency") or ""),
        ]
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
