"""项目档案中的人员月度业绩归属。候选、原单字段和签认权限逐一按实际归属核验。"""

from django.core.exceptions import ValidationError
from django.db import transaction
from rest_framework.response import Response

from apps.hr.monthly_roi_api import month_value
from apps.hr.workbench_actions import employee_names
from apps.infra.api.pagination import validate_query
from apps.infra.services.authorization_audit import record_change, record_read
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import positive_id, related
from apps.rbac.services.control import control_transaction
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied, for_user
from .models import LiveParticipant, PerformanceAttribution, Project, ProjectMember, SettlementFeedback
from .services import duty_gsv, role_month_basis as service
from .services.finance_inputs import with_current_settlement_feedback

RESOURCE = "pm.role_month_basis"


def plain(policy, resource, row, fields):
    states = policy.read_fields(resource, "view", row)
    if any(states.get(key) != "PLAIN" for key in fields):
        raise PolicyDenied("field")


def can_open(policy, project):
    try:
        plain(policy, RESOURCE, Ownership(department_id=project.department_id), ("facts", "note"))
        return True
    except PolicyDenied:
        return False


def authorize_facts(policy, project, kind, facts, settlement, basis=None):
    owner = Ownership(department_id=project.department_id)
    plain(policy, RESOURCE, basis or owner, ("facts", "note"))
    if settlement:
        plain(
            policy,
            "finance.income",
            settlement,
            ("settlement_no", "project_id", "business_period_month", "settlement_amount", "status_code"),
        )
    ids = {i for r in facts["rows"] for i in r["members"]}
    for member in list(ProjectMember.objects.filter(pk__in=ids).select_related("project")) or [owner]:
        plain(
            policy,
            "pm.member",
            member,
            ("id", "employee_id", "role_code", "project_room_id", "valid_from", "valid_to"),
        )
    if kind == "SETTLEMENT":
        return
    from apps.hr.services.performance_hours import PARTICIPANT_FIELDS

    for resource, model, key, fields in (
        ("pm.participant", LiveParticipant, "participants", PARTICIPANT_FIELDS),
        (
            "pm.attribution",
            PerformanceAttribution,
            "attributions",
            ("personal_gsv", "participant_id", "status_code"),
        ),
    ):
        if resource == "pm.attribution" and kind != "RANK":
            continue
        ids = {pk for r in facts["rows"] for pk in r.get(key, ())}
        for row in list(model.objects.filter(pk__in=ids)) or [owner]:
            plain(policy, resource, row, fields)
    duty_ids = {pk for r in facts["rows"] for pk in r.get("duty", ())}
    for decision in duty_gsv.confirmed().filter(pk__in=duty_ids).select_related("review__participant"):
        plain(policy, "pm.self_gsv", decision.review.participant, ("segment", "before", "after", "registration"))


class RoleBasis(ResourceAPIView):
    resource_code = RESOURCE
    action_map = {"get": "view", "post": "confirm"}

    def project(self, policy, pk):
        project = related(policy, "pm.project", Project.objects.all(), pk=pk)
        if not can_open(policy, project):
            raise PolicyDenied("field")
        return project

    def get(self, request, pk):
        validate_query(request, ("period_month", "role_code", "kind", "settlement_id"))
        project = self.project(self.policy, pk)
        p = request.query_params
        month, kind, role = month_value(p.get("period_month")), p.get("kind", "HOURS"), p.get("role_code", "HOST")
        owner = Ownership(department_id=project.department_id)
        try:
            self.policy.require_write_fields(RESOURCE, "confirm", owner, ("facts", "note"))
            writable = True
        except PolicyDenied:
            writable = False
        options = []
        if kind == "SETTLEMENT":
            for row in with_current_settlement_feedback(
                SettlementFeedback.objects.filter(
                    project=project,
                    business_period_month=month,
                    feedback_kind_code="SETTLEMENT",
                    settlement_amount__gt=0,
                )
            ).order_by("pk"):
                try:
                    plain(
                        self.policy,
                        "finance.income",
                        row,
                        (
                            "id",
                            "project_id",
                            "settlement_no",
                            "settlement_amount",
                            "business_period_month",
                            "status_code",
                        ),
                    )
                except PolicyDenied:
                    continue
                options.append({"id": row.pk, "label": row.financial_record_key})
            if not p.get("settlement_id"):
                return Response(
                    {"settlements": options, "writable": writable}, headers={"Cache-Control": "private, no-store"}
                )
        src = p.get("settlement_id")
        if src and (
            not src.isascii() or not src.isdigit() or len(src) > 18 or int(src) not in {o["id"] for o in options}
        ):
            raise ValidationError("请选择列表中的确认结算。")
        facts, settlement, old, version = service.prepare(project, month, role, kind, int(src) if src else None)
        authorize_facts(self.policy, project, kind, facts, settlement, old)
        names = employee_names(self.policy, [r["employee"] for r in facts["rows"]])
        amounts = {r["employee"]: r.get("amount") for r in old.facts["rows"]} if old else {}
        visible = ("employee", "issue", "members", "seconds", "gsv", "participants", "attributions", "duty")
        rows = [
            {**{key:r[key] for key in visible if key in r}, "name":names.get(r["employee"]), "amount":amounts.get(r["employee"])}
            for r in facts["rows"]
        ]
        other_amount = None
        if settlement:
            others = list(service.other_allocations(project, settlement, old))
            try:
                for basis in others:
                    plain(self.policy, RESOURCE, basis, ("facts",))
            except PolicyDenied:
                pass
            else:
                other_amount = format(service.allocated_total(others), ".2f")
        record_read(actor=request.user, resource=RESOURCE, action="review_role_basis", target=project.pk)
        return Response(
            {
                "rows": rows,
                "version": version,
                "revision": old.revision_no if old else None,
                "note": old.evidence_note if old else "",
                "settlements": options,
                "settlement_amount": facts["settlement_amount"],
                "other_allocated": other_amount,
                "writable": writable,
            },
            headers={"Cache-Control": "private, no-store"},
        )

    def post(self, request, pk):
        validate_query(request)
        d = request.data
        if not isinstance(d, dict) or set(d) - {
            "period_month",
            "role_code",
            "kind",
            "settlement_id",
            "version",
            "note",
            "amounts",
        }:
            raise ValidationError("请核对归属字段。")
        with transaction.atomic(), control_transaction():
            policy = for_user(request.user)
            project = self.project(policy, pk)
            kind = d.get("kind")

            def check(facts, settlement, old):
                authorize_facts(policy, project, kind, facts, settlement, old)
                for target in [Ownership(department_id=project.department_id), *([old] if old else [])]:
                    policy.require_object(RESOURCE, "confirm", target)
                    policy.require_write_fields(RESOURCE, "confirm", target, ("facts", "note"))

            source = service.confirm(
                project,
                month_value(d.get("period_month")),
                d.get("role_code"),
                kind,
                positive_id(d["settlement_id"]) if d.get("settlement_id") is not None else None,
                d.get("version"),
                d.get("note"),
                d.get("amounts", {}),
                request.user.pk,
                check,
            )
            record_change(actor=request.user, resource=RESOURCE, action="policy.write", target=source)
        return Response({"id": source.pk, "revision": source.revision_no}, headers={"Cache-Control": "no-store"})
