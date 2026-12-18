"""由已授权的外键批量解析当前页的业务摘要。稳定编号仍用于写入和打开准确版本。"""
from collections import defaultdict
from datetime import date, datetime
from functools import lru_cache, wraps

from apps.rbac.api.business import projected_list
from apps.hr.models import Assignment
from apps.org.models import Department
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied
from .models import (Client, LiveParticipant, LiveRoom, LiveSession, MonthResult, Project, ProjectMember,
                     ProjectRoom, ProjectVersion, SessionMetric, Shift)
from .finance_input_models import SettlementFeedback
from .shift_candidates import crew_name


def ids(rows, field):
    return {row[field] for row in rows if type(row.get(field)) is int}


def visible(policy, resource, query):
    """范围不重合与无来源授权都返回空集合，不从候选数量泄露对象。"""
    try:
        return policy.scope(resource, "view").filter(query)
    except PolicyDenied:
        return query.none()


def records(policy, resource, query, keys, fields):
    if not keys:
        return {}
    result = {}
    for row in visible(policy, resource, query.filter(pk__in=keys)):
        values = {key:getattr(row, key) for key in fields}
        result[row.pk] = policy.project(resource, "view", row, values)
    return result


def plain(value):
    return value is not None and value != "***"


def business_day(value):
    if isinstance(value, datetime):
        from django.utils.timezone import localdate
        return localdate(value)
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def identities(policy, resource, page):
    """只沿本页获准的关联逐层取数；同场次、同人员的重复引用在请求内复用。"""
    if not page:
        return
    people = records(policy, "pm.participant", LiveParticipant.objects.select_related(
        "session__project_version","session__project_room__project"), ids(page,"participant_id"),
        ("session_id","employee_id","role_code","joined_at","left_at","member_id","status_code"))
    metrics = records(policy,"pm.live_interval",SessionMetric.objects.select_related(
        "session__project_version","session__project_room__project"),ids(page,"session_metric_id"),
        ("session_id","interval_start_at","interval_end_at","status_code"))
    sources = [*page,*people.values(),*metrics.values()]
    sessions = records(policy,"pm.live_session",LiveSession.objects.select_related("project_version","project_room__project"),
        ids(sources,"session_id"),("business_date","project_room_id","actual_start_at","actual_end_at","status_code"))
    members = records(policy,"pm.member",ProjectMember.objects.select_related("project"),ids(page,"member_id"),
        ("employee_id","role_code","valid_from","project_room_id"))
    shifts = records(policy,"pm.shift",Shift.objects.select_related("project_version","project_room__project"),
        ids(page,"planned_shift_id"),("business_date","shift_code","planned_start_at","planned_end_at"))
    context = [*sources,*sessions.values(),*members.values()]
    links = records(policy,"pm.project_room",ProjectRoom.objects.select_related("project"),ids(context,"project_room_id"),
                    ("project_id","room_id"))
    relevant = [*context,*links.values()]
    projects = records(policy,"pm.project",Project.objects.all(),ids(relevant,"project_id"),("name","project_code"))
    rooms = records(policy,"pm.room",LiveRoom.objects.all(),ids(relevant,"room_id"),("name","room_code","external_room_key"))
    clients = records(policy,"pm.client",Client.objects.all(),ids(page,"client_id"),("name","client_code"))
    departments = records(policy,"hr.department",Department.objects.all(),ids(page,"department_id"),("name","code"))
    settlements = {}
    if ids(page,"settlement_feedback_id"):
        for row in visible(policy,"finance.income",SettlementFeedback.objects.filter(
                pk__in=ids(page,"settlement_feedback_id"),feedback_kind_code="SETTLEMENT").select_related("project")):
            settlements[row.pk] = policy.project("finance.income","view",row,{
                "id":row.pk,"settlement_no":row.financial_record_key,"revision_no":row.revision_no})

    # 采用场次、月结冻结的版本；财务原单没有版本外键时按有权读取的业务日期取历史名称。
    pinned = {}
    if sessions or resource in ("pm.live_session","pm.month_result","pm.shift"):
        for model, keys, kind in ((LiveSession,set(sessions) | (ids(page,"id") if resource=="pm.live_session" else set()),"session"),
                (MonthResult, ids(page,"id") if resource=="pm.month_result" else set(),"month"),
                (Shift,ids(page,"id") if resource=="pm.shift" else set(),"shift")):
            if keys:
                pinned.update(((kind,pk),version) for pk,version in model.objects.filter(pk__in=keys).values_list("pk","project_version_id"))
    versions = defaultdict(list)
    version_map = {}
    if projects:
        for v in ProjectVersion.objects.filter(project_id__in=projects).order_by("-effective_from_at","-revision_no"):
            versions[v.project_id].append(v)
            version_map[v.pk] = v

    @lru_cache(None)
    def brand(pk,when,frozen):
        entry = projects.get(pk,{})
        if not plain(entry.get("name")):
            return entry.get("name"),None
        version = version_map.get(frozen)
        if not frozen and when:
            from django.utils.timezone import localdate
            version = next((v for v in versions[pk] if not v.superseded_for_attribution and
                            localdate(v.effective_from_at)<=when and
                            (not v.effective_to_at or localdate(v.effective_to_at)>when)),None)
        if version and version.project_id==pk:
            try:
                state = policy.read_fields("pm.project","view",Ownership(department_id=version.department_id))
            except PolicyDenied:
                return None,None
            return (version.project_name_snapshot if state.get("name")=="PLAIN" else None,
                    entry.get("project_code") if state.get("project_code")=="PLAIN" else None)
        return entry["name"]+"（现名）",entry.get("project_code")

    jobs = defaultdict(list)
    employees = ids(context, "employee_id")
    if employees:
        # 姓名按当时有效的所有任职取最严格权限；不能以其中一段任职放宽另一段。
        for job in Assignment.objects.filter(employment__employee_id__in=employees).select_related("employment__employee"):
            jobs[job.employment.employee_id].append(job)

    @lru_cache(None)
    def employee(pk,when):
        if not when:
            return {}
        active = [j for j in jobs[pk] if j.valid_from<=when and (not j.valid_to or when<j.valid_to)]
        if not active:
            return {}
        try:
            data = crew_name(policy,active,active[0].employment.employee.full_name) or {}
            if plain(data.get("full_name")) and all(policy.read_fields("hr.employee","view",j).get("employee_no")=="PLAIN" for j in active):
                numbers = {j.employment.employee_no for j in active}
                if len(numbers)==1:
                    data["employee_no"] = numbers.pop()
            return data
        except PolicyDenied:
            return {}

    for row in page:
        person = people.get(row.get("participant_id"),{}) if resource=="pm.attribution" else row
        metric = metrics.get(row.get("session_metric_id"),{}) if resource=="pm.attribution" else row
        session_id = person.get("session_id") if resource!="pm.live_interval" else metric.get("session_id")
        session = row if resource=="pm.live_session" else sessions.get(session_id,{})
        link = row if resource=="pm.project_room" else links.get(session.get("project_room_id") or row.get("project_room_id"),{})
        project_id = link.get("project_id") or row.get("project_id")
        day = session.get("business_date") or row.get("business_date")
        when = business_day(day or row.get("business_period_month") or row.get("period_month") or
                            row.get("recognized_on") or row.get("issued_on") or row.get("valid_from"))
        frozen = pinned.get(("session",row.get("id") if resource=="pm.live_session" else session_id))
        if resource in ("pm.month_result","pm.shift"):
            frozen = pinned.get(("month" if resource=="pm.month_result" else "shift",row.get("id")))
        name,code = brand(project_id,when,frozen) if type(project_id) is int else (None,None)
        room = rooms.get(link.get("room_id"),{})
        staff = employee(person.get("employee_id"),when) if type(person.get("employee_id")) is int else {}
        fields = dict(project_name=name,project_code=code,project_key=project_id if plain(name) else None,
                      room_name=room.get("name"),room_code=room.get("external_room_key") or room.get("room_code"),
                      employee_name=staff.get("full_name"),employee_no=staff.get("employee_no"),
                      client_name=clients.get(row.get("client_id"),{}).get("name"),
                      department_name=departments.get(row.get("department_id"),{}).get("name"))
        if resource in ("pm.participant","pm.live_interval","pm.attribution","pm.live_session"):
            fields.update(business_date=day,session_id=session_id,role_code=person.get("role_code"),
                          session_start_at=session.get("actual_start_at"),session_end_at=session.get("actual_end_at"),
                          joined_at=person.get("joined_at"),left_at=person.get("left_at"),
                          interval_start_at=metric.get("interval_start_at"),interval_end_at=metric.get("interval_end_at"))
        shift = shifts.get(row.get("planned_shift_id"))
        if shift:
            fields["planned_shift"] = shift
        settlement = settlements.get(row.get("settlement_feedback_id"))
        if settlement:
            fields["settlement"] = settlement
        projected = {k:v for k,v in fields.items() if v is not None}
        relations = ("project_id","project_room_id","room_id","member_id","employee_id","client_id","department_id",
                     "participant_id","session_id","session_metric_id","planned_shift_id","settlement_feedback_id")
        if projected or any(type(row.get(key)) is int for key in relations):
            row["object_context"] = projected

    for name_key, code_key in (("employee_name","employee_no"),("project_name","project_code"),("room_name","room_code")):
        codes = defaultdict(set)
        for row in page:
            context = row.get("object_context", {})
            if plain(context.get(name_key)) and plain(context.get(code_key)):
                codes[context[name_key]].add(context[code_key])
        for row in page:
            context = row.get("object_context", {})
            if len(codes.get(context.get(name_key), ())) > 1:
                context[name_key+"_ambiguous"] = True


def business_context(get):
    @wraps(get)
    def with_context(self,request,*args,**kwargs):
        response = get(self,request,*args,**kwargs)
        resources = {"pm.project", "pm.project_room", "pm.member", "pm.shift", "pm.reading", "pm.live_session",
                     "pm.live_interval", "pm.participant", "pm.attribution", "pm.month_result",
                     "finance.income", "finance.invoice", "finance.receipt", "finance.receivable"}
        if self.resource_code in resources and response.status_code==200 and isinstance(response.data,dict):
            identities(self.policy,self.resource_code,response.data.get("results",[response.data]))
        return response
    return with_context


class BusinessIdentityMixin:
    @projected_list
    @business_context
    def get(self,request,*args,**kwargs):
        return super().get(request,*args,**kwargs)
