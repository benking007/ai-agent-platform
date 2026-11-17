# -*- coding: utf-8 -*-
"""config._load_env_file：按服务目录绝对路径加载 .env，不依赖 cwd，不覆盖已有环境变量。"""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path


class LoadEnvFileTests(unittest.TestCase):
    def test_loads_from_absolute_path_even_if_cwd_differs(self):
        from app.config import _load_env_file

        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text("MYFUND_TEST_ABS_KEY=abs-value-ok\n", encoding="utf-8")
            os.environ.pop("MYFUND_TEST_ABS_KEY", None)
            prev = os.getcwd()
            try:
                os.chdir("/tmp")
                _load_env_file(env_path)
            finally:
                os.chdir(prev)
            self.assertEqual(os.environ.get("MYFUND_TEST_ABS_KEY"), "abs-value-ok")
            os.environ.pop("MYFUND_TEST_ABS_KEY", None)

    def test_does_not_override_existing_env(self):
        from app.config import _load_env_file

        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text("MYFUND_TEST_KEEP=from-file\n", encoding="utf-8")
            os.environ["MYFUND_TEST_KEEP"] = "already-set"
            try:
                _load_env_file(env_path)
                self.assertEqual(os.environ["MYFUND_TEST_KEEP"], "already-set")
            finally:
                os.environ.pop("MYFUND_TEST_KEEP", None)

    def test_missing_file_is_noop(self):
        from app.config import _load_env_file

        _load_env_file(Path("/tmp/myfund-env-file-does-not-exist.env"))

    def test_disable_flag_skips_dotenv(self):
        from app.config import _load_env_file

        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text("MYFUND_TEST_DISABLE_KEY=should-not-load\n", encoding="utf-8")
            os.environ.pop("MYFUND_TEST_DISABLE_KEY", None)
            prev = os.environ.get("MYFUND_DISABLE_DOTENV")
            os.environ["MYFUND_DISABLE_DOTENV"] = "1"
            try:
                _load_env_file(env_path)
                self.assertIsNone(os.environ.get("MYFUND_TEST_DISABLE_KEY"))
            finally:
                os.environ.pop("MYFUND_TEST_DISABLE_KEY", None)
                if prev is None:
                    os.environ.pop("MYFUND_DISABLE_DOTENV", None)
                else:
                    os.environ["MYFUND_DISABLE_DOTENV"] = prev


if __name__ == "__main__":
    unittest.main()
