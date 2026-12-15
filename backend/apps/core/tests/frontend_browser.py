"""显式启动的浏览器联验夹具；普通后端测试发现不加载此模块。

只在随机测试库创建虚构账号，通过环境向浏览器子进程传递一次性凭证。
LiveServer 提供真实 Session/CSRF/数据库服务，夹具持有前端预览进程并负责关闭。
"""

import os
import secrets
import socket
import subprocess
import time
from datetime import date, timedelta
from urllib.request import urlopen
from pathlib import Path
from tempfile import TemporaryDirectory

from django.conf import settings
from django.test import LiveServerTestCase, override_settings

from apps.core.models import User
from apps.org.models import Department
from apps.pm.models import Client as BrandClient, Project
from apps.rbac.services.authorization import FieldRule, GrantRule, assign_role, create_role, replace_authorizations, set_delegation
from apps.rbac.services.catalog import set_module_enabled, synchronize_catalog
from apps.rbac.services.registry import get_catalog


@override_settings(ALLOWED_HOSTS=['localhost', '127.0.0.1', 'testserver'])
class FrontendBrowserTests(LiveServerTestCase):
    """浏览器访问构建产物，后端服务连随机库；测试结束由框架关闭 HTTP 服务。"""

    host = '127.0.0.1'

    def test_browser_workflows(self):
        # 每组在独立的 LiveServer 测试状态中登录，保留真实账号、会话和来源限流。
        self.run_workflows(['--grep-invert', r'(job-roles|workspace|workbench-journeys|brand-statements|project-health|department-transfer|project-hierarchy|operating-scope|shift-operating-day|shift-replacement|violation-grading|custom-commission|commission-cost-month|role-month-review|management-labor|multirole-labor|finance-analytics|workspace-nav-groups|cost-analysis|live-duty|self-gsv(?:-ocr-live)?|payroll-processing|feishu-attendance|attendance-file-preview|reimbursement-(roles|applicant)|project-team|scheme-create-link|scheme-member-review|scheme-position|revenue-board|project-income|invoice-progress|invoice-settlement|manual-expenses|manual-payment-match|sales-close|company-report|reward-templates)\.spec\.ts'])

    def test_invoice_progress(self):
        self.run_workflows(['invoice-progress.spec.ts'])

    def test_finance_analytics(self):
        """普通财务从两种跨项目看板下钻实际票据和应收原单。"""
        self.run_workflows(['finance-analytics.spec.ts', 'workspace-nav-groups.spec.ts'])

    def test_cost_analysis(self):
        """普通财务从两个月的同一套 HR、项目和财务原单核对成本及月报版本。"""
        self.run_workflows(['cost-analysis.spec.ts'])

    def test_sales_close(self):
        self.run_workflows(['sales-close.spec.ts'])

    def test_manual_payment_match(self):
        self.run_workflows(['manual-payment-match.spec.ts'])

    def test_company_report(self):
        self.run_workflows(['company-report.spec.ts'])

    def test_reward_templates(self):
        self.run_workflows(['reward-templates.spec.ts'])

    def test_feishu_attendance(self):
        self.run_workflows(['feishu-attendance.spec.ts'])

    def test_attendance_file_preview(self):
        """同一普通 HR 上传两种来源，核对图片、逐日原文与台账定位。"""
        self.run_workflows(['attendance-file-preview.spec.ts'])

    def test_role_month_review(self):
        self.run_workflows(['role-month-review.spec.ts','attendance-file-preview.spec.ts'])

    def test_reimbursement_roles(self):
        self.run_workflows(['reimbursement-roles.spec.ts', 'reimbursement-applicant.spec.ts'])

    def test_violation_grading(self):
        """两个普通运营账号完成登记与独立复核，用旧原单回查规则版本。"""
        if os.environ.get('MBOSS_BROWSER_PREVIEW') == '1' or os.environ.get('MBOSS_DEPLOYMENT_CHECK') == '1':
            self.skipTest('采用独立的跨项目违规数据。')
        self.run_workflows(['violation-grading.spec.ts'])

    def test_shift_replacement(self):
        if os.environ.get('MBOSS_BROWSER_PREVIEW')=='1' or os.environ.get('MBOSS_DEPLOYMENT_CHECK')=='1':
            self.skipTest('采用独立的排班换人原单。')
        self.run_workflows(['shift-replacement.spec.ts'])

    def test_management_labor(self):
        """以两个普通岗位核对项目专属提成及管理层可选分摊。"""
        if os.environ.get('MBOSS_BROWSER_PREVIEW')=='1' or os.environ.get('MBOSS_DEPLOYMENT_CHECK')=='1':
            self.skipTest('本场景使用隔离工资及分摊原单。')
        self.run_workflows(['management-labor.spec.ts'])

    def test_multirole_labor(self):
        """普通经办人用两个实际岗位办理分摊和更正，回查原版本。"""
        self.run_workflows(['multirole-labor.spec.ts'])

    def test_commission_cost_month(self):
        """以普通财务在桌面和触屏布局办理同一笔利润提成。"""
        if os.environ.get('MBOSS_BROWSER_PREVIEW') == '1' or os.environ.get('MBOSS_DEPLOYMENT_CHECK') == '1':
            self.skipTest('此场景由隔离浏览器联验执行。')
        self.run_workflows(['commission-cost-month.spec.ts'])

    def test_settlement_income(self):
        """财务和经理从项目收入、财务月台账和开票原单核对各自月份与金额。"""
        if os.environ.get('MBOSS_BROWSER_PREVIEW') == '1' or os.environ.get('MBOSS_DEPLOYMENT_CHECK') == '1':
            self.skipTest('此场景由隔离浏览器联验执行。')
        self.run_workflows(['revenue-board.spec.ts', 'project-income.spec.ts', 'invoice-settlement.spec.ts'])

    def test_live_duty(self):
        """用两个普通场控账号和独立复核人验证完整交接，身份与数据库均真实隔离。"""
        if os.environ.get('MBOSS_BROWSER_PREVIEW') == '1' or os.environ.get('MBOSS_DEPLOYMENT_CHECK') == '1':
            self.skipTest('此场景由隔离浏览器联验执行。')
        self.run_workflows(['live-duty.spec.ts'])

    def test_manual_expenses(self):
        """普通财务人员按凭据找到项目支出并办理改归公司。"""
        if os.environ.get('MBOSS_BROWSER_PREVIEW') == '1' or os.environ.get('MBOSS_DEPLOYMENT_CHECK') == '1':
            self.skipTest('此场景由隔离浏览器联验执行。')
        self.run_workflows(['manual-expenses.spec.ts'])

    def test_self_gsv(self):
        """主播、场控和独立复核人从正式页面登记、回查截图并确认个人差额。"""
        if os.environ.get('MBOSS_BROWSER_PREVIEW') == '1':
            self.skipTest('可见预览由业务联验入口启动。')
        self.run_workflows(['self-gsv.spec.ts'])

    def test_self_gsv_ocr_live(self):
        """使用本机已安装的 OCR 语言包读取模拟截图，从登录到登记走真实接口。"""
        if os.environ.get('MBOSS_BROWSER_PREVIEW') == '1':
            self.skipTest('可见预览由业务联验入口启动。')
        self.run_workflows(['self-gsv-ocr-live.spec.ts'])

    def test_platform_workflows(self):
        if os.environ.get('MBOSS_BROWSER_PREVIEW') == '1':
            self.skipTest('可见预览已由业务联验入口启动。')
        self.run_workflows(['workspace.spec.ts'])

    def test_workbench_redesign(self):
        """遍历正式目录、六类普通账号以及批量角色成员办理。"""
        self.run_workflows(['workbench-journeys.spec.ts', '--output', '../.cache/workbench-test-results'])

    def test_project_approval_workflows(self):
        if os.environ.get('MBOSS_BROWSER_PREVIEW') == '1':
            self.skipTest('可见预览由业务联验入口启动。')
        # 多岗位交接使用独立的数据库、会话和项目，继续经过正式登录接口。
        self.run_workflows(['project-health.spec.ts','department-transfer.spec.ts','project-hierarchy.spec.ts','brand-statements.spec.ts'])

    def test_operating_scope(self):
        if os.environ.get('MBOSS_BROWSER_PREVIEW') == '1':
            self.skipTest('可见预览由业务联验入口启动。')
        self.run_workflows(['operating-scope.spec.ts', 'shift-operating-day.spec.ts'])

    def test_custom_commission(self):
        """普通经办人办理角色提成，并走工资核算和历史工资查询流程。"""
        if os.environ.get('MBOSS_BROWSER_PREVIEW') == '1':
            self.skipTest('可见预览由业务联验入口启动。')
        self.run_workflows(['custom-commission.spec.ts', 'payroll-processing.spec.ts'])

    def test_commission_library(self):
        """通用方案从建档、岗位口径到项目成员关联的独立回归。"""
        if os.environ.get('MBOSS_BROWSER_PREVIEW') == '1':
            self.skipTest('可见预览由业务联验入口启动。')
        self.run_workflows(['project-team.spec.ts', 'scheme-create-link.spec.ts',
                            'scheme-member-review.spec.ts', 'scheme-position.spec.ts'])

    def test_job_roles(self):
        self.run_workflows(['job-roles.spec.ts', 'payroll-processing.spec.ts', 'shift-replacement.spec.ts',
                            'live-duty.spec.ts', 'project-income.spec.ts', 'invoice-settlement.spec.ts',
                            'role-month-review.spec.ts'])

    def run_workflows(self, selectors):
        self.assertRegex(settings.DATABASES['default']['NAME'], r'^mboss_model_test_[a-f0-9]{12}$')
        root = Path(__file__).resolve().parents[4]
        # 文件同数据库一起隔离，不把浏览器样例留在真实运行资料目录。
        runtime = Path(self.enterContext(TemporaryDirectory(prefix='mboss_browser_files_')))
        self.enterContext(override_settings(MBOSS_RUNTIME_ROOT=runtime, MBOSS_PRIVATE_FILE_ROOT=runtime / 'uploads' / 'private-files'))
        node = root / '.tools/node-v24.22.2-win-x64/node.exe'
        self.assertTrue(node.is_file())
        catalog = get_catalog()
        root_password, user_password, new_password = [secrets.token_urlsafe(24) + 'Aa1!' for _ in range(3)]
        admin = User.objects.create_superuser('browser_admin', root_password, display_name='联验管理员', must_change_password=False)
        # 真实工作台目录发布后，系统维护角色给超级账号授予已上线业务。
        synchronize_catalog(catalog, publish_workbench=True, enable_workbench=True)
        hr_reader_password = secrets.token_urlsafe(24) + 'Aa1!'
        User.objects.create_user('browser_hr_reader', hr_reader_password, display_name='人力只读联验', must_change_password=False)
        reader_role = create_role(actor=admin, catalog=catalog, code='browser_hr_reader', name='部门只读联验')
        replace_authorizations(actor=admin, catalog=catalog, role_id=reader_role.pk, menus=('hr.department.menu.manage',),
                               grants=(GrantRule('hr.department.action.view', 'ALL', fields=(
                                   FieldRule('hr.department.field.code', 'PLAIN'), FieldRule('hr.department.field.name', 'PLAIN'),
                               )),))
        mixed_role = create_role(actor=admin, catalog=catalog, code='browser_mixed_read', name='项目财务联合查询')
        replace_authorizations(actor=admin, catalog=catalog, role_id=mixed_role.pk,
                               menus=('pm.project.menu.manage', 'finance.receivable.menu.list'), grants=())
        User.objects.create_user('browser_member', user_password, display_name='联验成员', must_change_password=True)
        department = Department.objects.create(code='browser_team', name='联验部门')
        if selectors[0] == '--grep-invert':
            from apps.hr.tests.department_hierarchy_data import seed_department_hierarchy
            hierarchy_password = seed_department_hierarchy(admin, catalog)
        month = date(2026, 6, 1)
        brand = BrandClient.objects.create(client_code='EDGE-C', code_month=month, sequence_no=1, name='联验品牌',
                                          create_request_key='edge-client', create_request_fingerprint='a' * 64)
        Project.objects.create(client=brand, department=department, project_code='EDGE-P', code_month=month,
                               sequence_no=1, name='联验应收项目', starts_on=month, create_request_key='edge-project',
                               create_request_fingerprint='b' * 64)
        from apps.finance.tests.invoice_browser_data import seed_expired_invoice
        from apps.hr.tests.processing_fixtures import seed_processing_browser
        from apps.hr.models import Assignment
        from apps.hr.services.employment import AssignmentDetails, hire_employee, leave_employment
        seed_expired_invoice(Project.objects.get(project_code='EDGE-P'), admin)
        payroll_social = seed_processing_browser()
        # 历史出勤样本只准备已结束的任职，首次登记由 HR 通过所属月查找。
        archived_job = hire_employee(full_name='历史出勤样本', employee_no='EDGE-PAST',
            hired_on=date(2024, 11, 1), assignment=AssignmentDetails(Department.objects.get(code='BROWSER-PAY').pk,
                '主播', Assignment.EmploymentType.REGULAR))
        leave_employment(employment_id=archived_job.pk, left_on=date(2024, 11, 20))
        set_module_enabled('rbac', True, actor=admin, catalog=catalog)
        # 超级身份不绕过 infra 资源授权；演示账号也必须显式分配受保护能力。
        set_module_enabled('infra', True, actor=admin, catalog=catalog)
        infra_role = create_role(actor=admin, catalog=catalog, code='browser_infra', name='公共基础管理')
        infra_grants = []
        for resource in ('dictionary', 'dictionary_item'):
            for action in ('view', 'create', 'update'):
                infra_grants.append(GrantRule(f'infra.{resource}.action.{action}', 'ALL', fields=tuple(
                    FieldRule(f'infra.{resource}.field.{key}', 'PLAIN' if action == 'view' else 'HIDDEN', can_write=action != 'view')
                    for key in ('code', 'name', 'description', 'sort_order', 'is_active'))))
        infra_grants.append(GrantRule('infra.audit.action.view', 'ALL', fields=tuple(
            FieldRule(f'infra.audit.field.{key}', 'PLAIN') for key in ('action', 'resource_code', 'target_id', 'actor_label'))))
        infra_grants.extend((
            GrantRule('infra.file.action.view', 'SELF', fields=tuple(FieldRule(f'infra.file.field.{key}', 'PLAIN') for key in ('filename', 'size_bytes', 'media_type', 'expires_at'))),
            GrantRule('infra.file.action.create', 'SELF', fields=tuple(FieldRule(f'infra.file.field.{key}', can_write=True) for key in ('filename', 'content'))),
            GrantRule('infra.file.action.download', 'SELF', fields=tuple(FieldRule(f'infra.file.field.{key}', 'PLAIN') for key in ('filename', 'content'))),
            GrantRule('infra.file.action.delete', 'SELF'),
        ))
        replace_authorizations(actor=admin, catalog=catalog, role_id=infra_role.pk, grants=tuple(infra_grants),
                               menus=('infra.dictionary.menu.manage', 'infra.audit.menu.list', 'infra.file.menu.manage'))
        assign_role(actor=admin, catalog=catalog, role_id=infra_role.pk, user_id=admin.pk)
        # 普通委派夹具只授予指定部门的候选读取和名称写入，用真实服务准备授权。
        delegate_password = secrets.token_urlsafe(24) + 'Aa1!'
        delegate = User.objects.create_user('browser_delegate', delegate_password, display_name='受限管理员',
                                           department=department, must_change_password=False)
        User.objects.create_user('browser_candidate', secrets.token_urlsafe(24), display_name='可分配成员', department=department)
        User.objects.create_user('browser_outside', secrets.token_urlsafe(24), display_name='范围外成员')
        if 'workbench-journeys.spec.ts' in selectors:
            # 足够跨过一页的本部门候选，仅用于勾选和撤回，不需要登录。
            User.objects.bulk_create([User(username=f'browser_page_{i:02d}', display_name=f'岗位联验 {i:02d}',
                                          department=department, password='!') for i in range(1, 22)])
        manager = create_role(actor=admin, catalog=catalog, code='browser_delegate_manager', name='受限管理载体')
        target = create_role(actor=admin, catalog=catalog, code='browser_delegate_target', name='委派演示角色', protected=False)
        readonly = create_role(actor=admin, catalog=catalog, code='browser_delegate_readonly', name='只读演示角色', protected=False)
        replace_authorizations(actor=admin, catalog=catalog, role_id=manager.pk, menus=('rbac.role.menu.delegated',), grants=(
            GrantRule('rbac.role.action.view', 'ALL', fields=tuple(FieldRule(f'rbac.role.field.{key}', 'PLAIN') for key in ('name', 'description', 'is_active'))),
            GrantRule('rbac.member.action.view', 'DEPT', fields=tuple(FieldRule(f'rbac.member.field.{key}', 'PLAIN') for key in ('username', 'display_name', 'is_active'))),
            GrantRule('rbac.role.action.edit', 'ALL', fields=(FieldRule('rbac.role.field.name', can_write=True),)),
            GrantRule('rbac.role.action.assign', 'ALL', fields=(FieldRule('rbac.role.field.members', can_write=True),)),
        ))
        assign_role(actor=admin, catalog=catalog, role_id=manager.pk, user_id=delegate.pk)
        set_delegation(actor=admin, catalog=catalog, manager_role_id=manager.pk, target_role_id=target.pk, can_assign=True, can_edit=True)
        # 只允许成员委派的目标，元信息即使存在 edit Grant 仍只读。
        set_delegation(actor=admin, catalog=catalog, manager_role_id=manager.pk, target_role_id=readonly.pk, can_assign=True, can_edit=False)
        # 只准备两段实际来源。方案由普通 HR 经办人从正式界面试算、发布和绑定。
        from apps.hr.tests.test_performance_inputs import PerformanceInputTests
        from apps.hr.tests.test_monthly_roi import MonthlyRoiFixtures
        class BrowserRoiSeed(MonthlyRoiFixtures):
            pass
        PerformanceInputTests.setUpTestData.__func__(BrowserRoiSeed)
        roi_seed = BrowserRoiSeed()
        roi_seed.segment(1, '6000', '2000')
        roi_seed.segment(2, '12000', '6000')
        environment = os.environ.copy()
        if 'multirole-labor.spec.ts' in selectors:
            from apps.pm.tests.multirole_data import seed_multirole
            environment.update(seed_multirole(admin, catalog))
        if 'finance-analytics.spec.ts' in selectors:
            from apps.finance.tests.finance_analytics_browser_data import seed_finance_analytics
            environment.update(seed_finance_analytics(admin, catalog))
        if 'cost-analysis.spec.ts' in selectors:
            from apps.finance.tests.two_month_cost_data import seed_two_month_costs
            environment.update(seed_two_month_costs(admin, catalog, month=date(2022, 3, 1), code="QA-COST-" + secrets.token_hex(3)))
        if 'role-month-review.spec.ts' in selectors:
            from apps.hr.tests.role_month_browser_data import seed_review
            environment.update(seed_review(roi_seed,admin,catalog))
        if selectors[0]=='management-labor.spec.ts':
            from apps.pm.tests.labor_basis_data import seed_labor_basis
            from apps.pm.tests.test_role_commission_labor import seed_controller
            from apps.core.tests.workbench_role_fixtures import create_operator
            environment.update(seed_labor_basis(admin,catalog))
            cost=seed_controller(roi_seed)
            password=secrets.token_urlsafe(24)+'Aa1!'
            create_operator(admin=admin,catalog=catalog,username='role_cost_writer',password=password,department=cost.department,
                department_ids=(cost.department_id,),rights={'hr.employee_cost':'view','pm.labor_share':'view count_share','pm.project':'view'},menus={'pm.labor_share'})
            environment['MBOSS_E2E_ROLE_COST_PASSWORD']=password
        if selectors[0] == 'commission-cost-month.spec.ts':
            from apps.finance.tests.commission_cost_data import seed_profit
            from apps.core.tests.workbench_role_fixtures import create_operator
            item, _, _ = seed_profit(roi_seed)
            dept = item.member.project.department
            password = secrets.token_urlsafe(24) + 'Aa1!'
            actor = create_operator(admin=admin, catalog=catalog, username='finance_cost_browser', password=password,
                department=dept, department_ids=(dept.pk,), rights={'finance.settings':'view assign_cost_month'},
                menus={'finance.settings'})
            environment.update(MBOSS_E2E_COST_USER=actor.username, MBOSS_E2E_COST_PASSWORD=password)
        if selectors[0] in ('live-duty.spec.ts', 'job-roles.spec.ts'):
            from apps.pm.tests.live_duty_data import seed_live_duty
            environment.update(seed_live_duty(admin, catalog, include_tomorrow=True)[0])
        if selectors[0] in ('self-gsv.spec.ts', 'self-gsv-ocr-live.spec.ts'):
            from apps.pm.tests.self_gsv_browser_data import seed_self_gsv
            environment.update(seed_self_gsv(roi_seed, admin, catalog))
        if selectors[0] == 'custom-commission.spec.ts':
            from apps.core.tests.workbench_role_fixtures import create_operator
            from apps.pm.services.operations import confirm_live_participant, record_live_participant, record_project_member
            # 项目建档会保留主播名单，实播归因则指向其直播间成员关系。
            roi_seed.projects[0].members.create(employee_id=roi_seed.host.employee_id, role_code='HOST',
                role_name_snapshot='主播', valid_from=date(2026, 11, 1), status_code='CONFIRMED',
                confirmed_at=roi_seed.start)
            # 场控在同一场次实际参与半小时，独立测试其时薪，不沿用主播的一小时。
            control = record_project_member(project_id=roi_seed.projects[0].pk, project_room_id=roi_seed.room.pk,
                employee_id=roi_seed.manager.employee_id, role_code='CONTROL', valid_from=date(2026, 11, 1))
            confirm_live_participant(record_live_participant(session_id=roi_seed.session.pk, member_id=control.pk,
                employee_id=roi_seed.manager.employee_id, role_code='CONTROL',
                joined_at=roi_seed.start + timedelta(minutes=15), left_at=roi_seed.start + timedelta(minutes=45)).pk)
            department = roi_seed.projects[0].department
            password = secrets.token_urlsafe(24) + 'Aa1!'
            operator = create_operator(
                admin=admin, catalog=catalog, username='browser_custom_commission',
                password=password, department=department, department_ids=(department.pk,),
                menus=('hr.commission_scheme', 'pm.project'),
                rights={'hr.commission_scheme': 'view create', 'hr.scheme_choice': 'view create',
                        'pm.project': 'view', 'pm.project_room': 'view', 'pm.room': 'view',
                        'pm.member': 'view', 'hr.employee': 'view', 'hr.project_plan': 'view review_month',
                        'pm.attribution': 'view', 'pm.participant': 'view', 'pm.live_session': 'view'},
            )
            environment.update(MBOSS_E2E_CUSTOM_USER=operator.username, MBOSS_E2E_CUSTOM_PASSWORD=password)
        if selectors[0] == '--grep-invert':
            environment['MBOSS_E2E_HR05_PASSWORD'] = hierarchy_password
        if selectors[0]=='operating-scope.spec.ts':
            from apps.pm.tests.operating_scope_data import seed_operating_scope
            environment.update(seed_operating_scope(roi_seed,admin,catalog))
            from apps.pm.tests.shift_operating_data import seed_shift_operating, seed_shift_review
            environment.update(seed_shift_operating(admin, catalog))
            environment.update(seed_shift_review(admin, catalog))
        from apps.core.tests.workbench_role_fixtures import seed_month_browser_roles
        # 发薪流程还会用普通查询账号按项目核对已确认工资。
        needs_payroll_roles = selectors[0] == '--grep-invert' or any(
            spec in selectors for spec in ('payroll-processing.spec.ts', 'scheme-create-link.spec.ts'))
        environment.update(seed_month_browser_roles(admin, catalog, include_scheme_link=needs_payroll_roles))
        if 'scheme-member-review.spec.ts' in selectors:
            from apps.hr.tests.scheme_binding_data import seed_scheme_team
            environment.update(seed_scheme_team(admin, catalog))
        if selectors[0] == '--grep-invert' or 'project-team.spec.ts' in selectors:
            from apps.hr.tests.achievement_report_data import seed_achievement_report
            environment.update(seed_achievement_report(roi_seed, admin, catalog))
        if 'manual-expenses.spec.ts' in selectors:
            from apps.finance.tests.manual_expense_data import seed_manual_expenses
            environment.update(seed_manual_expenses(admin,catalog))
        if 'violation-grading.spec.ts' in selectors:
            from apps.pm.tests.violation_grading_data import seed_grading
            environment.update(seed_grading(admin,catalog))
        if {'shift-replacement.spec.ts', 'job-roles.spec.ts'}.intersection(selectors):
            from apps.pm.tests.shift_replacement_data import seed_replacement
            environment.update(seed_replacement(admin,catalog))
        if selectors[0] == '--grep-invert':
            from apps.hr.tests.self_payroll_browser_data import seed_self_payroll
            environment.update(seed_self_payroll(admin, catalog))
            from apps.hr.tests.roster_project_browser_data import seed_roster_projects
            environment.update(seed_roster_projects(admin, catalog))
            from apps.hr.tests.manual_adjustment_data import seed_manual_browser
            environment.update(seed_manual_browser(admin, catalog))
        if selectors[0]=='project-health.spec.ts':
            from apps.pm.tests.department_transfer_data import seed_transfer_browser
            from apps.pm.tests.health_review_data import seed_health_browser
            from apps.pm.tests.management_team_data import seed_management_browser
            environment.update(seed_management_browser(admin, catalog))
            environment.update(seed_transfer_browser(admin, catalog))
            environment.update(seed_health_browser(admin, catalog))
        if selectors[0] == "workspace.spec.ts":
            from apps.pm.tests.metric_board_data import seed_metric_board
            environment.update(seed_metric_board(admin, catalog))
            from apps.pm.tests.labor_basis_data import seed_labor_basis
            environment.update(seed_labor_basis(admin, catalog))
        from apps.hr.tests.payroll_workbook_data import seed_workbooks
        environment.update(seed_workbooks())
        from apps.finance.tests.project_income_browser_data import seed_income_project
        environment.update(seed_income_project(admin, catalog))
        if "invoice-progress.spec.ts" in selectors:
            from apps.finance.tests.invoice_progress_data import seed_invoice_progress
            environment.update(seed_invoice_progress(admin, catalog))
        if "sales-close.spec.ts" in selectors:
            from apps.pm.tests.sales_close_data import seed_sales_close
            environment.update(seed_sales_close(admin,catalog)[0])
        if "manual-payment-match.spec.ts" in selectors:
            from apps.pm.tests.sales_close_data import seed_sales_close
            environment.update(seed_sales_close(admin,catalog,with_payment=True,with_shared=True)[0])
        if "company-report.spec.ts" in selectors:
            from apps.finance.tests.company_month_data import seed_company_month
            environment.update(seed_company_month(admin,catalog))
        if "reward-templates.spec.ts" in selectors:
            from apps.hr.tests.reward_template_data import seed_reward_templates
            environment.update(seed_reward_templates(admin,catalog))
        if {"feishu-attendance.spec.ts", "attendance-file-preview.spec.ts"}.intersection(selectors):
            from apps.hr.tests.feishu_attendance_data import seed_feishu_attendance
            environment.update(seed_feishu_attendance(admin,catalog))
        if "attendance-file-preview.spec.ts" in selectors:
            from apps.hr.tests.attendance_file_samples import source_examples
            number = environment["MBOSS_E2E_FEISHU_NUMBER"]
            environment["MBOSS_E2E_DAILY_FILE"], environment["MBOSS_E2E_GROUPED_FILE"] = source_examples(number, "验收出勤·" + number)
        if "reimbursement-roles.spec.ts" in selectors:
            from apps.finance.tests.reimbursement_role_data import seed_reimbursement_roles
            environment.update(seed_reimbursement_roles(admin, catalog))
        from apps.finance.tests.project_collection_browser_data import seed_project_collection
        environment.update(seed_project_collection(admin, catalog))
        from apps.finance.tests.allocation_browser_data import seed_allocation_preview
        environment.update(seed_allocation_preview(admin, catalog, Project.objects.get(project_code='EDGE-P')))
        from apps.finance.tests.approval_browser_data import seed_approval_inbox
        environment.update(seed_approval_inbox(admin, catalog))
        if 'job-roles.spec.ts' in selectors:
            from apps.core.tests.job_roles_browser_data import use_job_roles
            use_job_roles(admin, catalog, environment)
        environment.update({
            'PATH': str(node.parent) + os.pathsep + environment.get('PATH', ''),
            'MBOSS_API_TARGET': self.live_server_url,
            'MBOSS_E2E_ADMIN_PASSWORD': root_password,
            'MBOSS_E2E_PAYROLL_SOCIAL_ID': str(payroll_social),
            'MBOSS_E2E_HR_READER_PASSWORD': hr_reader_password,
            'MBOSS_E2E_MEMBER_PASSWORD': user_password,
            'MBOSS_E2E_NEW_PASSWORD': new_password,
            'MBOSS_E2E_DELEGATE_PASSWORD': delegate_password,
            # Playwright 失败时的可访问树也可能含密码框值，明确关闭该上下文采集。
            'PLAYWRIGHT_NO_COPY_PROMPT': '1',
        })
        if os.environ.get('MBOSS_DEPLOYMENT_CHECK') == '1':
            # 共用真实授权夹具，生产子进程只连接当前隔离库和临时文件根。
            from .deployment_probe import verify_deployment
            verify_deployment(self, root=root, runtime=runtime, environment=environment)
            return
        # 由本夹具直接持有预览子进程，Windows 无需通过 shell 查找或清理进程树。
        with socket.socket() as port_probe:
            # 指定 5174 的联验必须实际使用该端口，占用时保留现有服务并让测试明确失败。
            port_probe.bind(('127.0.0.1', 5174 if os.environ.get('MBOSS_BROWSER_5174') == '1' else 0))
            preview_port = port_probe.getsockname()[1]
        environment['MBOSS_FRONTEND_URL'] = f'http://127.0.0.1:{preview_port}'
        server = subprocess.Popen([str(node), 'node_modules/vite/bin/vite.js', 'preview', '--host', '127.0.0.1',
                                   '--port', str(preview_port), '--strictPort'], cwd=root / 'frontend', env=environment,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for attempt in range(60):
                if server.poll() is not None:
                    self.fail('前端预览进程未能启动。')
                try:
                    with urlopen(environment['MBOSS_FRONTEND_URL'], timeout=1) as response:
                        if response.status == 200:
                            break
                except OSError:
                    time.sleep(0.25)
            else:
                self.fail('前端预览启动超时。')
            # 不启用 trace/video，避免密码表单和 Cookie 被写入测试报告。
            if os.environ.get('MBOSS_BROWSER_PREVIEW') == '1':
                # 可见预览同样限定在随机测试库；窗口关闭后沿用框架和外层脚本清理。
                result = subprocess.run([str(node), 'tests/preview.mjs'], cwd=root / 'frontend',
                                        env=environment, timeout=4 * 60 * 60 + 60)
            else:
                result = subprocess.run([str(node), 'node_modules/@playwright/test/cli.js', 'test', *selectors],
                                        cwd=root / 'frontend', env=environment, timeout=600)
        finally:
            server.terminate()
            server.wait(timeout=10)
        self.assertEqual(result.returncode, 0, '浏览器联验失败，请检查上方安全测试输出。')
