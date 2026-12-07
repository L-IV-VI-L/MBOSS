"""隔离联调库中的普通岗位、菜单与独立账号。真实岗位只通过其已授权的工作台办理。"""
import secrets

from apps.core.models import User
from apps.org.models import Department
from apps.rbac.services.authorization import FieldRule, GrantRule, assign_role, create_role, replace_authorizations


def create_operator(*, admin, catalog, username, password, department, department_ids, rights, menus,
                    read_fields=None, company_resources=()):
    actor = User.objects.create_user(username, password, department=department, must_change_password=False)
    role = create_role(actor=admin, catalog=catalog, code=username, name="联调 " + username, protected=True)
    grants, menu_codes = [], []
    for resource, actions in rights.items():
        spec = catalog.resources[resource]
        if resource in menus:
            menu_codes.extend(f"{resource}.menu.{menu.key}" for menu in spec.menus)
        visible = (read_fields or {}).get(resource)
        scope = "CUSTOM" if "CUSTOM" in spec.scopes and resource not in company_resources else "ALL"
        for key in actions.split():
            action = next(a for a in spec.actions if a.key == key)
            fields = []
            for field in spec.fields:
                if not field.needs_permission:
                    continue
                if key == "view" and (visible is None or field.key in visible):
                    fields.append(FieldRule(f"{resource}.field.{field.key}", "PLAIN"))
                elif action.allows_write and field.writable:
                    fields.append(FieldRule(f"{resource}.field.{field.key}", "HIDDEN", can_write=True))
            grants.append(GrantRule(f"{resource}.action.{key}", scope,
                                    tuple(department_ids) if scope == "CUSTOM" else (), tuple(fields)))
    replace_authorizations(actor=admin, catalog=catalog, role_id=role.pk, menus=tuple(menu_codes), grants=tuple(grants))
    assign_role(actor=admin, catalog=catalog, role_id=role.pk, user_id=actor.pk)
    return actor


def seed_month_browser_roles(admin, catalog, *, include_scheme_link=False):
    """工资属一个部门，项目负责人覆盖本样本的两个部门。只把一次性密码传给本轮 Edge 进程。"""
    payroll = Department.objects.get(code="BROWSER-PAY")
    operations = Department.objects.get(code="BROWSER-OPS")
    hr = {"hr.employee": "view", "hr.payroll": "view", "hr.payroll_run": "view create confirm_gross confirm_net",
          "hr.employee_cost": "view create confirm_cost", "hr.attendance_month": "view create revise confirm"}
    hr["hr.wage_entry"] = "view create confirm revise"
    hr["hr.wage_standard"] = "view create import confirm"
    hr["hr.social_bill"] = "view create import confirm"
    finance = {"pm.project": "view", "finance.income": "view create confirm", "finance.project_labor":"view", "pm.month_result":"view"}
    pm = {"pm.project": "view settlement_terms invoice_terms collection_plan", "pm.month_metric": "view", "pm.monthly_target": "view create revise confirm", "hr.employee_cost": "view", "pm.labor_share": "view create",
          "pm.close_review": "view close_month", "pm.month_result": "view", "finance.income": "view"}
    projects = {"name", "project_code"}
    roles = (
        ("hr", hr, (payroll.pk,), {"hr.employee", "hr.payroll", "hr.payroll_run", "hr.employee_cost", "hr.attendance_month", "hr.wage_entry"},
         {"hr.employee": {"employee_id", "full_name", "employee_no", "department_name", "position_name", "hired_on", "left_on", "effective_on"}}),
        ("finance", finance, (payroll.pk,), {"pm.project", "finance.income", "finance.project_labor", "pm.month_result"}, {"pm.project": projects}),
        # 税务经办人按本部门工资回填，可以核对原应发与个税，独立于 HR 核薪和财务结算岗。
        ("tax", {"hr.payroll_run":"view register_tax"}, (payroll.pk,), {"hr.payroll_run"},
         {"hr.payroll_run":{"period_month","employee_name","batch_code","batch_revision","gross_amount",
                            "gross_confirmed_at","confirmed_at","tax_input_id","tax_amount"}}),
        # 明细经办人可以看本次成本金额，原项目岗位仍只看成本单的状态和版本。
        ("host_review", {"hr.employee_cost":"view", "pm.project":"view", "pm.labor_share":"view create"},
         (payroll.pk, operations.pk), {"pm.labor_share"},
         {"pm.project":projects, "hr.employee_cost":{"status_code","period_month","employee_name","cost_amount"}}),
        ("scheduler", {"pm.shift":"view create", "pm.project":"view", "pm.project_room":"view",
                       "pm.room":"view", "pm.member":"view", "hr.employee":"view"},
         (payroll.pk, operations.pk), {"pm.shift"}, {
             "pm.project":{"name","project_code","starts_on","ends_on"}, "pm.room":{"name"},
             "hr.employee":{"employee_id","full_name","employee_no","hired_on","left_on"}}),
        ("pm", pm, (payroll.pk, operations.pk), {"hr.employee_cost", "pm.project", "pm.monthly_target", "pm.labor_share", "pm.close_review", "pm.month_result"},
         {"pm.project": projects | {"effective_on", "status_code", "plan_version", "invoice_tax_rate", "expected_collection_on",
                                    "settlement_rate", "base_service_fee", "settlement_preview", "starts_on", "ends_on"},
          "pm.month_metric": {"project_id", "period_month", "final_gsv"},
          "hr.employee_cost": {"status_code", "revision_no"},
          "finance.income": {"settlement_no", "source_reference", "status_code", "recognized_income_amount", "settlement_amount", "settled_at",
                             "project_id", "business_period_month", "settlement_period_month", "revision_no"}}),
    )
    credentials = {}
    for name, rights, departments, menus, fields in roles:
        password = secrets.token_urlsafe(24) + "Aa1!"
        create_operator(admin=admin, catalog=catalog, username="browser_round_" + name, password=password, department=payroll,
                        department_ids=departments, rights=rights, menus=menus, read_fields=fields)
        credentials[f"MBOSS_E2E_ROUND_{name.upper()}_PASSWORD"] = password
    # 用 ROI 样本所属部门的普通经办人发布方案，读取项目与成员只为选择适用范围。
    roi_department = Department.objects.get(code="ops")
    if include_scheme_link:
        from datetime import timedelta
        from django.utils import timezone
        from apps.hr.services.employment import AssignmentDetails, hire_employee
        hire_employee(full_name="薪资设置联验", employee_no="WAGE-LIST", hired_on=timezone.localdate()-timedelta(days=2),
                      assignment=AssignmentDetails(payroll.pk, "薪资核对员", "REGULAR", position_grade_level=0))
        hire_employee(full_name="设置联验助理", employee_no="WAGE-ASSIST", hired_on=timezone.localdate()-timedelta(days=2),
                      assignment=AssignmentDetails(payroll.pk, "薪资核对员助理", "REGULAR", position_grade_level=0))
        wage_password = secrets.token_urlsafe(24) + "Aa1!"
        create_operator(admin=admin, catalog=catalog, username="browser_wage_settings", password=wage_password,
                        department=payroll, department_ids=(payroll.pk,), menus=("hr.wage_standard",),
                        rights={"hr.wage_standard":"view create confirm", "hr.employee":"view",
                                "hr.department":"view", "hr.social_bill":"view create confirm"},
                        read_fields={"hr.employee":{"full_name","employee_no","department_id","position_id",
                                                    "position_name","position_grade_level"}})
        credentials["MBOSS_E2E_WAGE_SETTINGS_PASSWORD"] = wage_password
        # 一月已确认 GSV 用于二月项目结款公式的浏览器验收。
        from datetime import date
        from apps.pm.models import Project
        from apps.pm.services.operations import confirm_monthly_metric, record_monthly_metric
        estimate_project = Project.objects.get(project_code="WEBPAY-P2")
        confirm_monthly_metric(record_monthly_metric(project_id=estimate_project.pk,
            project_version_id=estimate_project.versions.get(revision_no=1).pk, period_month=date(2028, 1, 1),
            source_system_code="MANUAL", source_record_key="EDGE-SETTLEMENT-GSV", source_version_key="1",
            source_line_key="1", final_gsv="100000", gsv_confirmation_note="上月平台结算对账单",
            live_duration_seconds=0, input_manifest={}).pk)
        # 核薪人员可读两个项目的人员关系，导航只需工资结果入口。
        month_password = secrets.token_urlsafe(24) + "Aa1!"
        create_operator(admin=admin, catalog=catalog, username="browser_pay_projects", password=month_password,
                        department=payroll, department_ids=(payroll.pk,operations.pk), menus=("hr.payroll",),
                        rights={"hr.payroll":"view","hr.employee":"view","pm.project":"view","pm.member":"view",
                                "pm.project_room":"view"},
                        read_fields={"hr.employee":{"employee_id","hired_on","left_on"},
                                     "hr.payroll":{"employee_name","employee_no","period_month","net_amount","currency_code"}})
        credentials["MBOSS_E2E_PAY_PROJECTS_PASSWORD"] = month_password
        # 方案经办人仅有 HR 方案菜单，按授权从 HR 入口选择可关联的项目。
        link_password = secrets.token_urlsafe(24) + "Aa1!"
        create_operator(admin=admin, catalog=catalog, username="browser_scheme_link", password=link_password,
                        department=roi_department, department_ids=(roi_department.pk,), menus=("hr.commission_scheme",),
                        rights={"hr.commission_scheme":"view create", "hr.scheme_choice":"view create", "pm.project":"view"},
                        read_fields={"pm.project":{"name","project_code"}})
        credentials["MBOSS_E2E_SCHEME_LINK_PASSWORD"] = link_password

        from apps.hr.models import Position
        for department in (payroll, operations):
            Position.objects.create(department=department, name="联验同名主播", code="SCHEME-HOST")
        position_password = secrets.token_urlsafe(24) + "Aa1!"
        create_operator(admin=admin, catalog=catalog, username="browser_scheme_position", password=position_password,
                        department=payroll, department_ids=(payroll.pk, operations.pk), menus=("hr.commission_scheme",),
                        rights={"hr.commission_scheme": "view create", "hr.position": "view", "hr.department": "view"})
        credentials["MBOSS_E2E_SCHEME_POSITION_PASSWORD"] = position_password
    roi_password = secrets.token_urlsafe(24) + "Aa1!"
    roi_rights = {"hr.roi_plan":"view create", "hr.monthly_roi":"view confirm",
                  "pm.project_room":"view", "pm.project":"view", "pm.room":"view", "pm.member":"view"}
    create_operator(admin=admin, catalog=catalog, username="browser_roi_hr", password=roi_password,
                    department=roi_department, department_ids=(roi_department.pk,), rights=roi_rights,
                    menus=tuple(roi_rights), read_fields={"pm.project":{"name"}, "pm.room":{"name"},
                    "pm.project_room":{"project_id","room_id","valid_from","valid_to"},
                    "pm.member":{"project_room_id","role_code","status_code","valid_from","valid_to"}})
    credentials["MBOSS_E2E_ROI_HR_PASSWORD"] = roi_password
    from apps.hr.tests.roster_browser_data import seed_roster_import
    credentials.update(seed_roster_import(admin, catalog, payroll))
    return credentials
