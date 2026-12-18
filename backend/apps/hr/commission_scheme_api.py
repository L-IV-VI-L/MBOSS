"""HR 创建方案与项目软关联的正式入口。项目和来源方案分别执行授权。"""

import json
from decimal import Decimal
from hashlib import sha256

from django.core.exceptions import ValidationError
from django.db import transaction
from apps.rbac.services.control import control_transaction
from apps.rbac.services.policy import for_user
from apps.infra.services.authorization_audit import record_change
from django.urls import path
from rest_framework.exceptions import APIException
from rest_framework.response import Response
from apps.pm.models import Project, ProjectRoom
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import BusinessListView, check_target, positive_id, projected_list, related
from apps.rbac.services.policy import PolicyDenied
from apps.rbac.services.declarations import Ownership
from apps.infra.api.pagination import APIPagination, report_snapshot, validate_query
from .models import (
    CommissionScheme,
    Position,
    ProjectSchemeOption,
    PersonalSchemeChoice,
)
from .workbench_actions import employee_labels
from .scheme_declaration import SCHEME, BIND, CONFIG, BIND_FIELDS
from .services.commission_schemes import (
    create_scheme, change_scheme, library_schemes,
    normalize_rule,
    current_members,
    choose_scheme,
    EXTENDED_RULES, MONEY_BASES, scheme_calculation, validate_basis,
)
from .services.custom_commission_rules import trial_configuration
from .services.commission_formula import equal_share_amount, source_catalog
from .services.cooperation_templates import cooperation_templates


LINK_FIELDS = ("project_id", "scheme_id", "audience")


def scheme_details(policy, row, actor_id):
    """列表与保存后的回读采用同一字段投影，仅将可读规则恢复为结构。"""
    item = policy.project(SCHEME, "view", row, {
        "id": row.pk, "plan_name": row.plan.name, "basis": row.basis,
        "rule": json.dumps(row.rule), "manual_adjustment": row.manual_adjustment,
    })
    if "rule" in item and item["rule"] != "***":
        item["rule"] = json.loads(item["rule"])
        if item["rule"]["kind"] in EXTENDED_RULES:
            item["calculation"] = scheme_calculation(item["rule"])
    if (row.created_by_id == actor_id
            and all(key in item and item[key] != "***" for key in ("id", *CONFIG))):
        item["revision"] = row.revision
        item["can_modify"] = not row.referenced
    return item


def readable_positions(policy, *, active_only=False):
    """岗位权限按所在部门求交；候选还须看得到在用状态，历史方案只需可读名称。"""
    fields = ("name", "is_active") if active_only else ("name",)
    try:
        departments = policy.departments_with_access("hr.position", "view", plain_fields=fields)
        rows = policy.scope("hr.position", "view").filter(Position.objects.all())
    except PolicyDenied:
        return Position.objects.none()
    rows = rows.filter(department_id__in=departments.values("pk"))
    return rows.filter(is_active=True) if active_only else rows


def position_labels(policy, positions):
    positions = list(positions)
    if not positions:
        return {}
    department_ids = {row.department_id for row in positions}

    def permitted_departments(field):
        rows = policy.departments_with_access("hr.position", "view", plain_fields=(field,))
        return rows.filter(pk__in=department_ids)

    codes = set(permitted_departments("code").values_list("pk", flat=True))
    statuses = set(permitted_departments("is_active").values_list("pk", flat=True))
    departments = policy.departments_with_access("hr.department", "view", plain_fields=("name",))
    names = dict(departments.filter(pk__in=permitted_departments("department_id").values("pk"))
                 .values_list("pk", "name"))
    labels = {}
    for row in positions:
        label = {"id": row.pk, "name": row.name}
        if row.department_id in codes:
            label["code"] = row.code
        if row.department_id in statuses:
            label["is_active"] = row.is_active
        if row.department_id in names:
            label["department_name"] = names[row.department_id]
        labels[row.pk] = label
    return labels


def add_position_labels(policy, items):
    # 从本页已经投影的规则提取岗位，无权读取规则时不查询关联信息。
    linked = [(item, rule["position_id"]) for item in items
              if isinstance(rule := item.get("rule"), dict) and rule.get("kind") == "POSITION"
              and type(rule.get("position_id")) is int]
    if linked:
        matches = readable_positions(policy).filter(pk__in={pk for _, pk in linked})
        labels = position_labels(policy, matches)
        for item, pk in linked:
            if pk in labels:
                item["position"] = labels[pk]


def can_choose_project(policy):
    """入口提示反映办理所需的来源及目标权限，具体项目在候选和提交时复核。"""
    try:
        policy.require_query_fields(SCHEME, "view", ("id", "plan_name", "basis", "rule"))
        policy.require_action("pm.project", "view")
        policy.require_action(BIND, "view")
        caps = policy.create_capabilities(BIND, LINK_FIELDS)
        return caps["can_create"] and set(LINK_FIELDS).issubset(caps["create_fields"])
    except PolicyDenied:
        return False


def linked_project_departments(policy):
    """回查范围取项目名称和关联两端标识的明文部门交集，独立于办理写权。"""
    policy.require_query_fields(SCHEME, "view", ("id", "plan_name"))
    names = policy.departments_with_access("pm.project", "view", plain_fields=("name",))
    links = policy.departments_with_access(BIND, "view", plain_fields=("project_id", "scheme_id"))
    return names.filter(pk__in=links.values("pk"))


def binding_departments(policy, department_ids):
    """项目入口按当前项目的绑定读取和方案识别权限显示。"""
    try:
        policy.require_query_fields(SCHEME, "view", ("id", "plan_name"))
        departments = policy.departments_with_access(BIND, "view", plain_fields=("scheme_id",))
    except PolicyDenied:
        return set()
    return set(departments.filter(pk__in=department_ids).values_list("pk", flat=True))


def member_snapshot(project, employees):
    """冻结经办人看到的全员名单，重复岗位归并到同一人。"""
    source = json.dumps([project.pk, sorted(employees)], separators=(",", ":"))
    return sha256(source.encode()).hexdigest()


class MemberListChanged(APIException):
    status_code = 409
    default_detail = "项目人员名单已变化，请重新核对。"


def binding_write_fields(policy, department_id):
    try:
        target = policy.require_create(BIND, {"ownership": Ownership(department_id=department_id)})
        return policy.object_write_fields(BIND, "create", target, BIND_FIELDS)
    except PolicyDenied:
        return []


class SchemeList(BusinessListView):
    resource_code = SCHEME
    writable_fields = required_fields = CONFIG

    @projected_list
    def get(self, request):
        result = super().get(request)
        add_position_labels(self.policy, result.data["results"])
        result["Cache-Control"] = "private, no-store"
        # 模式目录仅含系统内置定义；个人和项目数据仍由各自的授权接口提供。
        result.data["templates"] = cooperation_templates()
        result.data["sources"] = source_catalog()
        result.data["capabilities"]["can_choose_project"] = can_choose_project(self.policy)
        try:
            can_review = linked_project_departments(self.policy).exists()
        except PolicyDenied:
            can_review = False
        result.data["capabilities"]["can_view_linked_projects"] = can_review
        return result

    def created_headers(self, context, record):
        # 幂等重送也返回同一条记录的位置；仅可写账号保持原有的空响应。
        try:
            context.require_object(SCHEME, "view", record)
        except PolicyDenied:
            return {}
        return {"Location": f"/api/hr/performance-schemes/{record.pk}/"}

    def present(self, row):
        return scheme_details(self.policy, row, self.request.user.pk)

    def queryset(self):
        return library_schemes()

    def create(self, context, data):
        check_target(context, SCHEME, None, data)
        check_position(context, data)
        return create_scheme(
            data, context.current_user().pk, self.request.headers.get("Idempotency-Key")
        )


def check_position(context, data):
    rule = normalize_rule(data["rule"])
    if rule["kind"] == "POSITION":
        pk = positive_id(rule["position_id"])
        if not readable_positions(context, active_only=True).select_for_update().filter(pk=pk).first():
            raise PolicyDenied()


class SchemeChanged(APIException):
    status_code = 409
    default_detail = "方案已变更或正在使用。"


class SchemeMaintenance(ResourceAPIView):
    """只受理本人尚未关联的模板，重查读写权限和最新修订。"""
    resource_code = SCHEME
    action_map = {"post": "create"}
    archive = False

    def post(self, request, pk):
        validate_query(request)
        required = {"revision"} if self.archive else {"revision", *CONFIG}
        if not isinstance(request.data, dict) or set(request.data) != required:
            raise ValidationError("请核对方案字段。")
        data = dict(request.data)
        revision = positive_id(data.pop("revision"))
        with transaction.atomic(durable=True), control_transaction():
            context = for_user(request.user)
            check_target(context, SCHEME, None, dict.fromkeys(CONFIG))
            actor = context.current_user()
            row = related(context, SCHEME, library_schemes().select_for_update(), pk=pk)
            states = context.read_fields(SCHEME, "view", row)
            if row.created_by_id != actor.pk or any(states.get(key) != "PLAIN" for key in ("id", *CONFIG)):
                raise PolicyDenied()
            if row.revision != revision or row.referenced:
                raise SchemeChanged()
            if not self.archive:
                check_position(context, data)
            change_scheme(row, actor.pk, None if self.archive else data)
            verb = "archive" if self.archive else "update"
            record_change(actor=actor, resource=f"{SCHEME}.action.{verb}", action="policy.write", target=row)
        return Response(status=204)


class SchemeTrial(ResourceAPIView):
    """建档前用 HR 填写的一个样例核对新模板，完全在内存中计算。"""
    resource_code = SCHEME
    action_map = {"post": "create"}

    def post(self, request):
        validate_query(request)
        data = request.data
        if not isinstance(data, dict) or not {"basis", "rule", "sample_inputs"} <= set(data):
            raise ValidationError("试算输入无效。")
        check_target(self.policy, SCHEME, None, dict.fromkeys(CONFIG))
        if isinstance(data["rule"], dict) and data["rule"].get("kind") == "FORMULA":
            if set(data) != {"basis", "rule", "sample_inputs", "recipients"}:
                raise ValidationError("请核对公式试算参数。")
            validate_basis(data["basis"], "FORMULA")
            rule = normalize_rule(data["rule"])
            return Response(trial_configuration(rule["configuration"], data["sample_inputs"], data["recipients"]),
                            headers={"Cache-Control": "private, no-store"})
        rule = normalize_rule(data["rule"])
        kind = rule["kind"]
        required = {"basis", "rule", "sample_inputs"}
        if kind == "RANK":
            required.add("rank")
        if kind == "EQUAL":
            required.add("count")
        if set(data) != required:
            raise ValidationError("请核对当前规则所需的试算参数。")
        validate_basis(data["basis"], kind)
        calculation = scheme_calculation(rule)
        if kind == "RANK":
            rank = data["rank"]
            if type(rank) is not int or not 1 <= rank <= len(rule["rates"]):
                raise ValidationError("该名次没有配置比例。")
            calculation = {"type": "PERCENT_OF", "input": "base", "percent": rule["rates"][rank-1]}
        elif kind in ("POSITION", "EQUAL"):
            if kind == "POSITION" and not readable_positions(self.policy, active_only=True).filter(pk=rule["position_id"]).exists():
                raise PolicyDenied()
            if kind == "EQUAL" and (type(data["count"]) is not int or not 1 <= data["count"] <= 10000):
                raise ValidationError("试算人数应在 1 至 10000 人之间。")
            calculation = {"type": "PERCENT_OF", "input": "base", "percent": rule["rate"]}
        inputs = [] if kind == "FIXED" else [{"key": "base", "source": "HOURS" if kind == "HOURLY" else MONEY_BASES[data["basis"]]}]
        config = {"inputs": inputs, "calculation": calculation, "distribution": {"mode": "INDEPENDENT"}}
        result = trial_configuration(config, data["sample_inputs"])
        if kind == "EQUAL":
            # 先算整池再按分均分；有尾差时同时显示两种分额和各自人数。
            total, count = Decimal(result["amount"]), data["count"]
            extra = int(total * 100) % count
            shares = [{"count": count-extra, "amount": format(equal_share_amount(total, count, count-1), ".2f")}]
            if extra:
                shares.append({"count": extra, "amount": format(equal_share_amount(total, count, 0), ".2f")})
            result["shares"] = shares
        return Response(result, headers={"Cache-Control": "private, no-store"})


class SchemeDetail(ResourceAPIView):
    resource_code = SCHEME
    action_map = {"get": "view"}

    def get(self, request, pk):
        validate_query(request)
        scheme = related(self.policy, SCHEME, library_schemes(), pk=pk)
        item = scheme_details(self.policy, scheme, request.user.pk)
        add_position_labels(self.policy, [item])
        return Response(item, headers={"Cache-Control": "private, no-store"})


class SchemeLinkedProjects(ResourceAPIView):
    """按方案编号回查项目备选关系。个人改选仍保留项目已关联的方案。"""
    resource_code = SCHEME
    action_map = {"get": "view"}

    @report_snapshot()
    def get(self, request, pk):
        pagination = APIPagination()
        validate_query(request, pagination.allowed_query_params)
        scheme = related(self.policy, SCHEME, library_schemes(), pk=pk)
        departments = linked_project_departments(self.policy)
        if not departments.exists():
            raise PolicyDenied("field")
        links = self.policy.scope(BIND, "view").filter(ProjectSchemeOption.objects.filter(scheme=scheme))
        projects = self.policy.scope("pm.project", "view").filter(Project.objects.filter(
            pk__in=links.values("project_id"), department_id__in=departments.values("pk")))
        page = pagination.paginate_queryset(projects.order_by("name", "pk"), request)
        items = [self.policy.project("pm.project", "view", project, {
            "id": project.pk, "name": project.name, "project_code": project.project_code,
        }) for project in page]
        response = pagination.get_paginated_response(items)
        response["Cache-Control"] = "private, no-store"
        return response


class SchemePositionOptions(ResourceAPIView):
    """从创建方案入口选择在用岗位，不依赖组织维护菜单。"""
    resource_code = SCHEME
    action_map = {"get": "create"}

    @projected_list
    def get(self, request):
        check_target(self.policy, SCHEME, None, dict.fromkeys(CONFIG))
        rows = readable_positions(self.policy, active_only=True).order_by("name", "pk")
        pagination = APIPagination()
        page = pagination.paginate_queryset(rows, request)
        result = pagination.get_paginated_response(list(position_labels(self.policy, page).values()))
        result["Cache-Control"] = "private, no-store"
        return result


class SchemeProjectOptions(ResourceAPIView):
    """HR 选项目时只返回可辨认、可办理软关联的项目；无需开放项目管理菜单。"""
    resource_code = BIND
    action_map = {"get": "view"}

    @projected_list
    def get(self, request):
        policy = self.policy
        if not can_choose_project(policy):
            raise PolicyDenied("field")
        names = policy.departments_with_access("pm.project", "view", plain_fields=("name",))
        bindings = policy.departments_with_access(BIND, "view", plain_fields=("scheme_id",))
        projects = policy.scope("pm.project", "view").filter(Project.objects.filter(
            department_id__in=names.values("id"),
        )).filter(department_id__in=bindings.values("id"))
        # 同一部门只校验一次目标的完整写权，先裁剪再分页，避免越权项目进入计数。
        departments = projects.order_by().values_list("department_id", flat=True).distinct()
        allowed = [pk for pk in departments if set(LINK_FIELDS).issubset(binding_write_fields(policy, pk))]
        pagination = APIPagination()
        page = pagination.paginate_queryset(projects.filter(department_id__in=allowed).order_by("name", "pk"), request)
        items = [policy.project("pm.project", "view", project, {
            "id": project.pk, "name": project.name, "project_code": project.project_code,
        }) for project in page]
        result = pagination.get_paginated_response(items)
        result["Cache-Control"] = "private, no-store"
        return result


def readable_scheme(context, pk):
    scheme = related(
        context, SCHEME, CommissionScheme.objects.select_for_update().filter(plan__is_active=True), pk=positive_id(pk)
    )
    states = context.read_fields(SCHEME, "view", scheme)
    if any(states.get(key) != "PLAIN" for key in ("id", "plan_name", "basis", "rule")):
        raise PolicyDenied("field")
    return scheme


def visible_members(context, project):
    members = current_members(project)
    scoped = context.scope("pm.member", "view").filter(members)
    project_fields = context.read_fields("pm.project", "view", project)
    try:
        # 查得房间记录还须能辨认它所属的项目，保持与项目详情一致。
        room_rows = context.scope("pm.project_room", "view").filter(
            ProjectRoom.objects.select_related("project").filter(project=project, status_code="CONFIRMED"))
        rooms = {room.pk for room in room_rows
                 if context.read_fields("pm.project_room", "view", room).get("project_id") == "PLAIN"}
    except PolicyDenied:
        rooms = set()
    visible = set()
    for member in scoped:
        fields = context.read_fields("pm.member", "view", member)
        if any(
            fields.get(key) != "PLAIN" for key in ("employee_id", "project_room_id")
        ):
            continue
        if member.project_room_id and member.project_room_id not in rooms:
            continue
        source = {"PROJECT_LEAD": "leader_id", "HOST": "host_ids"}.get(member.role_code)
        if (
            not member.project_room_id
            and source
            and project_fields.get(source) != "PLAIN"
        ):
            continue
        visible.add(member.employee_id)
    return visible


class SchemeBindings(BusinessListView):
    resource_code = BIND
    required_fields = ("scheme_id", "audience")
    writable_fields = (*required_fields, "employee_id", "member_snapshot")

    def project(self, context, *, lock=False):
        rows = Project.objects.select_for_update() if lock else Project.objects.all()
        return related(context, "pm.project", rows, pk=self.kwargs["pk"])

    @report_snapshot()
    def get(self, request, pk):
        validate_query(request)
        project = self.project(self.policy)
        scope = self.policy.scope(BIND, "view")
        options = []
        scheme_ids = (
            self.policy.scope(SCHEME, "view")
            .filter(CommissionScheme.objects.filter(plan__is_active=True))
            .values("pk")
        )
        for option in (
            scope.filter(
                ProjectSchemeOption.objects.filter(
                    project=project, scheme_id__in=scheme_ids
                )
            )
            .select_related("scheme__plan")
            .order_by("pk")
        ):
            row = self.policy.project(
                BIND, "view", option, {"id": option.pk, "scheme_id": option.scheme_id}
            )
            item = self.policy.project(
                SCHEME,
                "view",
                option.scheme,
                {"plan_name": option.scheme.plan.name, "id": option.scheme_id},
            )
            if row.get("scheme_id") == item.get("id") == option.scheme_id and item.get(
                "plan_name"
            ):
                options.append(
                    {"scheme_id": option.scheme_id, "plan_name": item["plan_name"]}
                )
        visible_links = scope.filter(
            ProjectSchemeOption.objects.filter(
                project=project, scheme_id__in=[o["scheme_id"] for o in options]
            )
        )
        choices = []
        try:
            valid_ids = visible_members(self.policy, project)
        except PolicyDenied:
            valid_ids = set()
        for choice in PersonalSchemeChoice.objects.filter(
            project=project, option__in=visible_links, employee_id__in=valid_ids
        ).select_related("option__project"):
            if (
                self.policy.read_fields(BIND, "view", choice.option).get("employee_id")
                == "PLAIN"
            ):
                choices.append(
                    {
                        "scheme_id": choice.option.scheme_id,
                        "employee_id": choice.employee_id,
                    }
                )
        fields = binding_write_fields(self.policy, project.department_id)
        selectable = (set(BIND_FIELDS).issubset(fields)
                      and project.department_id in binding_departments(self.policy, (project.department_id,)))
        ids = valid_ids if selectable else {c["employee_id"] for c in choices}
        labels = employee_labels(self.policy, ids, with_number=True) if ids else {}
        members = [{"employee_id": employee, **labels.get(employee, {})}
                   for employee in sorted(ids)]
        # 只在整组都可办理时返回名单快照。部分可见时只提供可选个人。
        snapshot = None
        if selectable and valid_ids and not current_members(project).exclude(employee_id__in=valid_ids).exists():
            snapshot = member_snapshot(project, valid_ids)
        return Response({"options": options, "choices": choices, "write_fields": fields,
                         "members": members, "all_members_snapshot": snapshot},
                        headers={"Cache-Control": "private, no-store"})

    def post(self, request, pk):
        return super().post(request)

    def create(self, context, data):
        project = self.project(context, lock=True)
        # 名单快照是提交前置条件，单人和项目软关联均不能传入。
        snapshot = data.get("member_snapshot")
        if "member_snapshot" in data:
            if data["audience"] != "ALL" or not isinstance(snapshot, str) or len(snapshot) != 64:
                raise ValidationError("全员名单核对值无效。")
            del data["member_snapshot"]
        check_target(
            context, BIND, project.department_id, {**data, "project_id": project.pk}
        )
        scheme = readable_scheme(context, data["scheme_id"])
        audience = data["audience"]
        if audience not in ("PROJECT", "PERSON", "ALL") or ("employee_id" in data) != (
            audience == "PERSON"
        ):
            raise ValidationError("请选择有效的绑定范围。")
        employees = set()
        if audience != "PROJECT":
            # 批量操作同样要求可写员工字段，部分可见时整批拒绝。
            check_target(
                context, BIND, project.department_id, dict.fromkeys(BIND_FIELDS)
            )
            visible = visible_members(context, project)
            if audience == "PERSON":
                employee = positive_id(data["employee_id"])
                if employee not in visible:
                    raise PolicyDenied()
                employees = {employee}
            else:
                employees = set(
                    current_members(project).values_list("employee_id", flat=True)
                )
                if employees - visible:
                    raise PolicyDenied()
                if snapshot is not None and snapshot != member_snapshot(project, employees):
                    raise MemberListChanged()
                if not employees:
                    raise ValidationError("项目还没有当前成员。")
        return choose_scheme(project, scheme, employees, context.current_user().pk)


urlpatterns = [
    path("performance-schemes/", SchemeList.as_view()),
    path("performance-schemes/trial/", SchemeTrial.as_view()),
    path("performance-schemes/project-options/", SchemeProjectOptions.as_view()),
    path("performance-schemes/position-options/", SchemePositionOptions.as_view()),
    path("performance-schemes/<int:pk>/", SchemeDetail.as_view()),
    path("performance-schemes/<int:pk>/update/", SchemeMaintenance.as_view()),
    path("performance-schemes/<int:pk>/archive/", SchemeMaintenance.as_view(archive=True)),
    path("performance-schemes/<int:pk>/linked-projects/", SchemeLinkedProjects.as_view()),
    path("scheme-bindings/<int:pk>/", SchemeBindings.as_view()),
]
