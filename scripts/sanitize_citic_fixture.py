# -*- coding: utf-8 -*-
"""Sanitize a user-selected CITIC export locally without printing source data."""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import secrets
import shutil
import zipfile
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Dict

from openpyxl import load_workbook


IDENTIFIER_HEADERS = {
    "资金账号",
    "资金帐号",
    "证券账号",
    "证券帐号",
    "股东账号",
    "股东帐号",
    "客户号",
    "客户编号",
    "姓名",
    "客户姓名",
    "证券代码",
    "股票代码",
    "合同编号",
    "成交编号",
    "委托编号",
    "订单编号",
    "流水号",
    "account",
    "account_id",
    "account_number",
    "name",
    "customer_name",
    "symbol",
    "security_code",
    "order_id",
    "trade_uid",
}
NUMERIC_HEADER_TOKENS = {
    "金额",
    "数量",
    "价格",
    "均价",
    "费用",
    "手续费",
    "佣金",
    "税",
    "成本",
    "余额",
    "市值",
    "盈亏",
    "比例",
    "amount",
    "quantity",
    "price",
    "fee",
    "tax",
    "cost",
    "balance",
    "value",
    "ratio",
}
CATEGORY_HEADER_TOKENS = {
    "日期",
    "时间",
    "业务",
    "事件",
    "类型",
    "方向",
    "标志",
    "市场",
    "币种",
    "货币",
    "通道",
    "语义",
    "date",
    "time",
    "event",
    "type",
    "side",
    "direction",
    "market",
    "currency",
    "channel",
    "semantics",
}


def _header_text(value: Any) -> str:
    return str(value or "").strip()


def _stable_digest(header: str, value: Any, *, salt: bytes = b"") -> str:
    payload = salt + b"|" + f"{header}|{value}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest().upper()


def _looks_numeric_header(header: str) -> bool:
    normalized = header.strip().lower()
    return any(token in normalized for token in NUMERIC_HEADER_TOKENS)


def _is_category_header(header: str) -> bool:
    normalized = header.strip().lower()
    return any(token in normalized for token in CATEGORY_HEADER_TOKENS)


def _sanitize_identifier(header: str, value: Any, *, salt: bytes) -> Any:
    text = str(value)
    digest = _stable_digest(header, text, salt=salt)
    if text.isdigit():
        digits = "".join(str(int(char, 16) % 10) for char in digest)
        sanitized = digits[: len(text)].ljust(len(text), "0")
        if sanitized == text:
            sanitized = sanitized[:-1] + str((int(sanitized[-1]) + 1) % 10)
        if isinstance(value, int) and not isinstance(value, bool):
            return int(sanitized)
        if isinstance(value, float):
            return float(sanitized)
        return sanitized
    sanitized = f"SYN-{digest[:12]}"
    return sanitized if sanitized != text else f"SYN-{digest[12:24]}"


def _sanitize_numeric_text(value: str) -> str:
    stripped = value.strip()
    compact = stripped.replace(",", "")
    try:
        number = Decimal(compact)
    except InvalidOperation:
        return value
    offset = Decimal("7.13") if number >= 0 else Decimal("-7.13")
    sanitized = (number * Decimal("0.73")) + offset
    if "." not in compact:
        result = str(int(sanitized))
        return str(int(result) + 1) if result == compact else result
    decimals = len(compact.rsplit(".", 1)[1])
    quantizer = Decimal(1).scaleb(-decimals)
    result = format(sanitized.quantize(quantizer), f".{decimals}f")
    if result == compact:
        result = format((Decimal(result) + quantizer).quantize(quantizer), f".{decimals}f")
    return result


def _sanitize_value(header: str, value: Any, *, salt: bytes = b"") -> Any:
    if value is None or value == "":
        return value
    normalized_header = header.strip().lower()
    if header in IDENTIFIER_HEADERS or normalized_header in IDENTIFIER_HEADERS:
        return _sanitize_identifier(header, value, salt=salt)
    if _looks_numeric_header(header):
        if isinstance(value, bool):
            return value
        if isinstance(value, int):
            sanitized_int = int(value * 0.73) + (7 if value >= 0 else -7)
            return sanitized_int + 1 if sanitized_int == value else sanitized_int
        if isinstance(value, float):
            sanitized_float = float(
                round(value * 0.73 + (7.13 if value >= 0 else -7.13), 6)
            )
            return sanitized_float + 0.01 if sanitized_float == value else sanitized_float
        return _sanitize_numeric_text(str(value))
    if _is_category_header(header):
        return value
    return f"TEXT-{_stable_digest(header, value, salt=salt)[:12]}"


def _detect_csv_encoding(content: bytes) -> str:
    if content.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    try:
        content.decode("utf-8")
        return "utf-8"
    except UnicodeDecodeError:
        content.decode("gb18030")
        return "gb18030"


def _sanitize_csv(source: Path, destination: Path, *, salt: bytes) -> Dict[str, Any]:
    content = source.read_bytes()
    encoding = _detect_csv_encoding(content)
    text = content.decode(encoding)
    newline = "\r\n" if "\r\n" in text else "\n"
    try:
        dialect = csv.Sniffer().sniff(text[:8192], delimiters=",\t;")
        delimiter = dialect.delimiter
    except csv.Error:
        delimiter = ","
    rows = list(csv.reader(io.StringIO(text), delimiter=delimiter))
    if not rows:
        raise ValueError("source CSV is empty")
    headers = rows[0]
    sanitized_rows = [headers]
    for row in rows[1:]:
        padded = row + [""] * max(0, len(headers) - len(row))
        sanitized_rows.append(
            [
                _sanitize_value(_header_text(headers[index]), value, salt=salt)
                for index, value in enumerate(padded)
            ]
        )
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, delimiter=delimiter, lineterminator=newline)
    writer.writerows(sanitized_rows)
    destination.write_bytes(stream.getvalue().encode(encoding))
    return {
        "output_path": str(destination.resolve()),
        "rows": max(0, len(rows) - 1),
        "columns": len(headers),
    }


def _sanitize_xlsx(source: Path, destination: Path, *, salt: bytes) -> Dict[str, Any]:
    shutil.copy2(source, destination)
    workbook = load_workbook(destination, data_only=False)
    row_count = 0
    column_count = 0
    for worksheet in workbook.worksheets:
        headers = [_header_text(cell.value) for cell in worksheet[1]]
        column_count += worksheet.max_column
        for row in worksheet.iter_rows(min_row=2):
            if any(cell.value is not None for cell in row):
                row_count += 1
            for index, cell in enumerate(row):
                header = headers[index] if index < len(headers) else ""
                if cell.data_type == "f":
                    continue
                cell.value = _sanitize_value(header, cell.value, salt=salt)
    workbook.save(destination)
    return {
        "output_path": str(destination.resolve()),
        "rows": row_count,
        "columns": column_count,
    }


def sanitize_file(*, source: Path, destination: Path) -> Dict[str, Any]:
    source_path = Path(source).resolve()
    destination_path = Path(destination).resolve()
    if source_path == destination_path:
        raise ValueError("destination must not overwrite the source export")
    if not source_path.is_file():
        raise FileNotFoundError(f"source file not found: {source_path}")
    if destination_path.exists():
        raise FileExistsError(f"destination already exists: {destination_path}")
    destination_path.parent.mkdir(parents=True, exist_ok=True)
    content = source_path.read_bytes()
    salt = secrets.token_bytes(32)
    if content.startswith(b"PK\x03\x04") and zipfile.is_zipfile(io.BytesIO(content)):
        return _sanitize_xlsx(source_path, destination_path, salt=salt)
    return _sanitize_csv(source_path, destination_path, salt=salt)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    result = sanitize_file(source=args.source, destination=args.destination)
    print(
        f"output={result['output_path']} rows={result['rows']} "
        f"columns={result['columns']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
