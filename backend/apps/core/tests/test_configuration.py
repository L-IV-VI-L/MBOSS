import os
import unittest
from pathlib import Path
from unittest.mock import patch
from django.core.exceptions import ImproperlyConfigured
from config.env import absolute_path, boolean, required


class ConfigurationTests(unittest.TestCase):
    def test_required_rejects_empty_without_echoing_value(self):
        with patch.dict(os.environ, {"TEST_REQUIRED": "  "}):
            with self.assertRaises(ImproperlyConfigured):
                required("TEST_REQUIRED")

    def test_false_string_is_false(self):
        with patch.dict(os.environ, {"TEST_BOOL": "false"}):
            self.assertFalse(boolean("TEST_BOOL"))

    def test_invalid_boolean_is_rejected(self):
        with patch.dict(os.environ, {"TEST_BOOL": "yes"}):
            with self.assertRaises(ImproperlyConfigured):
                boolean("TEST_BOOL")

    def test_relative_runtime_path_is_rejected(self):
        with patch.dict(os.environ, {"TEST_PATH": "relative/data"}):
            with self.assertRaises(ImproperlyConfigured):
                absolute_path("TEST_PATH", Path.cwd())
