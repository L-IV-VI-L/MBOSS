"""仅在浏览器临时库生成普通导入经办账号和新旧两种模板的合成工作簿。"""
from base64 import b64encode
from datetime import timedelta
from io import BytesIO
import secrets
from zipfile import ZipFile

from django.utils import timezone
from openpyxl import Workbook, load_workbook
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.hr.models import Position
from apps.org.models import Department
from apps.hr.services.employment import AssignmentDetails, hire_employee, leave_employment, rehire_employee
from apps.hr.services.roster_import import build_roster_import_template
from apps.hr.services.roster_upload import UPLOAD_HEADERS, build_upload_template


def seed_roster_import(admin, catalog, dept):
    position = Position.objects.create(department=dept, code="BATCH", name="入职导入样例岗位", default_grade_level=5)
    # 旧部门在员工离职后改名；再入职使用另一部门，另备一名将来入职的员工。
    day = timezone.localdate()
    former = Department.objects.create(code="BROWSER-OLD-ROSTER", name="原直播运营部")
    old = hire_employee(full_name="任职名称联验甲", employee_no="ROSTER-PAST", hired_on=day-timedelta(days=40),
                        assignment=AssignmentDetails(former.pk, "旧任职直播岗", "REGULAR"))
    leave_employment(employment_id=old.pk, left_on=day-timedelta(days=8))
    former.name = "直播运营一部"
    former.save(update_fields=["name"])
    rehire_employee(employee_id=old.employee_id, employee_no="ROSTER-PRESENT", hired_on=day,
                    assignment=AssignmentDetails(dept.pk, "新任职直播岗", "REGULAR"))
    hire_employee(full_name="任职名称联验乙", employee_no="ROSTER-FUTURE", hired_on=day+timedelta(days=7),
                  assignment=AssignmentDetails(dept.pk, "待入职直播岗", "REGULAR"))
    password = secrets.token_urlsafe(24) + "Aa1!"
    rights = {"hr.employee": "view import", "hr.department": "view", "hr.position": "view"}
    create_operator(admin=admin, catalog=catalog, username="browser_roster_import", password=password,
                    department=dept, department_ids=(dept.pk,), rights=rights, menus=("hr.employee",),
                    read_fields={"hr.employee": {"full_name", "employee_no", "department_id", "position_id",
                                                 "employee_id", "manager_employee_id", "job_title", "position_name",
                                                 "employment_type_code", "hired_on", "left_on", "mobile", "home_address",
                                                 "identity_type_code", "position_grade_level"}})
    outputs = {"MBOSS_E2E_ROSTER_PASSWORD": password}
    # 只改变工作簿内部结构，验证经办人能区分文件异常与员工行错误。
    duplicate = BytesIO(build_upload_template())
    with ZipFile(duplicate, "a") as archive:
        archive.writestr("XL/WORKBOOK.XML", b"duplicate")
    outputs["MBOSS_E2E_ROSTER_DUPLICATE"] = b64encode(duplicate.getvalue()).decode()
    # 下属在上级之前，验证原表无需按组织层级重排。
    for suffix, manager in (("UPLOAD", "花名册主管"), ("UNKNOWN", "未入职主管")):
        book = load_workbook(BytesIO(build_upload_template()))
        book.active.title = "通讯录导出"
        book.active.append(("花名册场控", 13900000003, "0012", "全职", dept.name, position.name, manager, "2024/1/8"))
        book.active.append(("花名册主管", None, "UP-001", "正式员工", dept.name, position.name, None, "2024-01-01"))
        data = BytesIO()
        book.save(data)
        book.close()
        # 模拟部分通讯录导出时的空目录标记，实际数据文件仍使用标准路径。
        with ZipFile(data, "a") as archive:
            archive.writestr("xl@worksheets@_rels/", b"")
        mixed = data.getvalue().replace(b"xl@worksheets@_rels/", b"xl\\worksheets\\_rels/")
        outputs["MBOSS_E2E_ROSTER_" + suffix] = b64encode(mixed).decode()
    # 单份精简样本覆盖混合取号、上级在后、暂缓绑定和重复上传，不为每次勾选复制带样式的模板。
    book = Workbook()
    book.active.append(UPLOAD_HEADERS)
    book.active.append(("联验实习员工", "13900000171", None, "实习生", dept.name, position.name, "联验试用主管", "2025-06-03"))
    book.active.append(("联验兼职员工", None, "MIX-0085", "兼职", dept.name, position.name, "待补主管", "2025-06-02"))
    book.active.append(("联验试用主管", None, None, "试用期", dept.name, position.name, None, "2025-06-01"))
    data = BytesIO()
    book.save(data)
    book.close()
    outputs["MBOSS_E2E_ROSTER_MIXED"] = b64encode(data.getvalue()).decode()
    for suffix, second in (("VALID", "002"), ("INVALID", "001"), ("PHONE", "002"), ("LEGACY", "002")):
        localized = suffix != "LEGACY"
        book = load_workbook(BytesIO(build_roster_import_template(with_profile=True, with_grade=True, chinese=localized)))
        for key, name in (("001", "批量入职甲"), (second, "批量入职乙")):
            # 同一台账先用中文建档，再用旧版编码重送。两个员工采用不同用工类型。
            kind = ("正式员工" if localized else "REGULAR") if name.endswith("甲") else ("实习生" if localized else "INTERN")
            # 同名两人通过不同来源行与证件区分，导入后分别回查各自工号。
            book.active.append((key, "批量入职同名", dept.code, position.code, kind, "2024-01-10",
                                "13900000001", "样例地址", "样例联系人",
                                "1234567" if suffix == "PHONE" and key == "002" else "13900000002", "OTHER",
                                "SAMPLE-"+name[-1:].encode().hex(), None if key == "001" else 0))
        data = BytesIO()
        book.save(data)
        book.close()
        outputs["MBOSS_E2E_ROSTER_" + suffix] = b64encode(data.getvalue()).decode()
    return outputs
