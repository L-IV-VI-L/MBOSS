"""生产设置与日志边界；仅在子进程读取虚构配置，不初始化真实账号或数据库。"""

import json
import logging
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from logging.handlers import RotatingFileHandler
from config.logging import OperationalFormatter


class ProductionConfigurationTests(unittest.TestCase):
    """生产配置不能继承本地 .env，也不能把诊断原文写进轮转日志。"""

    def run_settings(self, **changes):
        """清除实际环境，异常只在测试断言中使用虚构配置。"""
        environment = {key: value for key, value in os.environ.items()
                       if not key.startswith(("DJANGO_", "DB_", "MBOSS_"))}
        environment.update({
            "DJANGO_SECRET_KEY": "test-only-strong-configuration-key-ABCDEFGHIJKLMNOPQRSTUVWXYZ-123456789",
            "DJANGO_ALLOWED_HOSTS": "mboss.example.test",
            "DJANGO_DEBUG": "true",
            "DB_NAME": "test_config_only", "DB_USER": "test_config_only",
            "DB_PASSWORD": "test-config-only", "DB_HOST": "127.0.0.1", "DB_PORT": "3307",
            "MBOSS_RUNTIME_ROOT": str(Path.cwd() / "var-test-only"),
        })
        environment.update(changes)
        return subprocess.run([
            sys.executable, "-c",
            "import json; from config.settings import prod; "
            "print(json.dumps({'debug': prod.DEBUG, 'hosts': prod.ALLOWED_HOSTS, "
            "'ssl': prod.SECURE_SSL_REDIRECT, 'secure': prod.SESSION_COOKIE_SECURE and prod.CSRF_COOKIE_SECURE, "
            "'private': str(prod.MBOSS_PRIVATE_FILE_ROOT), 'runtime': str(prod.MBOSS_RUNTIME_ROOT)}))",
        ], cwd=Path(__file__).resolve().parents[3], env=environment,
            capture_output=True, text=True, timeout=10)

    def test_production_forces_debug_off(self):
        result = self.run_settings()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(json.loads(result.stdout)["debug"])

    def test_production_rejects_missing_secret_even_with_local_env(self):
        result = self.run_settings(DJANGO_SECRET_KEY="")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Missing required setting: DJANGO_SECRET_KEY", result.stderr)

    def test_production_rejects_wildcard_hosts(self):
        result = self.run_settings(DJANGO_ALLOWED_HOSTS="*")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Production requires explicit DJANGO_ALLOWED_HOSTS", result.stderr)

    def test_production_requires_runtime_root(self):
        result = self.run_settings(MBOSS_RUNTIME_ROOT="")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Setting must be an absolute path: MBOSS_RUNTIME_ROOT", result.stderr)

    def test_https_and_private_root_follow_production_environment(self):
        data = json.loads(self.run_settings().stdout)
        self.assertTrue(data['ssl'] and data['secure'])
        self.assertEqual(Path(data['private']), Path(data['runtime']) / 'uploads/private-files')

    def test_operational_log_drops_message_arguments_and_traceback(self):
        record = logging.LogRecord('test.logger', logging.ERROR, __file__, 1, 'secret=%s', ('never-log-this',),
                                   (ValueError, ValueError('private-content'), None))
        result = OperationalFormatter().format(record)
        self.assertIn('ValueError', result)
        for value in ('never-log-this', 'private-content', 'secret='):
            self.assertNotIn(value, result)

    def test_operational_file_log_rotates_with_bounded_retention(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'application.log'
            handler = RotatingFileHandler(path, maxBytes=120, backupCount=2, encoding='utf-8')
            handler.setFormatter(OperationalFormatter())
            try:
                for _ in range(20):
                    handler.emit(logging.LogRecord('deployment', logging.WARNING, __file__, 1, 'private-payload', (), None))
            finally:
                handler.close()
            files = list(Path(directory).iterdir())
            self.assertEqual(len(files), 3)
            self.assertTrue(all('private-payload' not in item.read_text(encoding='utf-8') for item in files))
