from unittest.mock import patch
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import OperationalError
from django.test import SimpleTestCase, override_settings


@override_settings(ALLOWED_HOSTS=["testserver"])
class HealthTests(SimpleTestCase):
    def test_liveness_does_not_require_database(self):
        response = self.client.get("/api/infra/health/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})
        self.assertEqual(response["Cache-Control"], "no-store")

    def test_health_does_not_accept_writes(self):
        self.assertEqual(self.client.post("/api/infra/health/").status_code, 405)

    def test_database_failure_does_not_expose_driver_details(self):
        with patch("apps.infra.management.commands.check_database.connection") as database:
            database.cursor.side_effect = OperationalError("sensitive driver connection detail")
            with self.assertRaises(CommandError) as raised:
                call_command("check_database")
        self.assertNotIn("sensitive", str(raised.exception))
