"""用驾驶舱原始月汇总校验隔离场景下的回款登记和确认。"""

import json
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from django.db.models import Sum
from django.test import TestCase

from apps.finance.models import Receivable, ReceivableAllocation
from apps.org.models import Department
from apps.pm.finance_input_models import SettlementFeedback
from apps.pm.models import Project
from apps.pm.services.finance_inputs import (
    confirm_settlement_feedback, record_settlement_feedback, with_current_settlement_feedback,
)
from apps.pm.services.projects import create_client


class CockpitReceiptTests(TestCase):
    def test_two_months_three_projects_match_the_recorded_receipts(self):
        fixture = json.loads(Path(__file__).with_name('legacy_cockpit_months.json').read_text(encoding='utf-8'))
        rows = fixture['rows']
        first = min(date.fromisoformat(row['period_month']) for row in rows)
        department = Department.objects.create(code='TEST-FIN', name='回款联验部门')
        client = create_client(request_key='test-cockpit-receipt-client', name='回款联验客户')
        projects = {}
        for seq, source in enumerate(fixture['projects'], 1):
            projects[source['name']] = Project.objects.create(
                project_code=f'TEST-CASH-{seq}', name=source['name'], client=client, department=department,
                code_month=first, sequence_no=seq, starts_on=first,
                create_request_key=f'test-cockpit-project-{seq}', create_request_fingerprint='a' * 64,
            )

        expected = {}
        for row in rows:
            month = date.fromisoformat(row['period_month'])
            project = projects[row['project']]
            received = Decimal(row['received'])
            expected[project.pk, month] = received
            if not received:
                continue
            # 原数据只有月汇总。此处的单号和时间只供隔离测试重放，不能作为历史银行凭据。
            number = f"TEST-COCKPIT-{row['source_index']}"
            fields = dict(
                project_id=project.pk, feedback_key=number, business_period_month=month,
                settlement_period_month=month, feedback_kind_code='COLLECTION', financial_record_key=number,
                occurred_at=datetime.combine(month, time(12), ZoneInfo('Asia/Shanghai')),
                source_system_code='TEST_COCKPIT', source_record_key=number, source_version_key='1',
                collection_amount=received,
            )
            draft = record_settlement_feedback(**fields)
            self.assertEqual(draft.status_code, 'DRAFT')
            self.assertEqual(confirm_settlement_feedback(draft.pk).status_code, 'CONFIRMED')
            self.assertEqual(record_settlement_feedback(**fields).pk, draft.pk)

        confirmed = with_current_settlement_feedback(SettlementFeedback.objects.filter(source_system_code='TEST_COCKPIT'))
        totals = confirmed.values('project_id', 'business_period_month').annotate(total=Sum('collection_amount'))
        actual = {(r['project_id'], r['business_period_month']): r['total'] for r in totals}
        self.assertEqual(actual, {key: amount for key, amount in expected.items() if amount})
        self.assertEqual(len(expected), 6)
        self.assertEqual(confirmed.count(), sum(amount > 0 for amount in expected.values()))
        self.assertFalse(Receivable.objects.exists())
        self.assertFalse(ReceivableAllocation.objects.exists())
