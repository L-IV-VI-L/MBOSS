"""真实 MySQL 多连接：撤权先持锁时后续写入不能提交，部门改树不能竞争成环。"""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.db import connection
from django.test import override_settings

from apps.infra.services.authorization_audit import record_change
from apps.org.models import Department
from apps.org.services.departments import save_department
from apps.rbac.services.authorization import replace_authorizations
from apps.rbac.services.operations import UpdateItem
from apps.rbac.services.policy import PolicyDenied
from apps.rbac.tests.policy_resources import ResourceTransactionTestCase, TestRecord
from apps.rbac.tests.test_policy import FAST, PolicyFixture, PolicyTests
from kit.money import d


@override_settings(PASSWORD_HASHERS=FAST)
class PolicyConcurrencyTests(ResourceTransactionTestCase):
    """复用相同虚构数据，但不用 TestCase 外围事务，线程可观察真实提交。"""

    record = PolicyFixture.record
    configure = PolicyFixture.configure
    rule = PolicyFixture.rule
    field = PolicyFixture.field
    run_batch = PolicyTests.run_batch

    def setUp(self):
        TestRecord.objects.all().delete()
        PolicyFixture.setUp(self)

    def test_opposite_department_moves_cannot_create_cycle(self):
        barrier = Barrier(2)

        def move(department, parent):
            try:
                barrier.wait(timeout=5)
                try:
                    save_department(actor=self.root, department_id=department.pk, values={"parent_id": parent.pk})
                    return True
                except ValidationError:
                    return False
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(move, self.a, self.b), executor.submit(move, self.b, self.a)]
            self.assertEqual(sorted(future.result(timeout=15) for future in futures), [False, True])
        for department in Department.objects.all():
            department.full_clean()

    def test_revocation_holding_control_lock_prevents_old_authorized_write(self):
        self.configure(self.rule("update", fields=(self.field(write=True),)))
        revoke_ready, release_revoke, writer_started = Event(), Event(), Event()

        def wait_before_audit(**kwargs):
            """撤权已改表但尚未提交，持有控制锁；不使用轮询或无限等待。"""
            if kwargs["action"] == "role.authorize":
                revoke_ready.set()
                if not release_revoke.wait(timeout=5):
                    raise RuntimeError("撤权测试同步超时。")
            return record_change(**kwargs)

        def revoke():
            try:
                with patch("apps.rbac.services.authorization.record_change", side_effect=wait_before_audit):
                    replace_authorizations(actor=self.root, catalog=self.catalog, role_id=self.role.pk, grants=())
            finally:
                connection.close()

        def write():
            try:
                writer_started.set()
                try:
                    self.run_batch((UpdateItem(self.local.pk, {"amount": d("1")}),))
                    return True
                except PolicyDenied:
                    return False
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as executor:
            revocation = executor.submit(revoke)
            try:
                self.assertTrue(revoke_ready.wait(timeout=5))
                writing = executor.submit(write)
                self.assertTrue(writer_started.wait(timeout=5))
            finally:
                release_revoke.set()
            revocation.result(timeout=15)
            self.assertFalse(writing.result(timeout=15))
        self.local.refresh_from_db()
        self.assertEqual(self.local.amount, d("2468.13"))
