from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, connection


class Command(BaseCommand):
    help = "Read-only database connection and charset check; does not migrate."

    def handle(self, *args, **options):
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1, VERSION(), @@character_set_connection")
                probe, version, charset = cursor.fetchone()
            if probe != 1 or not version.startswith("8.4.") or charset != "utf8mb4":
                raise CommandError("Database baseline mismatch; MySQL 8.4 and utf8mb4 required.")
        except DatabaseError:
            # 驱动异常可能包含连接信息，不直接回显。
            raise CommandError("Database check failed; inspect local configuration and service status.") from None
        finally:
            connection.close()
        self.stdout.write(self.style.SUCCESS("Database connection OK (MySQL 8.4 / utf8mb4)."))
