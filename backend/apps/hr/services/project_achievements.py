"""项目业绩查询的期间、实际参播时长、月度计薪出勤与主播跳号排名。"""
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal
from itertools import groupby
from operator import attrgetter

from django.db.models import Exists, OuterRef
from kit import money
from apps.hr.models import AttendanceMonth, RecordStatus
from .monthly_roi import coverage_attributions, evaluate_participant_coverage


def intersect_periods(start, end, member, assignment):
    """起点含当日、终点排他；项目结束日和最后在职日均包含在期间内。"""
    project, room, job = member.project, member.project_room, assignment.employment
    lower = max(start, member.valid_from, project.starts_on, assignment.valid_from, job.hired_on,
                room.valid_from if room else start)
    stops = [end, member.valid_to, assignment.valid_to, room.valid_to if room else None]
    for day in (project.ends_on, job.left_on):
        if day is not None and day < end:
            stops.append(day + timedelta(days=1))
    upper = min(day for day in stops if day is not None)
    return (lower, upper) if lower < upper else None


def live_seconds(participants):
    """同员工同品牌重叠的实际参播时间取并集，跨午夜仍以开播业务日选入。"""
    seconds = 0
    previous_end = None
    for row in sorted(participants, key=attrgetter("joined_at")):
        start = max(previous_end, row.joined_at) if previous_end else row.joined_at
        if row.left_at > start:
            span = row.left_at - start
            seconds += span.days * 86400 + span.seconds
        previous_end = max(start, row.left_at)
    return seconds


def live_hours(participants):
    return money.fmt(Decimal(live_seconds(participants)) / 3600, 2)


def rank_hosts(rows):
    """每品牌只给 GSV 已齐全的主播排名，岗位筛选在取得名次后执行。"""
    ranked = sorted((r for r in rows if r["host"] and r.get("personal_gsv") is not None),
                    key=lambda r: (r["project_id"], -Decimal(r["personal_gsv"]), r["employee_id"]))
    for _, project in groupby(ranked, key=lambda r:r["project_id"]):
        previous = None
        for number, row in enumerate(project, 1):
            amount = Decimal(row["personal_gsv"])
            if amount != previous:
                rank = number
                previous = amount
            row["rank"] = rank


def current_attendance(query, month):
    """按任用查获准查看的已确认月出勤，草稿更正保留原确认版。"""
    newer = AttendanceMonth.objects.filter(employment_id=OuterRef("employment_id"),period_month=month,
        employee_id=OuterRef("employee_id"),status_code=RecordStatus.CONFIRMED,revision_no__gt=OuterRef("revision_no"))
    return query.filter(period_month=month, employment_id__isnull=False,status_code=RecordStatus.CONFIRMED).filter(~Exists(newer))


def project_groups(members, assignments, start, end):
    """以员工、品牌和主播／其他岗位建组；多次任用与兼岗保留真实的各段。"""
    jobs = defaultdict(list)
    for assignment in assignments:
        jobs[assignment.employment.employee_id].append(assignment)
    groups, periods = {}, defaultdict(list)
    for member in members:
        person, brand = member.employee_id, member.project_id
        host = member.role_code == "HOST"
        key = (brand, person, host)
        for assignment in jobs[person]:
            window = intersect_periods(start, end, member, assignment)
            if not window:
                continue
            if key not in groups:
                groups[key] = {"project_id":brand, "employee_id":person, "host":host,
                    "project":member.project, "project_name":member.project.name, "employee_name":assignment.employment.employee.full_name,
                    "position_ids":set(), "position_names":set(), "roles":set(), "jobs":set(), "participants":[]}
            entry = groups[key]
            entry["roles"].add(member.role_name_snapshot or member.role_code)
            entry["jobs"].add(assignment.employment_id)
            # 岗位编号对应目录；任职时的名称可能只留文本，同一编号在月中也可能更名。
            if assignment.position_id is not None:
                entry["position_ids"].add(assignment.position_id)
            if assignment.position_name:
                entry["position_names"].add(assignment.position_name)
            periods[member.pk].append((window, assignment.employment_id, key))
    return groups, periods


def apply_live_sources(groups, periods, participants, attribution_query):
    """按业务日在对应任用及成员期间内选段，每个物理参与段最多出现一次。"""
    included = []
    for row in participants:
        day = row.session.business_date
        matches = {(job, key) for (start,end), job, key in periods.get(row.member_id, ()) if start <= day < end}
        if not matches:
            continue
        key = (row.session.project_room.project_id, row.employee_id, row.role_code=="HOST")
        if key not in groups or not any(owner == key for _,owner in matches):
            continue
        row.ambiguous_employment = (len(matches) != 1 or row.other_job is not None or row.other_assignment is not None
                                    or (row.history_job_id, key) not in matches)
        groups[key]["participants"].append(row)
        included.append(row.pk)
    by_participant = defaultdict(list)
    if attribution_query is not None:
        for source in coverage_attributions(attribution_query.filter(live_participant_id__in=included)):
            by_participant[source.live_participant_id].append(source)
    for entry in groups.values():
        facts = entry["participants"]
        if entry["host"]:
            entry["attendance"] = live_hours(facts) + " 小时（项目参播）"
        if attribution_query is not None and facts:
            coverage = evaluate_participant_coverage(facts, by_participant)
            ratio = money.fmt(coverage["roi"], 4) if coverage["roi"] is not None else None
            entry.update(personal_gsv=coverage["personal_gsv"], roi=ratio)


def apply_payroll_attendance(groups, records):
    """其他人员用 HR 计薪月报。跨任用按原单位分别汇总，缺少确认单时不以零代替。"""
    by_job = {row.employment_id:row for row in records}
    for entry in groups.values():
        if entry["host"]:
            continue
        rows = [by_job.get(job) for job in entry["jobs"]]
        if any(row is None or row.credited_units is None for row in rows):
            continue
        units = defaultdict(Decimal)
        for row in rows:
            units[row.unit_code] += row.credited_units
        entry["attendance"] = "、".join(f"{format(amount.normalize(),'f')} {AttendanceMonth.Unit(unit).label}"
                                      for unit, amount in sorted(units.items())) + "（个人整月计薪）"
