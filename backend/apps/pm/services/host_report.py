"""按确认的参播段和参播当日任职查询主播，同一人跨项目的重叠时段只计一次。"""
from itertools import groupby
from operator import attrgetter
from collections import defaultdict

from django.db.models import Case, OuterRef, Subquery, When
from apps.hr.models import Assignment
from apps.hr.services.achievement_sources import with_achievement_history
from apps.hr.services.project_achievements import live_hours
from apps.pm.models import LiveParticipant
from .live_fact_versions import with_current_live_participants
from .operating_analysis import summarize_host_gmv


def current_hosts(start, end):
    """业务日期跟随确认场次。排除场控、草稿、旧参与段及已被更正的场次。"""
    return with_current_live_participants(LiveParticipant.objects.filter(
        role_code="HOST", left_at__isnull=False, session__business_date__range=(start, end),
        session__project_version__isnull=False,
    )).select_related("session__project_version")


def attach_jobs(facts, jobs, fields):
    """先查全历史中的唯一任职，再与获准查看的任职求交。隐藏或不唯一的任职留空。"""
    facts = with_achievement_history(facts)
    jobs = jobs.filter(pk=OuterRef("history_assignment_id")).order_by()
    annotations = {}
    for field, source in (("employee_name", "employment__employee__full_name"), ("employment_type", "employment_type_code")):
        if field in fields:
            annotations["report_" + field] = Case(When(other_job__isnull=True, other_assignment__isnull=True,
                                                       then=Subquery(jobs.values(source)[:1])))
    return facts.annotate(**annotations).select_related(None).select_related("session__project_version")


def host_rows(facts, fields, sources=None, *, extra=None):
    """按同一稳定员工归并本页全部命中段，日期和项目等条件已经作用于每一笔事实。"""
    for person, group in groupby(facts.order_by("employee_id", "joined_at", "pk").iterator(chunk_size=256),
                                 key=attrgetter("employee_id")):
        segments = list(group)
        values = {"employee_id": person, "live_hours": live_hours(segments)}
        if sources is not None:
            values.update(summarize_host_gmv(segments, sources))
        if extra:
            values.update(extra(segments))
        if "segment_count" in fields:
            values["segment_count"] = len(segments)
        for field, path in (("project_name", "session.project_version.project_name_snapshot"),
                            ("department_name", "session.project_version.department_name_snapshot"),
                            ("employee_name", "report_employee_name"), ("employment_type", "report_employment_type")):
            if field in fields:
                items = {attrgetter(path)(row) for row in segments}
                labels = sorted(item for item in items if item is not None)
                if field == "employment_type":
                    labels = [dict(Assignment.EmploymentType.choices).get(code, "未识别的用工类型") for code in labels]
                if None in items:
                    labels.append("无可见历史任职")
                values[field] = "、".join(labels)
        yield segments[0], values


def ranked_hosts(facts, fields, sources, *, extra=None):
    """先排完整授权范围，再翻页。按显示到分的小时均密集排名，员工编号稳定区分并列。"""
    by_participant = defaultdict(list)
    for record in sources.iterator(chunk_size=256):
        by_participant[record.live_participant_id].append(record)
    ranked = sorted(host_rows(facts, fields, by_participant, extra=extra), key=lambda row: (
        row[1]["hourly_gmv"] is None, -(row[1]["hourly_gmv"] or 0), row[1]["employee_id"]))
    previous, rank = None, 0
    for _, values in ranked:
        amount = values["hourly_gmv"]
        if amount is None:
            break
        if amount != previous:
            rank += 1
            previous = amount
        values["hourly_rank"] = rank
        values["hourly_gmv"] = format(amount, ".2f")
    return ranked
