"""复核旧驾驶舱的项目月度样本；每次运行只使用内存对照库。"""

import json
import sqlite3
import unittest
from contextlib import closing
from decimal import Decimal
from pathlib import Path


class LegacyCockpitSampleTests(unittest.TestCase):
    def test_project_and_month_totals_in_fen(self):
        fixture = Path(__file__).with_name("legacy_cockpit_months.json")
        sample = json.loads(fixture.read_text(encoding="utf-8"))
        projects = {item["name"]: item["legacy_code"] for item in sample["projects"]}
        self.assertEqual(len(sample["rows"]), 6)
        with closing(sqlite3.connect(":memory:")) as db:
            # 旧数据是项目月汇总，金额在内存中使用整分，独立于应收与回款业务表。
            db.execute("""
                CREATE TABLE sample (project TEXT, month TEXT, estimate INTEGER,
                    received INTEGER, expected_uncollected INTEGER, source_index INTEGER UNIQUE,
                    PRIMARY KEY (project, month),
                    CHECK (expected_uncollected = estimate - received))
            """)
            for row in sample["rows"]:
                self.assertIn(row["project"], projects)
                self.assertEqual(row["month"], f"{int(row['period_month'][5:7])}月")
                fen = [Decimal(row[key]) * 100 for key in ("estimate", "received", "receivable")]
                self.assertTrue(all(value == value.to_integral_value() for value in fen))
                db.execute("INSERT INTO sample VALUES (?, ?, ?, ?, ?, ?)", (
                    row["project"], row["period_month"], *map(int, fen), row["source_index"],
                ))
            by_month = list(db.execute("""
                SELECT month, COUNT(*), SUM(estimate), SUM(received), SUM(expected_uncollected)
                FROM sample GROUP BY month ORDER BY month
            """))
            self.assertEqual(by_month, [
                ("2026-08-01", 3, 59633301, 43099085, 16534216),
                ("2026-09-01", 3, 56884466, 31235147, 25649319),
            ])
            by_project = {row[0]: row[1:] for row in db.execute("""
                SELECT project, COUNT(*), SUM(estimate), SUM(received), SUM(expected_uncollected)
                FROM sample GROUP BY project
            """)}
            self.assertEqual(by_project, {
                "阴山优麦冲饮": (2, 61323911, 61323911, 0),
                "抖音超市美妆": (2, 28448086, 13010321, 15437765),
                "养舒悠1": (2, 26745770, 0, 26745770),
            })
