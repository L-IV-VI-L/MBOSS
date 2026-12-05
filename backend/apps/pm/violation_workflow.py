"""班次违规登记、独立复核和公司分级规则入口，每次提交重查来源、字段与部门范围。"""
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.urls import path
from rest_framework.response import Response

from apps.hr.models import Assignment
from apps.infra.api.pagination import validate_query
from apps.infra.services.authorization_audit import record_change
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import positive_id, related
from apps.rbac.services.control import control_transaction
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied, for_user
from .count_share_api import require_plain
from .models import LiveParticipant
from .services import violation_grading as grading
from .services.live_fact_versions import with_current_live_participants
from .shift_candidates import crew_name
from .violation_declaration import ENTRY, ENTRY_RESOURCE, RESOURCE, RULE_FIELDS, RULE_RESOURCE
from .violations_models import Violation, ViolationRule
from .workbench_params import day, instant, request_key


REVIEW_FIELDS = (*ENTRY, "rule_basis", "cumulative_count", "registered_count", "level_code", "review_note",
                 "revision_no", "status_code", "session_id", "project_id", "correction_reason")
PRIVATE = {"Cache-Control": "private, no-store"}


def permitted(check, *args):
    try:
        check(*args)
        return True
    except PolicyDenied:
        return False


def participant_rows():
    return LiveParticipant.objects.select_related("session__planned_shift", "session__project_version",
        "session__project_room__project", "employee").filter(session__planned_shift__isnull=False, left_at__isnull=False)


def source_fields(policy, person):
    session = person.session
    require_plain(policy, "pm.participant", person, ("employee_id", "role_code", "session_id", "joined_at", "left_at"))
    require_plain(policy, "pm.live_session", session, ("business_date", "planned_shift_id", "project_room_id"))
    require_plain(policy, "pm.shift", session.planned_shift, ("shift_code",))


def owner(person):
    session = person.session
    department = session.project_version.department_id if session.project_version_id else session.project_room.project.department_id
    return Ownership(department_id=department)


def participant_label(policy, person):
    """姓名和项目名分别按各自来源授权。只有实播员工编号读权也能准确定位原单。"""
    session = person.session
    label = f"员工 #{person.employee_id}"
    try:
        date = session.business_date
        jobs = policy.scope("hr.employee", "view").filter(Assignment.objects.filter(
            employment__employee_id=person.employee_id, valid_from__lte=date).filter(Q(valid_to__isnull=True) | Q(valid_to__gt=date)))
        name = crew_name(policy, list(jobs), person.employee.full_name)
        if name and name.get("full_name"):
            label = name["full_name"]
    except PolicyDenied:
        pass
    role = {"CONTROL": "场控", "HOST": "主播"}.get(person.role_code, person.role_code)
    project_label = ""
    if session.project_version_id and permitted(require_plain, policy, "pm.project", owner(person), ("name",)):
        project_label = session.project_version.project_name_snapshot + " · "
    return {"id": person.pk, "label": f"{project_label}{session.planned_shift.shift_code} 班 · {role} · {label}",
            "joined_at": person.joined_at, "left_at": person.left_at, "business_date": session.business_date}


def entry_rights(policy, person, prior=None):
    source_fields(policy, person)
    if prior:
        policy.require_write_fields(ENTRY_RESOURCE, "revise", prior, (*ENTRY, "correction_reason"))
        require_plain(policy, RESOURCE, prior, REVIEW_FIELDS)
    else:
        target = policy.require_create(ENTRY_RESOURCE, {"ownership": owner(person)})
        policy.require_write_fields(ENTRY_RESOURCE, "create", target, ENTRY)
    require_plain(policy, RESOURCE, owner(person), ENTRY)


def row_party(policy, row):
    party = row.parties.select_related("live_participant__session__planned_shift", "live_participant__session__project_version",
        "live_participant__session__project_room__project", "live_participant__employee").get(
            live_participant_id=row.registered_participant_id, revision_no=1)
    source_fields(policy, party.live_participant)
    return party


def flow_detail(policy, row):
    if not row.grading_rule_id:
        return {}
    try:
        party = row_party(policy, row)
    except PolicyDenied:
        return {}
    states = policy.read_fields(RESOURCE, "view", row)
    values = {"participant_id": party.live_participant_id,
              "cumulative_count": row.cumulative_count, "registered_count": row.registered_count, "review_note": row.remark}
    projected = policy.project(RESOURCE, "view", row, values)
    if states["rule_basis"] == "PLAIN":
        projected["rule_basis"] = grading.rule_values(row.grading_rule)
    if states["participant_id"] == "PLAIN":
        projected["participant_label"] = participant_label(policy, party.live_participant)["label"]
    if row.supersedes_id and states["supersedes_id"] == "PLAIN" and permitted(policy.require_object, RESOURCE, "view", row.supersedes):
        projected["supersedes_id"] = row.supersedes_id
    if any(states.get(key) != "PLAIN" for key in REVIEW_FIELDS):
        return projected
    latest = not Violation.objects.filter(violation_key=row.violation_key, revision_no__gt=row.revision_no).exists()
    if latest:
        projected["can_revise_violation"] = permitted(entry_rights, policy, party.live_participant, row)
    if latest and row.status_code == "DRAFT" and policy.current_user().pk not in (row.created_by_id, party.live_participant.employee.account_id) and permitted(
        policy.require_write_fields, ENTRY_RESOURCE, "review", row, ("review_note",)
    ):
        projected["review_basis"] = grading.review_basis(row, party)
    return projected


class EntryOptions(ResourceAPIView):
    resource_code = RESOURCE
    action_map = {"get": "view"}

    def get(self, request):
        validate_query(request, ("business_date", "prior"))
        when = day(request.query_params.get("business_date"))
        prior = None
        if "prior" in request.query_params:
            try:
                pk = int(request.query_params["prior"])
            except ValueError:
                raise ValidationError("原单编号无效。") from None
            prior = related(self.policy, RESOURCE, Violation.objects.filter(grading_rule__isnull=False), pk=positive_id(pk))
            row_party(self.policy, prior)
        rows = with_current_live_participants(participant_rows()).filter(session__business_date=when)
        if prior:
            rows = rows.filter(session_id=prior.session_id)
        options = []
        for person in self.policy.scope("pm.participant", "view").filter(rows).order_by("joined_at", "pk"):
            if permitted(entry_rights, self.policy, person, prior):
                options.append(participant_label(self.policy, person))
        return Response({"participants": options}, headers=PRIVATE)


class Entry(ResourceAPIView):
    resource_code = ENTRY_RESOURCE
    action_map = {"post": "create"}

    def post(self, request, pk=None):
        validate_query(request)
        fields = set(ENTRY) | ({"correction_reason"} if pk else set())
        if not isinstance(request.data, dict) or set(request.data) != fields:
            raise ValidationError("请完整填写登记表。")
        data = dict(request.data)
        with control_transaction():
            policy = for_user(request.user)
            prior = related(policy, RESOURCE, Violation.objects.filter(grading_rule__isnull=False), pk=pk) if pk else None
            if prior:
                row_party(policy, prior)
            person = related(policy, "pm.participant", with_current_live_participants(participant_rows()),
                             pk=positive_id(data.pop("participant_id")))
            entry_rights(policy, person, prior)
            data["occurred_at"] = instant(data["occurred_at"])
            row = grading.enter_violation(person, data, request.user.pk, request_key(request, RESOURCE), prior)
            record_change(actor=request.user, resource=ENTRY_RESOURCE + ".action." + self.action, action="policy.write", target=row)
        return Response({"id": row.pk}, headers=PRIVATE)


class Review(ResourceAPIView):
    resource_code = ENTRY_RESOURCE
    action_map = {"post": "review"}

    def post(self, request, pk):
        validate_query(request)
        data = request.data
        if not isinstance(data, dict) or set(data) != {"decision", "review_note", "expected"}:
            raise ValidationError("请重新核对复核意见与累计。")
        with control_transaction():
            policy = for_user(request.user)
            row = related(policy, RESOURCE, Violation.objects.filter(grading_rule__isnull=False), pk=pk)
            require_plain(policy, RESOURCE, row, REVIEW_FIELDS)
            policy.require_write_fields(ENTRY_RESOURCE, "review", row, ("review_note",))
            row_party(policy, row)
            result = grading.review_violation(row, request.user.pk, data["decision"], data["review_note"], data["expected"])
            record_change(actor=request.user, resource=ENTRY_RESOURCE + ".action.review", action="policy.write", target=result)
        return Response(status=204)


def rule_access(policy):
    return permitted(require_plain, policy, RULE_RESOURCE, Ownership(), ("revision_no", *RULE_FIELDS))


class Rules(ResourceAPIView):
    resource_code = RULE_RESOURCE
    action_map = {"get": "view", "post": "create"}

    def get(self, request):
        validate_query(request)
        require_plain(self.policy, RULE_RESOURCE, Ownership(), ("revision_no", *RULE_FIELDS))
        rows = list(ViolationRule.objects.order_by("-revision_no")) or [grading.current_rule()]
        return Response({"versions": [{**grading.rule_values(row), "change_reason": row.change_reason} for row in rows],
            "can_publish": permitted(self.policy.require_write_fields, RULE_RESOURCE, "create", Ownership(), RULE_FIELDS)}, headers=PRIVATE)

    def post(self, request):
        validate_query(request)
        if not isinstance(request.data, dict) or set(request.data) != {"base_revision", *RULE_FIELDS}:
            raise ValidationError("请核对原规则版本及分级设置。")
        data = dict(request.data)
        base = data.pop("base_revision")
        with control_transaction():
            policy = for_user(request.user)
            require_plain(policy, RULE_RESOURCE, Ownership(), ("revision_no", *RULE_FIELDS))
            policy.require_write_fields(RULE_RESOURCE, "create", Ownership(), RULE_FIELDS)
            row = grading.publish_rule(base, data, request.user.pk)
            record_change(actor=request.user, resource=RULE_RESOURCE + ".action.create", action="policy.write", target=row)
        return Response(status=204)


urlpatterns = [
    path("violations/participants/", EntryOptions.as_view()), path("violations/register/", Entry.as_view()),
    path("violations/<int:pk>/revise/", Entry.as_view(action_map={"post": "revise"})),
    path("violations/<int:pk>/review/", Review.as_view()), path("violations/rules/", Rules.as_view()),
]
