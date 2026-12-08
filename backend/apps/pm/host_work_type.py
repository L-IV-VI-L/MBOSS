"""主播全职、兼职按实播当日的任职核定，试用与实习可按所属项目部门补充依据。"""
from django.core.exceptions import ValidationError
from django.db.models import Case, CharField, OuterRef, Subquery, Value, When
from django.db.models.functions import Coalesce
from apps.hr.models import Assignment
from apps.hr.roster_filters import readable
from apps.rbac.api.row_commands import RowCommand, command_projection
from apps.rbac.services.policy import PolicyDenied
from .host_report_declaration import RESOURCE
from .models import HostWorkTypeReview
from .services.host_report import attach_jobs, current_hosts


GROUPS = {"FULL_TIME":"全职", "PART_TIME":"兼职", "PENDING":"待核验", "UNKNOWN":"无可见历史任职"}
REVIEW_FIELDS = ("employment_group", "work_type_evidence", "expected_revision_no")
COMMAND = {"verify_employment": (REVIEW_FIELDS, ())}


def with_groups(facts):
    latest = HostWorkTypeReview.objects.filter(
        assignment_id=OuterRef("history_assignment_id"), department_id=OuterRef("session__project_version__department_id"),
    ).order_by("-revision_no")
    return facts.annotate(report_work_group=Case(
        When(report_employment_type="REGULAR", then=Value("FULL_TIME")),
        When(report_employment_type="PART_TIME", then=Value("PART_TIME")),
        When(report_employment_type__in=("PROBATION","INTERN"),
             then=Coalesce(Subquery(latest.values("employment_group")[:1]), Value("PENDING"))),
        default=Value("UNKNOWN"), output_field=CharField(),
    ))


def review_details(policy, segments):
    """只返回当前报告范围内、具有相关原始字段明读权的核验对象。"""
    keys, result = set(), []
    for segment in segments:
        if segment.report_employment_type not in ("PROBATION","INTERN"):
            continue
        department = segment.session.project_version.department_id
        key = (segment.history_assignment_id, department)
        if key in keys:
            continue
        keys.add(key)
        review = HostWorkTypeReview.objects.filter(assignment_id=key[0], department_id=department).order_by("-revision_no").first()
        writable = bool(command_projection(policy, RESOURCE, segment, COMMAND)["actions"])
        result.append({"participant":segment.pk, "business_date":segment.session.business_date,
                       "employment_type":dict(Assignment.EmploymentType.choices)[segment.report_employment_type],
                       "employment_group":review.employment_group if review else "PENDING", "can_verify":writable,
                       "revision":review.revision_no if review else 0, "source":review.evidence if review else None,
                       "actor":review.created_by_id if review else None, "verified_at":review.created_at if review else None})
    return result


class VerifyHostWorkType(RowCommand):
    resource_code = RESOURCE
    action_map = {"post":"verify_employment"}
    specs = COMMAND
    lock_row_first = False

    def get_queryset(self):
        from .models import LiveParticipant
        return LiveParticipant.objects.select_related("session__project_version")

    def apply(self, context, row, data):
        if not readable(context, RESOURCE, "employee_id", "business_date", "employment_type", *REVIEW_FIELDS):
            raise PolicyDenied("field")
        context.require_query_fields("pm.participant", "view", ("employee_id","role_code","session_id","status_code"))
        context.require_query_fields("hr.employee", "view", ("employee_id","hired_on","left_on","effective_on","employment_type_code"))
        day = row.session.business_date
        segments = context.scope("pm.participant","view").filter(current_hosts(day,day)).filter(pk=row.pk)
        jobs = context.scope("hr.employee","view").filter(Assignment.objects.all())
        source = attach_jobs(segments, jobs, {"employment_type"}).first()
        if not source or source.report_employment_type not in ("PROBATION","INTERN"):
            raise ValidationError("请选择有可见试用或实习任职的已确认参播段。")
        job = jobs.select_for_update().get(pk=source.history_assignment_id)
        if job.employment_type_code != source.report_employment_type:
            raise ValidationError("任职资料已更新，请重新查询。")
        group, evidence, expected = (data[key] for key in REVIEW_FIELDS)
        if group not in ("FULL_TIME","PART_TIME") or not isinstance(evidence,str) or not 1 <= len(evidence.strip()) <= 255:
            raise ValidationError("请选择核验归类并填写材料索引。")
        reviews = HostWorkTypeReview.objects.filter(assignment=job, department_id=row.session.project_version.department_id)
        prior = reviews.order_by("-revision_no").first()
        revision = prior.revision_no if prior else 0
        if type(expected) != int or expected != revision:
            raise ValidationError("用工归类已有更新，请重新查询。")
        if prior and (group, evidence.strip()) == (prior.employment_group, prior.evidence):
            return
        reviews.create(assignment=job, department_id=row.session.project_version.department_id, revision_no=revision+1,
                       employment_group=group, evidence=evidence.strip(), created_by=context.current_user(), updated_by=context.current_user())
