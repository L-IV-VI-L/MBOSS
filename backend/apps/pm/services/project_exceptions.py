"""异常单状态转换、身份校验与幂等事件。调用方在平台控制锁内重新取得授权。"""
import hashlib
import json

from django.core.exceptions import ValidationError
from django.utils import timezone
from apps.rbac.api.business import check_target, positive_id, related
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied
from ..exception_declaration import COMMAND_FIELDS, CREATE_FIELDS, RESOURCE
from ..models import ProjectException, ProjectExceptionEvent
from ..workbench_params import day
from .exception_sources import (FEEDBACK_READ, VERIFICATION_FIELDS, active_members, can_read, leadership, month_value, project_for, selectable_members,
                                source_date, source_department, source_for, source_label)
from .operations import _project_lock, _required_text

STATUS = ProjectException.Status
READ_WORK = ("id", "status", "revision", "title", "description", "project_id")
LINKS = ("project", "shift__project_version", "shift__project_room__project", "health__source_version",
         "receipt__delivery__result__project_version", "assignee__employee")


def nullable_verification(data):
    return data.get("verification_shift_id") is not None


def identity(policy, issue, action):
    """成员职责在每次操作时重查，同人变更账号或兼岗不可复盘本人执行结果。"""
    user = policy.current_user()
    if action == "feedback":
        if not issue.assignee_id:
            return None
        return active_members(issue.project).filter(pk=issue.assignee_id, employee__account=user).first()
    managers = leadership(issue.project, user)
    if action == "assign":
        return managers.get("PROJECT_LEAD") or managers.get("MANAGER")
    reviewer = managers.get("MANAGER")
    if reviewer and issue.assignee_id and reviewer.employee_id != issue.assignee.employee_id:
        last = issue.events.filter(action="FEEDBACK").order_by("-revision").first()
        if last and last.actor_id != user.pk and last.actor_member.employee_id != reviewer.employee_id:
            return reviewer
    return None


def can_create_in_department(policy, department_id):
    """创建及明读的授权交集只对具体来源的部门有效。"""
    try:
        target = policy.require_create(RESOURCE, {"ownership": Ownership(department_id=department_id)})
        policy.require_write_fields(RESOURCE, "create", target, CREATE_FIELDS)
        return can_read(policy, RESOURCE, target, (*CREATE_FIELDS, "id", "revision", "status"))
    except PolicyDenied:
        return False


def required_reads(action):
    if action == "review":
        return (*READ_WORK, "assignee_id", "note", "evidence", "action")
    if action == "feedback":
        return FEEDBACK_READ
    return READ_WORK


def stage_valid(issue, action):
    return issue.status in {"assign": (STATUS.OPEN, STATUS.ASSIGNED), "feedback": (STATUS.ASSIGNED,),
                            "review": (STATUS.IN_REVIEW,)}[action]


def allowed(policy, issue, action):
    if not stage_valid(issue, action) or not can_read(policy, RESOURCE, issue, required_reads(action)):
        return False
    try:
        policy.require_object(RESOURCE, action, issue)
        policy.require_write_fields(RESOURCE, action, issue, COMMAND_FIELDS[action])
    except PolicyDenied:
        return False
    return bool(identity(policy, issue, action))


def fingerprint(data):
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def replay(key, payload, issue_id=None):
    old = ProjectExceptionEvent.objects.select_related("issue").filter(request_key=key).first()
    if old and (old.digest != fingerprint(payload) or (issue_id and old.issue_id != issue_id)):
        raise ValidationError("提交标识已用于其他请求。")
    return old


def discover(policy, data, key):
    """先按可信原单核对业务月份和所属项目，再锁定该项目并追加首个事件。"""
    project = project_for(policy, positive_id(data["project_id"]))
    project = _project_lock(project.pk)
    month = month_value(data["month"])
    if data["source_type"] not in ("SHIFT", "HEALTH"):
        raise ValidationError("客户异议须从对应版本的回执登记。")
    source = source_for(policy, project, data["source_type"], positive_id(data["source_id"]))
    if source_date(source).replace(day=1) != month:
        raise ValidationError("异常业务月须与发现原单相符。")
    department_id = source_department(source)
    check_target(policy, RESOURCE, department_id, data)
    managers = leadership(project, policy.current_user())
    if not managers or not can_create_in_department(policy, department_id):
        raise PolicyDenied("scope")
    previous = replay(key, data)
    if previous:
        return previous.issue
    issue = ProjectException.objects.create(project=project, department_id=department_id, month=month,
        **{"shift" if data["source_type"] == "SHIFT" else "health": source},
        title=_required_text(data["title"], "异常标题", 120),
        description=_required_text(data["description"], "发现说明", 2000))
    # 初次发现所对应的日期、班次/灯色留在流水中，运营后续更正原单时仍能说明当时看到了什么。
    issue.events.create(action="CREATE", revision=1, actor=policy.current_user(), evidence=source_label(source)["label"],
        actor_member=managers.get("PROJECT_LEAD") or managers["MANAGER"], request_key=key,
        digest=fingerprint(data), note=issue.description)
    return issue


def transition(policy, pk, action, data, key):
    """先验本动作、角色和写字段，再处理重发或比较版本；状态行和历史事件一并提交。"""
    issue = related(policy, RESOURCE, ProjectException.objects.select_for_update(), pk=pk)
    policy.require_object(RESOURCE, action, issue)
    policy.require_write_fields(RESOURCE, action, issue, data.keys())
    if not can_read(policy, RESOURCE, issue, required_reads(action)):
        raise PolicyDenied("field")
    member = identity(policy, issue, action)
    if not member:
        raise PolicyDenied("scope")
    previous = replay(key, data, issue.pk)
    if previous:
        return issue
    if not stage_valid(issue, action) or positive_id(data["revision"]) != issue.revision:
        raise ValidationError("状态或版本已变化，请刷新异常单。")

    note = _required_text(data["note"], "办理说明", 2000)
    event = dict(action=action.upper(), note=note, actor_member=member, actor=policy.current_user(),
                 request_key=key, digest=fingerprint(data))
    if action == "assign":
        options = selectable_members(policy, issue)
        assignee = options.get(positive_id(data["assignee_id"]))
        if not assignee:
            raise PolicyDenied("scope")
        due = day(data["due_on"])
        if due < source_date(issue.source):
            raise ValidationError("执行期限不能早于发现来源。")
        issue.assignee, issue.due_on, issue.status = assignee[0], due, STATUS.ASSIGNED
        event.update(assignee=issue.assignee, due_on=due)
    else:
        evidence = data["evidence"]
        if nullable_verification(data):
            verified = source_for(policy, issue.project, "SHIFT", positive_id(data["verification_shift_id"]))
            now = timezone.now()
            if not can_read(policy, "pm.shift", verified, VERIFICATION_FIELDS):
                raise PolicyDenied("field")
            if (not source_date(issue.source) <= verified.business_date <= timezone.localdate(now)
                    or verified.planned_start_at > now or verified.status_code == verified.Status.CANCELLED):
                raise ValidationError("请选择发现来源当天或之后已经开始且有效的验证班次。")
            if not isinstance(evidence, str):
                raise ValidationError("请核对验证依据。")
            event.update(verification_shift=verified)
        if not nullable_verification(data) or evidence.strip():
            evidence = _required_text(evidence, "验证依据", 2000)
        event.update(evidence=evidence.strip())
        if action == "feedback":
            issue.status = STATUS.IN_REVIEW
        else:
            decision = data["decision"]
            if decision not in ("CLOSE", "RETURN"):
                raise ValidationError("请选择关闭或退回执行。")
            event["action"] = decision
            issue.status = STATUS.CLOSED if decision == "CLOSE" else STATUS.ASSIGNED
    issue.revision += 1
    issue.save(update_fields=("revision", "status", "assignee", "due_on"))
    issue.events.create(revision=issue.revision, **event)
    return issue
