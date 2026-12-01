# -*- coding: utf-8 -*-
"""Privacy-preserving local sanitizer for user-selected CITIC exports."""

from __future__ import annotations

import contextlib
import csv
import importlib.util
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from openpyxl import Workbook, load_workbook


SCRIPT_PATH = Path(__file__).parents[1] / "scripts" / "sanitize_citic_fixture.py"


def _load_sanitizer():
    if not SCRIPT_PATH.exists():
        return None
    spec = importlib.util.spec_from_file_location("sanitize_citic_fixture", SCRIPT_PATH)
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class SanitizeCiticFixtureTestCase(unittest.TestCase):
    def test_script_exists_before_loading(self) -> None:
        self.assertTrue(SCRIPT_PATH.exists(), "Task 5 sanitizer script is missing")

    def test_numeric_anonymization_never_keeps_a_fixed_point_value(self) -> None:
        sanitizer = _load_sanitizer()
        self.assertIsNotNone(sanitizer)
        sanitized_int = sanitizer._sanitize_value("成交数量", 25)
        sanitized_text = sanitizer._sanitize_value("成交数量", "25")
        self.assertIsInstance(sanitized_int, int)
        self.assertIsInstance(sanitized_text, str)
        self.assertNotEqual(sanitized_int, 25)
        self.assertNotEqual(sanitized_text, "25")

    def test_gb18030_csv_preserves_shape_encoding_blanks_and_categories(self) -> None:
        sanitizer = _load_sanitizer()
        self.assertIsNotNone(sanitizer)
        with tempfile.TemporaryDirectory() as temp_dir:
            source = Path(temp_dir) / "citic-source.csv"
            target = Path(temp_dir) / "citic-sanitized.csv"
            second_target = Path(temp_dir) / "citic-sanitized-second.csv"
            headers = ["资金账号", "姓名", "证券代码", "合同编号", "成交金额", "业务名称", "备注"]
            rows = [
                ["8800123456", "张三", "600519", "ORDER-001", "1024.50", "证券买入", ""],
                ["8800123456", "张三", "00700", "ORDER-002", "", "证券卖出", "synthetic note"],
            ]
            stream = io.StringIO(newline="")
            writer = csv.writer(stream, lineterminator="\r\n")
            writer.writerow(headers)
            writer.writerows(rows)
            source.write_bytes(stream.getvalue().encode("gb18030"))

            result = sanitizer.sanitize_file(source=source, destination=target)

            decoded = target.read_bytes().decode("gb18030")
            sanitized_rows = list(csv.reader(io.StringIO(decoded)))
            self.assertEqual(sanitized_rows[0], headers)
            self.assertEqual([row[5] for row in sanitized_rows[1:]], ["证券买入", "证券卖出"])
            self.assertEqual(sanitized_rows[2][4], "")
            self.assertEqual(sanitized_rows[1][6], "")
            self.assertNotIn("8800123456", decoded)
            self.assertNotIn("张三", decoded)
            self.assertNotIn("ORDER-001", decoded)
            self.assertNotIn("600519", decoded)
            self.assertNotEqual(sanitized_rows[1][4], "1024.50")
            self.assertEqual(sanitized_rows[1][0], sanitized_rows[2][0])
            self.assertEqual(result, {"output_path": str(target.resolve()), "rows": 2, "columns": 7})

            sanitizer.sanitize_file(source=source, destination=second_target)
            second_rows = list(
                csv.reader(io.StringIO(second_target.read_bytes().decode("gb18030")))
            )
            self.assertNotEqual(sanitized_rows[1][0], second_rows[1][0])

    def test_xlsx_preserves_sheet_names_cell_types_blank_patterns_and_categories(self) -> None:
        sanitizer = _load_sanitizer()
        self.assertIsNotNone(sanitizer)
        with tempfile.TemporaryDirectory() as temp_dir:
            source = Path(temp_dir) / "citic-source.xlsx"
            target = Path(temp_dir) / "citic-sanitized.xlsx"
            workbook = Workbook()
            trades = workbook.active
            trades.title = "成交明细"
            trades.append(["资金账号", "证券代码", "成交金额", "业务名称", "备注"])
            trades.append(["8800123456", 600519, 1024.5, "证券买入", None])
            trades.append(["8800123456", "00700", None, "证券卖出", "synthetic note"])
            summary = workbook.create_sheet("汇总")
            summary.append(["姓名", "总金额", "事件类型"])
            summary.append(["张三", 2048.0, "trade"])
            workbook.save(source)

            result = sanitizer.sanitize_file(source=source, destination=target)

            sanitized = load_workbook(target, data_only=False)
            self.assertEqual(sanitized.sheetnames, ["成交明细", "汇总"])
            self.assertEqual(sanitized["成交明细"]["D2"].value, "证券买入")
            self.assertEqual(sanitized["成交明细"]["D3"].value, "证券卖出")
            self.assertIsNone(sanitized["成交明细"]["C3"].value)
            self.assertIsNone(sanitized["成交明细"]["E2"].value)
            self.assertIsInstance(sanitized["成交明细"]["C2"].value, float)
            self.assertNotEqual(sanitized["成交明细"]["C2"].value, 1024.5)
            self.assertNotEqual(sanitized["成交明细"]["A2"].value, "8800123456")
            self.assertIsInstance(sanitized["成交明细"]["B2"].value, int)
            self.assertNotEqual(sanitized["成交明细"]["B2"].value, 600519)
            self.assertEqual(sanitized["汇总"]["C2"].value, "trade")
            self.assertEqual(result["rows"], 3)
            self.assertEqual(result["columns"], 8)

    def test_refuses_source_overwrite_and_cli_prints_only_safe_summary(self) -> None:
        sanitizer = _load_sanitizer()
        self.assertIsNotNone(sanitizer)
        with tempfile.TemporaryDirectory() as temp_dir:
            source = Path(temp_dir) / "secret-account-8800123456.csv"
            target = Path(temp_dir) / "safe.csv"
            source.write_text("资金账号,业务名称\n8800123456,证券买入\n", encoding="utf-8-sig")

            with self.assertRaises(ValueError):
                sanitizer.sanitize_file(source=source, destination=source)

            stdout = io.StringIO()
            with patch("sys.argv", [str(SCRIPT_PATH), str(source), str(target)]):
                with contextlib.redirect_stdout(stdout):
                    exit_code = sanitizer.main()

            output = stdout.getvalue().strip()
            self.assertEqual(exit_code, 0)
            self.assertIn(str(target.resolve()), output)
            self.assertIn("rows=1", output)
            self.assertIn("columns=2", output)
            self.assertNotIn("8800123456", output)
            self.assertNotIn("证券买入", output)


if __name__ == "__main__":
    unittest.main()
