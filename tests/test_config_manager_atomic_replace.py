# -*- coding: utf-8 -*-
"""Targeted tests for the Windows atomic-replace contention path.

Covered contract:

- A transient Windows sharing/access conflict on ``os.replace`` is retried a
  bounded number of times and the update then succeeds.
- A persistent conflict raises the original ``OSError``; the previous file
  bytes, the config version and the on-disk state stay untouched, the
  temporary file is removed and the non-atomic in-place rewrite is NOT used.
- Errors that are not transient Windows conflicts are never retried.
- The ``EBUSY`` / ``EXDEV`` in-place fallback for mounted files still works.
- The real system-config API boundary behaves accordingly and never reloads
  the runtime when the write failed.
"""

from __future__ import annotations

import asyncio
import errno
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.litellm_stub import ensure_litellm_stub

ensure_litellm_stub()

import httpx
from fastapi import FastAPI

from api.v1.endpoints import system_config
from api.v1.schemas.system_config import UpdateSystemConfigRequest
from src.config import Config
from src.core.config_manager import ConfigManager
from src.services.system_config_service import SystemConfigService

# The bounded retry contract: one initial attempt plus three retries.
EXPECTED_MAX_REPLACE_ATTEMPTS = 4


class _WindowsAccessDenied(PermissionError):
    """Windows ``ERROR_ACCESS_DENIED`` (winerror 5) raised by ``os.replace``."""

    winerror = 5


class _WindowsSharingViolation(PermissionError):
    """Windows ``ERROR_SHARING_VIOLATION`` (winerror 32) raised by ``os.replace``."""

    winerror = 32


class _PosixPermissionDenied(PermissionError):
    """POSIX-style ``EACCES`` without any Windows ``winerror`` attribute."""


class _ReplaceRecorder:
    """Fail the first ``failures`` replace calls, then delegate to the real one."""

    def __init__(self, error_cls, failures: int) -> None:
        self.error_cls = error_cls
        self.failures = failures
        self.calls = 0
        self._real_replace = os.replace

    def __call__(self, source, target):
        self.calls += 1
        if self.calls <= self.failures:
            raise self.error_cls(errno.EACCES, "Permission denied")
        return self._real_replace(source, target)


class ConfigManagerAtomicReplaceTestCase(unittest.TestCase):
    """Unit-level coverage of ``ConfigManager`` atomic replace behaviour."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.env_path = Path(self.temp_dir.name) / ".env"
        self.env_path.write_text("STOCK_LIST=600519\n", encoding="utf-8")
        self.manager = ConfigManager(env_path=self.env_path)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    @property
    def temp_path(self) -> Path:
        """Return the temporary file path used by the atomic upsert."""
        return self.env_path.with_suffix(self.env_path.suffix + ".tmp")

    def _apply_update(self, value: str = "000001") -> None:
        self.manager.apply_updates(
            updates=[("STOCK_LIST", value)],
            sensitive_keys=set(),
            mask_token="******",
        )

    def test_transient_windows_conflict_is_retried_and_update_is_applied(self) -> None:
        recorder = _ReplaceRecorder(_WindowsAccessDenied, failures=1)

        with patch("src.core.config_manager.os.replace", side_effect=recorder):
            self._apply_update()

        self.assertEqual(recorder.calls, 2)
        self.assertEqual(
            self.env_path.read_text(encoding="utf-8"),
            "STOCK_LIST=000001\n",
        )
        self.assertFalse(self.temp_path.exists())

    def test_transient_sharing_violation_is_retried(self) -> None:
        recorder = _ReplaceRecorder(_WindowsSharingViolation, failures=2)

        with patch("src.core.config_manager.os.replace", side_effect=recorder):
            self._apply_update()

        self.assertEqual(recorder.calls, 3)
        self.assertEqual(
            self.env_path.read_text(encoding="utf-8"),
            "STOCK_LIST=000001\n",
        )

    def test_persistent_windows_conflict_keeps_previous_config_and_cleans_up(self) -> None:
        before_bytes = self.env_path.read_bytes()
        before_version = self.manager.get_config_version()
        recorder = _ReplaceRecorder(_WindowsAccessDenied, failures=99)

        with patch.object(ConfigManager, "_rewrite_in_place") as rewrite:
            with patch("src.core.config_manager.os.replace", side_effect=recorder):
                with self.assertRaises(PermissionError):
                    self._apply_update()

        rewrite.assert_not_called()
        self.assertEqual(recorder.calls, EXPECTED_MAX_REPLACE_ATTEMPTS)
        self.assertEqual(self.env_path.read_bytes(), before_bytes)
        self.assertEqual(self.manager.get_config_version(), before_version)
        self.assertFalse(self.temp_path.exists())

    def test_non_transient_oserror_is_not_retried(self) -> None:
        calls = []

        def boom(source, target):
            calls.append((source, target))
            raise OSError(errno.ENOENT, "No such file or directory")

        with patch("src.core.config_manager.os.replace", side_effect=boom):
            with self.assertRaises(OSError):
                self._apply_update()

        self.assertEqual(len(calls), 1)
        self.assertEqual(
            self.env_path.read_text(encoding="utf-8"),
            "STOCK_LIST=600519\n",
        )
        self.assertFalse(self.temp_path.exists())

    def test_permission_error_without_winerror_is_not_retried(self) -> None:
        calls = []

        def boom(source, target):
            calls.append((source, target))
            raise _PosixPermissionDenied(errno.EACCES, "Permission denied")

        with patch("src.core.config_manager.os.replace", side_effect=boom):
            with self.assertRaises(PermissionError):
                self._apply_update()

        self.assertEqual(len(calls), 1)
        self.assertEqual(
            self.env_path.read_text(encoding="utf-8"),
            "STOCK_LIST=600519\n",
        )
        self.assertFalse(self.temp_path.exists())

    def test_cross_device_error_still_falls_back_to_in_place_rewrite(self) -> None:
        calls = []

        def boom(source, target):
            calls.append((source, target))
            raise OSError(errno.EXDEV, "Invalid cross-device link")

        with patch("src.core.config_manager.os.replace", side_effect=boom):
            self._apply_update()

        self.assertEqual(len(calls), 1)
        self.assertEqual(
            self.env_path.read_text(encoding="utf-8"),
            "STOCK_LIST=000001\n",
        )


class SystemConfigApiAtomicReplaceTestCase(unittest.TestCase):
    """Real system-config API boundary coverage for the same write path."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.env_path = Path(self.temp_dir.name) / ".env"
        self.env_path.write_text(
            "STOCK_LIST=600519,000001\nLOG_LEVEL=INFO\n",
            encoding="utf-8",
        )
        self._orig_env_file = os.environ.get("ENV_FILE")
        self._orig_database_path = os.environ.get("DATABASE_PATH")
        self._orig_stock_list = os.environ.get("STOCK_LIST")
        self._orig_log_level = os.environ.get("LOG_LEVEL")
        os.environ["ENV_FILE"] = str(self.env_path)
        os.environ["DATABASE_PATH"] = str(Path(self.temp_dir.name) / "atomic_replace_api_test.db")
        Config.reset_instance()
        self.manager = ConfigManager(env_path=self.env_path)
        self.service = SystemConfigService(manager=self.manager)

    def tearDown(self) -> None:
        Config.reset_instance()
        self._restore_env("ENV_FILE", self._orig_env_file)
        self._restore_env("DATABASE_PATH", self._orig_database_path)
        self._restore_env("STOCK_LIST", self._orig_stock_list)
        self._restore_env("LOG_LEVEL", self._orig_log_level)
        self.temp_dir.cleanup()

    @staticmethod
    def _restore_env(key: str, original) -> None:
        if original is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = original

    @property
    def temp_path(self) -> Path:
        """Return the temporary file path used by the atomic upsert."""
        return self.env_path.with_suffix(self.env_path.suffix + ".tmp")

    def _build_client_app(self) -> FastAPI:
        app = FastAPI()

        @app.put("/api/v1/system/config")
        async def update_config(payload: UpdateSystemConfigRequest):
            return system_config.update_system_config(
                request=payload,
                service=self.service,
            )

        return app

    def _put_config(self, recorder: _ReplaceRecorder):
        body = {
            "config_version": self.manager.get_config_version(),
            "reload_now": True,
            "items": [{"key": "STOCK_LIST", "value": "600519,000002"}],
        }

        async def run():
            transport = httpx.ASGITransport(app=self._build_client_app())
            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://testserver",
            ) as client:
                return await client.put("/api/v1/system/config", json=body)

        return asyncio.run(run())

    def test_api_update_succeeds_after_one_transient_replace_conflict(self) -> None:
        recorder = _ReplaceRecorder(_WindowsAccessDenied, failures=1)
        reset_calls = []
        real_reset = Config.reset_instance

        def counting_reset():
            reset_calls.append(1)
            return real_reset()

        with patch.object(Config, "reset_instance", counting_reset):
            with patch("src.core.config_manager.os.replace", side_effect=recorder):
                response = self._put_config(recorder)

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["success"])
        self.assertEqual(payload["applied_count"], 1)
        self.assertEqual(recorder.calls, 2)
        self.assertEqual(len(reset_calls), 1)
        self.assertIn("STOCK_LIST=600519,000002\n", self.env_path.read_text(encoding="utf-8"))
        self.assertFalse(self.temp_path.exists())

    def test_api_update_keeps_config_when_replace_conflict_persists(self) -> None:
        before_bytes = self.env_path.read_bytes()
        before_version = self.manager.get_config_version()
        recorder = _ReplaceRecorder(_WindowsAccessDenied, failures=99)
        reset_calls = []
        real_reset = Config.reset_instance

        def counting_reset():
            reset_calls.append(1)
            return real_reset()

        with patch.object(Config, "reset_instance", counting_reset):
            with patch("src.core.config_manager.os.replace", side_effect=recorder):
                response = self._put_config(recorder)

        self.assertEqual(response.status_code, 500)
        self.assertEqual(recorder.calls, EXPECTED_MAX_REPLACE_ATTEMPTS)
        self.assertEqual(reset_calls, [])
        self.assertEqual(self.env_path.read_bytes(), before_bytes)
        self.assertEqual(self.manager.get_config_version(), before_version)
        self.assertFalse(self.temp_path.exists())


if __name__ == "__main__":
    unittest.main()
