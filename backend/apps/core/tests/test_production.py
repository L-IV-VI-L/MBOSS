import json
import os
import subprocess
import sys
import unittest
from pathlib import Path


class ProductionConfigurationTests(unittest.TestCase):
    def run_settings(self, **changes):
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
            "print(json.dumps({'debug': prod.DEBUG, 'hosts': prod.ALLOWED_HOSTS}))",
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
