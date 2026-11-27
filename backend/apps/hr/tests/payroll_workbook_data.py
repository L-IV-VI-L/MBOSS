"""仅用于隔离测试的工作簿。工资与账单样本各含两名员工。"""
from base64 import b64encode
from datetime import date
from io import BytesIO

from openpyxl import load_workbook
from apps.hr.models import Assignment
from apps.hr.services.employment import hire_employee, AssignmentDetails
from apps.hr.services.payroll_workbook import template
from apps.org.models import Department


def encoded_book(kind, rows):
    book = load_workbook(BytesIO(template(kind)))
    for row in rows:
        book.active.append(row)
    buf = BytesIO()
    book.save(buf)
    book.close()
    return b64encode(buf.getvalue()).decode()


def seed_workbooks():
    department = Department.objects.get(code="BROWSER-PAY")
    for no, name in (("XLSX-A", "薪保录入甲"), ("XLSX-B", "薪保录入乙")):
        hire_employee(full_name=name, employee_no=no, hired_on=date(2026,11,1),
            assignment=AssignmentDetails(department.pk, "专员", Assignment.EmploymentType.REGULAR))
    wages = [[no, "2026-11-01", None, amount, None, None, "50.00"]
             for no, amount in (("XLSX-A", "2800"), ("XLSX-B", "3200"))]
    # 两人合计相同但分项不同，用于识别预检界面误用另一行的明细。
    bills = [["XLSX-A", "2026-11", "5000", "100", "15", "2", "210", "40", "5"],
             ["XLSX-B", "2026-11", None, "99", "16", "2", "208", "40", "7"]]
    return {"MBOSS_E2E_WAGE_BOOK": encoded_book("wage", wages), "MBOSS_E2E_SOCIAL_BOOK": encoded_book("social", bills),
            "MBOSS_E2E_BAD_SOCIAL_BOOK": encoded_book("social", [bills[0], bills[1][:-1]])}
