"""八列花名册工号预排。只读核对历史导入记录、工号变更和本批手填工号。"""

from collections import Counter, defaultdict, deque
from datetime import date
import hmac
import unicodedata

from django.db.models import Q

from apps.hr.models import Employment, RosterImportSource
from .employee_profiles import _lookup_key
from .employee_numbers import number_base, numbered, occupied_numbers


def _identity(name, day):
    # 仅作为查重线索；是否沿用还要校验原导入来源、读取权限及完整任职摘要。
    return "".join(unicodedata.normalize("NFKC", name).casefold().split()), day


def _auto_key(identity, secret):
    # 不依赖本次行序、生成号或部门。相同人员并发从不同岗位导入也受来源唯一键保护。
    message = ("roster-auto-v1\0" + identity[0] + "\0" + identity[1]).encode()
    return "A:" + hmac.digest(secret, message, "sha256").hex()[:62]


def _available_numbers(groups, reserved):
    """逐批查询可能用到的号码，跳过同批手填工号和所有历史工号。"""
    cursors = Counter()
    while groups:
        batch = []
        for base, items in groups.items():
            end = cursors[base] + max(len(items), 8)
            for index in range(cursors[base] + 1, end + 1):
                number = numbered(base, index)
                if number not in reserved:
                    batch.append((base, number))
            cursors[base] = end
        reserved.update(occupied_numbers([number for _, number in batch]))
        for base, number in batch:
            if not groups[base] or number in reserved:
                continue
            groups[base].popleft()["employee_no"] = number
            reserved.add(number)
        groups = {base: items for base, items in groups.items() if items}


def plan_numbers(identified, source):
    """先确定旧来源和手填号，再按 Excel 行序分配，避免先写上级改变预览结果。"""
    auto = [(row, facts) for row, facts, *_ in identified if row["auto_number"]]
    reserved = {facts["employee_no"].casefold() for _, facts, *_ in identified if facts["employee_no"]}
    # HR 转正改号、自动取号后回填，仍使用最初的来源行标识。
    prior_numbers = RosterImportSource.objects.filter(
        source_record_key=source,
        employment__employee_no__in=[r["input_employee_no"] for r, *_ in identified if not r["auto_number"]],
    ).values_list("employment__employee_no", "source_line_key")
    by_number = {number.casefold(): key for number, key in prior_numbers}
    for row, facts, *_ in identified:
        if not row["auto_number"]:
            row["source_line_key"] = by_number.get(facts["employee_no"].casefold(), row["source_line_key"])
    if not auto:
        return

    secret = _lookup_key()
    counts = Counter(_identity(f["full_name"], f["hired_on"]) for _, f, *_ in identified)
    identities = {_identity(f["full_name"], f["hired_on"]) for _, f in auto}
    keys = {identity: _auto_key(identity, secret) for identity in identities}
    # 在职、待入职、离职以及撤销记录均参与查重。手工登记的同名同日员工不能自动合并。
    candidates = Employment.objects.filter(
        Q(employee__full_name__in={f["full_name"] for _, f in auto},
          hired_on__in={date.fromisoformat(f["hired_on"]) for _, f in auto})
        | Q(roster_import_source__source_record_key=source, roster_import_source__source_line_key__in=keys.values())
    ).values_list("employee__full_name", "hired_on", "employee_no",
                  "roster_import_source__source_record_key", "roster_import_source__source_line_key")
    prior = defaultdict(list)
    for name, day, number, namespace, line_key in candidates:
        prior[_identity(name, day.isoformat())].append((number, namespace, line_key))
    groups = defaultdict(deque)
    for row, facts, *_ in identified:
        if not row["auto_number"]:
            continue
        identity = _identity(facts["full_name"], facts["hired_on"])
        matches = prior[identity]
        if counts[identity] > 1:
            row.update(status="ERROR", messages=["同表有同名且入职日期相同的人员，请核对重复行或补填不同工号。"])
        elif not matches:
            row["source_line_key"] = keys[identity]
            groups[number_base(facts["full_name"], facts["hired_on"])].append(facts)
        elif len(matches) == 1 and matches[0][1] == source:
            number, _, line_key = matches[0]
            row["source_line_key"] = line_key
            facts["employee_no"] = number
            reserved.add(number.casefold())
        else:
            row.update(status="ERROR", messages=["同名且入职日期相同的档案已存在，请核对原工号，避免重复入职。"])
    _available_numbers(groups, reserved)
